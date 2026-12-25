use std::net::SocketAddr;

use rustls::pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader, copy_bidirectional, duplex};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::Mutex;
use tokio_rustls::TlsAcceptor;

use super::*;
use crate::output::FrameWriter;
use crate::runtime::tests::install_provider;

const CA: &[u8] = include_bytes!("../../tests/fixtures/http2-bidi/ca.pem");
const CERT: &[u8] = include_bytes!("../../tests/fixtures/http2-bidi/server.pem");
// Public fixture key, trusted only by the test client below.
const KEY: &[u8] = include_bytes!("../../tests/fixtures/http2-bidi/test-key.pem");

fn client_config() -> Result<Arc<rustls::ClientConfig>, RequestError> {
    let mut roots = rustls::RootCertStore::empty();
    roots.add(CertificateDer::from_pem_slice(CA)?)?;
    Ok(client_config_with_roots(roots))
}

fn client_config_with_roots(roots: rustls::RootCertStore) -> Arc<rustls::ClientConfig> {
    Arc::new(
        rustls::ClientConfig::builder()
            .with_root_certificates(roots)
            .with_no_client_auth(),
    )
}

fn acceptor(h2: bool) -> TlsAcceptor {
    acceptor_with_alpn(h2.then_some(b"h2"))
}

fn acceptor_with_alpn(alpn: Option<&[u8]>) -> TlsAcceptor {
    let mut config = rustls::ServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(
            vec![CertificateDer::from_pem_slice(CERT).unwrap()],
            PrivateKeyDer::from_pem_slice(KEY).unwrap(),
        )
        .unwrap();
    config.alpn_protocols = alpn.into_iter().map(<[u8]>::to_vec).collect();
    TlsAcceptor::from(Arc::new(config))
}

fn request(address: SocketAddr) -> NativeHttp2BidiRequest {
    NativeHttp2BidiRequest {
        request_id: "cursor".to_owned(),
        method: "POST".to_owned(),
        url: format!(
            "https://localhost:{}/agent.v1.AgentService/Run",
            address.port()
        ),
        headers: vec![(
            "content-type".to_owned(),
            "application/connect+proto".to_owned(),
        )],
        body: Some(STANDARD.encode(b"initial")),
        connect_timeout_ms: 2_000,
        proxy_url: None,
    }
}

#[tokio::test]
async fn http2_bidi_interleaves_upload_response_and_finish() {
    timeout(Duration::from_secs(8), async {
        install_provider();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let origin = listener.local_addr().unwrap();
        let proxy = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let mut request = request(origin);
        request.proxy_url = Some(format!("http://{}", proxy.local_addr().unwrap()));
        let tunnel = async {
            let (socket, _) = proxy.accept().await.unwrap();
            let mut socket = BufReader::new(socket);
            let mut line = String::new();
            socket.read_line(&mut line).await.unwrap();
            assert_eq!(line, format!("CONNECT localhost:{} HTTP/1.1\r\n", origin.port()));
            loop {
                line.clear();
                assert_ne!(socket.read_line(&mut line).await.unwrap(), 0);
                if line == "\r\n" { break; }
            }
            let mut upstream = TcpStream::connect(origin).await.unwrap();
            socket.get_mut().write_all(b"HTTP/1.1 200 Connection Established\r\n\r\n").await.unwrap();
            copy_bidirectional(&mut socket, &mut upstream).await.unwrap();
        };
        let (unblock_tx, unblock_rx) = oneshot::channel();
        let (extra_tx, extra_rx) = oneshot::channel();
        let server = async {
            let (socket, _) = listener.accept().await.unwrap();
            let tls = acceptor(true).accept(socket).await.unwrap();
            assert_eq!(tls.get_ref().1.alpn_protocol(), Some(b"h2".as_slice()));
            let mut connection = h2::server::handshake(tls).await.unwrap();
            let (request, mut response) = connection.accept().await.unwrap().unwrap();
            assert_eq!(request.method(), "POST");
            assert_eq!(request.uri().path(), "/agent.v1.AgentService/Run");
            assert_eq!(request.headers()["content-type"], "application/connect+proto");
            let mut body = request.into_body();
            let exchange = async {
                let mut initial = Vec::new();
                while initial.len() < 7 {
                    let data = body.data().await.unwrap().unwrap();
                    body.flow_control().release_capacity(data.len()).unwrap();
                    initial.extend_from_slice(&data);
                }
                assert_eq!(initial, b"initial");
                assert!(!body.is_end_stream());
                let mut send = response.send_response(hyper::Response::builder().status(200).header("x-test", "h2").body(()).unwrap(), false).unwrap();
                // Consume an entire connection window without releasing it, so
                // the following upload command cannot be acknowledged yet.
                let mut upload = 0;
                while upload < 65_535 - 7 {
                    let data = body.data().await.unwrap().unwrap();
                    assert!(data.iter().all(|byte| *byte == 0xff));
                    upload += data.len();
                }
                assert!(!body.is_end_stream());
                send.send_data(Bytes::from_static(b"during-upload"), false).unwrap();
                unblock_rx.await.unwrap();
                body.flow_control().release_capacity(upload).unwrap();
                while let Some(data) = body.data().await {
                    let data = data.unwrap();
                    assert!(data.iter().all(|byte| *byte == 0xff));
                    upload += data.len();
                    body.flow_control().release_capacity(data.len()).unwrap();
                }
                assert_eq!(upload, 128 * 1024);
                send.send_data(Bytes::from_static(b"after-finish"), false).unwrap();
                let mut trailers = hyper::HeaderMap::new();
                trailers.insert("x-test-trailer", "done".parse().unwrap());
                send.send_trailers(trailers).unwrap();
                extra_rx.await.unwrap();
            };
            tokio::select! {
                biased;
                _ = exchange => {}
                close = poll_fn(|cx| connection.poll_closed(cx)) => panic!("premature close: {close:?}"),
            }
        };
        let (writer, reader) = duplex(1024);
        let output = Arc::new(Mutex::new(FrameWriter::new(writer)));
        let (tx, rx) = mpsc::channel(COMMAND_QUEUE);
        let (_cancel_tx, cancel_rx) = oneshot::channel();
        let worker = execute_with_config(request, rx, cancel_rx, &output, client_config);
        let ipc = async {
            let mut lines = BufReader::new(reader).lines();
            assert!(matches!(next(&mut lines).await, NativeEvent::Http2BidiHead { status: 200, headers, .. } if headers == [("x-test".to_owned(), "h2".to_owned())]));
            tx.send(Command::Send { command_id: "upload".to_owned(), data: vec![0xff; 128 * 1024].into() }).await.unwrap();
            assert!(matches!(next(&mut lines).await, NativeEvent::Http2BidiChunk { data, .. } if STANDARD.decode(data.as_bytes()).unwrap() == b"during-upload"));
            unblock_tx.send(()).unwrap();
            assert!(matches!(next(&mut lines).await, NativeEvent::Http2BidiSent { command_id, .. } if command_id == "upload"));
            tx.send(Command::Finish { command_id: "finish".to_owned() }).await.unwrap();
            let mut ack = false;
            let mut chunk = false;
            for _ in 0..2 {
                match next(&mut lines).await {
                    NativeEvent::Http2BidiSent { command_id, .. } if command_id == "finish" => ack = true,
                    NativeEvent::Http2BidiChunk { data, .. } if STANDARD.decode(data.as_bytes()).unwrap() == b"after-finish" => chunk = true,
                    _ => panic!("unexpected event after finish"),
                }
            }
            assert!(ack && chunk);
            extra_tx.send(()).unwrap();
        };
        let (terminal, (), (), ()) = tokio::join!(worker, server, ipc, tunnel);
        assert!(matches!(terminal, NativeEvent::Http2BidiEnd { .. }));
    }).await.unwrap();
}

async fn next(lines: &mut tokio::io::Lines<BufReader<tokio::io::DuplexStream>>) -> NativeEvent {
    serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap()
}

#[tokio::test]
async fn http2_bidi_cancel_sends_rst_stream_cancel() {
    timeout(Duration::from_secs(5), async {
        install_provider();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let request = request(listener.local_addr().unwrap());
        let (cancel_tx, cancel_rx) = oneshot::channel();
        let server = async {
            let (socket, _) = listener.accept().await.unwrap();
            let tls = acceptor(true).accept(socket).await.unwrap();
            let mut connection = h2::server::handshake(tls).await.unwrap();
            let (_, mut response) = connection.accept().await.unwrap().unwrap();
            let mut send = response
                .send_response(hyper::Response::new(()), false)
                .unwrap();
            let reason = tokio::select! {
                biased;
                reset = poll_fn(|cx| send.poll_reset(cx)) => reset.unwrap(),
                close = poll_fn(|cx| connection.poll_closed(cx)) => {
                    close.unwrap();
                    poll_fn(|cx| send.poll_reset(cx)).await.unwrap()
                }
            };
            assert_eq!(reason, Reason::CANCEL);
        };
        let (writer, reader) = duplex(1024);
        let output = Arc::new(Mutex::new(FrameWriter::new(writer)));
        let (_tx, rx) = mpsc::channel(COMMAND_QUEUE);
        let worker = execute_with_config(request, rx, cancel_rx, &output, client_config);
        let ipc = async {
            assert!(matches!(
                next(&mut BufReader::new(reader).lines()).await,
                NativeEvent::Http2BidiHead { .. }
            ));
            cancel_tx.send(()).unwrap();
        };
        let (terminal, (), ()) = tokio::join!(worker, server, ipc);
        assert!(matches!(terminal, NativeEvent::Cancelled { .. }));
    })
    .await
    .unwrap();
}

#[tokio::test]
async fn http2_bidi_requires_negotiated_h2() {
    install_provider();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let request = request(listener.local_addr().unwrap());
    let server = async {
        let (socket, _) = listener.accept().await.unwrap();
        let tls = acceptor(false).accept(socket).await.unwrap();
        assert_eq!(tls.get_ref().1.alpn_protocol(), None);
    };
    let output = Arc::new(Mutex::new(FrameWriter::new(Vec::new())));
    let (_tx, rx) = mpsc::channel(COMMAND_QUEUE);
    let (_cancel_tx, cancel_rx) = oneshot::channel();
    let (terminal, ()) = timeout(Duration::from_secs(5), async {
        tokio::join!(
            execute_with_config(request, rx, cancel_rx, &output, client_config),
            server
        )
    })
    .await
    .unwrap();
    assert!(
        matches!(terminal, NativeEvent::Http2BidiError { failure_phase, retryable_same_contract: false, .. } if failure_phase == "connect")
    );
}

#[tokio::test]
async fn http2_bidi_early_response_end_does_not_wait_for_finish() {
    install_provider();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let request = request(listener.local_addr().unwrap());
    let (terminal_tx, terminal_rx) = oneshot::channel();
    let server = async {
        let (socket, _) = listener.accept().await.unwrap();
        let tls = acceptor(true).accept(socket).await.unwrap();
        let mut connection = h2::server::handshake(tls).await.unwrap();
        let (request, mut response) = connection.accept().await.unwrap().unwrap();
        let body = request.into_body();
        assert!(!body.is_end_stream());
        let _response = response
            .send_response(
                hyper::Response::builder().status(401).body(()).unwrap(),
                true,
            )
            .unwrap();
        let mut terminal_rx = std::pin::pin!(terminal_rx);
        tokio::select! {
            result = &mut terminal_rx => result.unwrap(),
            closed = poll_fn(|cx| connection.poll_closed(cx)) => {
                closed.unwrap();
                terminal_rx.await.unwrap();
            }
        }
        drop(body);
    };
    let (writer, reader) = duplex(1024);
    let output = Arc::new(Mutex::new(FrameWriter::new(writer)));
    let (_tx, rx) = mpsc::channel(COMMAND_QUEUE);
    let (_cancel_tx, cancel_rx) = oneshot::channel();
    let worker = async {
        let terminal = execute_with_config(request, rx, cancel_rx, &output, client_config).await;
        emit(&output, &terminal).await.unwrap();
    };
    let ipc = async {
        let mut lines = BufReader::new(reader).lines();
        assert!(matches!(
            next(&mut lines).await,
            NativeEvent::Http2BidiHead { status: 401, .. }
        ));
        assert!(matches!(
            next(&mut lines).await,
            NativeEvent::Http2BidiEnd { .. }
        ));
        terminal_tx.send(()).unwrap();
    };
    timeout(Duration::from_secs(5), async {
        tokio::join!(worker, server, ipc)
    })
    .await
    .expect("401 END_STREAM must terminate with the upload still open");
}

#[tokio::test]
async fn http2_bidi_rejected_origin_and_https_proxy_certificates_set_ipc_flags() {
    install_provider();
    for proxy in [false, true] {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let mut request = request(addr);
        if proxy {
            request.proxy_url = Some(format!("https://localhost:{}", addr.port()));
        }
        let server = async {
            let (socket, _) = listener.accept().await.unwrap();
            assert!(acceptor(!proxy).accept(socket).await.is_err());
        };
        let (writer, reader) = duplex(1024);
        let output = Arc::new(Mutex::new(FrameWriter::new(writer)));
        let (_tx, rx) = mpsc::channel(COMMAND_QUEUE);
        let (_cancel_tx, cancel_rx) = oneshot::channel();
        let worker = async {
            let terminal = execute_with_config(request, rx, cancel_rx, &output, || {
                Ok(client_config_with_roots(rustls::RootCertStore::empty()))
            })
            .await;
            emit(&output, &terminal).await.unwrap();
        };
        let ipc = async {
            let mut lines = BufReader::new(reader).lines();
            let event: serde_json::Value =
                serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
            assert_eq!(
                event,
                serde_json::json!({
                    "type": "http2_bidi_error",
                    "request_id": "cursor",
                    "command_id": null,
                    "message": "native HTTP/2 connection failed",
                    "failure_phase": "connect",
                    "retryable_same_contract": false,
                    "is_tls_verification_failure": true,
                }),
                "HTTPS proxy: {proxy}"
            );
        };
        timeout(Duration::from_secs(5), async {
            tokio::join!(worker, server, ipc)
        })
        .await
        .unwrap();
    }
}

#[tokio::test]
async fn http2_bidi_http1_only_alpn_alert_is_not_retryable() {
    install_provider();
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let request = request(listener.local_addr().unwrap());
    let server = async {
        let (socket, _) = listener.accept().await.unwrap();
        let error = acceptor_with_alpn(Some(b"http/1.1"))
            .accept(socket)
            .await
            .unwrap_err();
        assert!(matches!(
            error
                .get_ref()
                .and_then(|inner| inner.downcast_ref::<rustls::Error>()),
            Some(rustls::Error::NoApplicationProtocol)
        ));
    };
    let output = Arc::new(Mutex::new(FrameWriter::new(Vec::new())));
    let (_tx, rx) = mpsc::channel(COMMAND_QUEUE);
    let (_cancel_tx, cancel_rx) = oneshot::channel();
    let (terminal, ()) = timeout(Duration::from_secs(5), async {
        tokio::join!(
            execute_with_config(request, rx, cancel_rx, &output, client_config),
            server
        )
    })
    .await
    .unwrap();
    assert_eq!(
        serde_json::to_value(terminal).unwrap(),
        serde_json::json!({
            "type": "http2_bidi_error",
            "request_id": "cursor",
            "command_id": null,
            "message": "native HTTP/2 connection failed",
            "failure_phase": "connect",
            "retryable_same_contract": false,
            "is_tls_verification_failure": false,
        })
    );
}
