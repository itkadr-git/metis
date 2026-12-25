use std::future::poll_fn;
use std::sync::Arc;
use std::time::Duration;

use base64::{Engine as _, engine::general_purpose::STANDARD};
use codex_lb_protocol::{NativeEvent, NativeHttp2BidiRequest};
use h2::client::ResponseFuture;
use h2::{Reason, SendStream};
use hyper::body::Bytes;
use hyper::{Request, Version};
use tokio::io::AsyncWrite;
use tokio::sync::{mpsc, oneshot};
use tokio::time::timeout;
use tokio_rustls::TlsConnector;

use crate::http::{error_chain_has_invalid_certificate, error_chain_has_rustls_error};
use crate::runtime::{Output, RequestError, emit};
use crate::websocket::{AsyncIo, connect_transport, native_tls_config};

pub(crate) const COMMAND_QUEUE: usize = 8;
// One maximum-size Cursor Connect frame, including its five-byte prefix.
const MAX_COMMAND_BYTES: usize = 16 * 1024 * 1024 + 5;
const WIRE_CHUNK_BYTES: usize = 16 * 1024;
const CLOSE_TIMEOUT: Duration = Duration::from_secs(1);

pub(crate) enum Command {
    Send { command_id: String, data: Bytes },
    Finish { command_id: String },
}

pub(crate) fn decode_data(data: &str) -> Option<Bytes> {
    if data.len() > MAX_COMMAND_BYTES.div_ceil(3) * 4 {
        return None;
    }
    let decoded = STANDARD.decode(data).ok()?;
    (decoded.len() <= MAX_COMMAND_BYTES).then(|| decoded.into())
}

pub(crate) fn setup_error(
    request_id: &str,
    command_id: Option<String>,
    message: &str,
) -> NativeEvent {
    failure(request_id, command_id, message, "setup", false, false)
}

fn failure(
    request_id: &str,
    command_id: Option<String>,
    message: &str,
    phase: &str,
    retryable: bool,
    tls_verification: bool,
) -> NativeEvent {
    NativeEvent::Http2BidiError {
        request_id: request_id.to_owned(),
        command_id,
        message: message.to_owned(),
        failure_phase: phase.to_owned(),
        retryable_same_contract: retryable,
        is_tls_verification_failure: tls_verification,
    }
}

pub(crate) async fn execute(
    request: NativeHttp2BidiRequest,
    commands: mpsc::Receiver<Command>,
    cancel: oneshot::Receiver<()>,
    output: &Output,
) -> NativeEvent {
    execute_with_config(request, commands, cancel, output, || {
        native_tls_config().map_err(Into::into)
    })
    .await
}

async fn execute_with_config<W: AsyncWrite + Unpin>(
    request: NativeHttp2BidiRequest,
    commands: mpsc::Receiver<Command>,
    mut cancel: oneshot::Receiver<()>,
    output: &Output<W>,
    tls_config: impl FnOnce() -> Result<Arc<rustls::ClientConfig>, RequestError>,
) -> NativeEvent {
    let id = request.request_id.as_str();
    let cancelled = || NativeEvent::Cancelled {
        request_id: id.to_owned(),
    };
    let Ok(head) = request_head(&request) else {
        return setup_error(id, None, "native helper rejected the HTTP/2 request");
    };
    let Some(body) = request
        .body
        .as_deref()
        .map_or_else(|| Some(Bytes::new()), decode_data)
    else {
        return setup_error(id, None, "native helper rejected HTTP/2 body data");
    };
    let connect = timeout(
        Duration::from_millis(request.connect_timeout_ms),
        connect(&head, &request, tls_config),
    );
    let (sender, mut connection) = tokio::select! {
        biased;
        _ = &mut cancel => return cancelled(),
        result = connect => match result {
            Ok(Ok(connected)) => connected,
            Ok(Err(error)) => {
                let tls = error_chain_has_invalid_certificate(error.as_ref());
                // ALPN mismatch is a contract failure, not a transient network failure.
                let alpn_mismatch = error.is::<AlpnMismatch>() || error_chain_has_rustls_error(error.as_ref(), |error| {
                    matches!(error, rustls::Error::NoApplicationProtocol
                        | rustls::Error::AlertReceived(rustls::AlertDescription::NoApplicationProtocol))
                });
                let retryable = !tls && !alpn_mismatch;
                return failure(id, None, "native HTTP/2 connection failed", "connect", retryable, tls);
            }
            Err(_) => return failure(id, None, "native HTTP/2 connection timed out", "connect", true, false),
        },
    };
    let (done_tx, done_rx) = oneshot::channel();
    // Keep polling the connection after dropping stream handles: the queued RST
    // must reach the socket before its driver is dropped.
    let driver = async {
        tokio::select! {
            _ = &mut connection => {}
            _ = done_rx => { let _ = timeout(CLOSE_TIMEOUT, &mut connection).await; }
        }
    };
    let exchange = async {
        let event = open_stream(sender, head, body, commands, &mut cancel, output, id).await;
        let _ = done_tx.send(());
        event
    };
    tokio::join!(exchange, driver).0
}

fn request_head(request: &NativeHttp2BidiRequest) -> Result<Request<()>, RequestError> {
    let mut builder = Request::builder()
        .version(Version::HTTP_2)
        .method(request.method.as_str())
        .uri(request.url.as_str());
    for (name, value) in &request.headers {
        builder = builder.header(name, value);
    }
    let head = builder.body(())?;
    if head.uri().scheme_str() != Some("https") || head.uri().host().is_none() {
        return Err("expected an HTTPS URL".into());
    }
    Ok(head)
}

#[derive(Debug)]
struct AlpnMismatch;

impl std::fmt::Display for AlpnMismatch {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str("server did not negotiate h2")
    }
}

impl std::error::Error for AlpnMismatch {}

type TlsStream = tokio_rustls::client::TlsStream<Box<dyn AsyncIo>>;

async fn connect(
    head: &Request<()>,
    request: &NativeHttp2BidiRequest,
    tls_config: impl FnOnce() -> Result<Arc<rustls::ClientConfig>, RequestError>,
) -> Result<
    (
        h2::client::SendRequest<Bytes>,
        h2::client::Connection<TlsStream, Bytes>,
    ),
    RequestError,
> {
    let host = head.uri().host().expect("validated host");
    let port = head.uri().port_u16().unwrap_or(443);
    let config = tls_config()?;
    let socket = connect_transport(host, port, request.proxy_url.as_deref(), &config).await?;
    // The proxy TLS handshake uses the shared defaults; ALPN h2 is only for the origin.
    let mut config = Arc::unwrap_or_clone(config);
    config.alpn_protocols = vec![b"h2".to_vec()];
    let server_name = rustls::pki_types::ServerName::try_from(
        host.trim_start_matches('[')
            .trim_end_matches(']')
            .to_owned(),
    )?;
    let tls = TlsConnector::from(Arc::new(config))
        .connect(server_name, socket)
        .await?;
    if tls.get_ref().1.alpn_protocol() != Some(b"h2") {
        return Err(AlpnMismatch.into());
    }
    Ok(h2::client::Builder::new()
        .max_send_buffer_size(WIRE_CHUNK_BYTES)
        .handshake(tls)
        .await?)
}

async fn open_stream(
    sender: h2::client::SendRequest<Bytes>,
    head: Request<()>,
    body: Bytes,
    commands: mpsc::Receiver<Command>,
    cancel: &mut oneshot::Receiver<()>,
    output: &Output<impl AsyncWrite + Unpin>,
    id: &str,
) -> NativeEvent {
    let cancelled = || NativeEvent::Cancelled {
        request_id: id.to_owned(),
    };
    let opened = tokio::select! {
        biased;
        _ = &mut *cancel => return cancelled(),
        result = sender.ready() => result.and_then(|mut sender| sender.send_request(head, false)),
    };
    let Ok((response, mut send)) = opened else {
        return failure(
            id,
            None,
            "native HTTP/2 request could not be opened",
            "protocol",
            false,
            false,
        );
    };
    let result = tokio::select! {
        biased;
        _ = cancel => None,
        result = async {
            let mut response = std::pin::pin!(receive_response(response, output, id));
            tokio::select! {
                biased;
                upload = drive_upload(&mut send, body, commands, output, id) => {
                    match upload {
                        Ok(()) => (response.await, false),
                        Err(error) => (Err(error), true),
                    }
                }
                download = &mut response => (download, true),
            }
        } => Some(result),
    };
    match result {
        None => {
            send.send_reset(Reason::CANCEL);
            cancelled()
        }
        Some((Ok(()), upload_open)) => {
            if upload_open {
                send.send_reset(Reason::CANCEL);
            }
            NativeEvent::Http2BidiEnd {
                request_id: id.to_owned(),
            }
        }
        Some((Err(event), _)) => {
            send.send_reset(Reason::CANCEL);
            *event
        }
    }
}

type ExchangeResult = Result<(), Box<NativeEvent>>;

fn exchange_failure(id: &str, command_id: Option<String>, error: h2::Error) -> Box<NativeEvent> {
    let phase = if error.is_io() {
        "transport"
    } else {
        "protocol"
    };
    Box::new(failure(
        id,
        command_id,
        "native HTTP/2 stream failed",
        phase,
        false,
        false,
    ))
}

fn output_failure(id: &str) -> Box<NativeEvent> {
    Box::new(failure(
        id,
        None,
        "native helper output failed",
        "helper_write",
        false,
        false,
    ))
}

async fn receive_response(
    response: ResponseFuture,
    output: &Output<impl AsyncWrite + Unpin>,
    id: &str,
) -> ExchangeResult {
    let (parts, mut body) = response
        .await
        .map_err(|error| exchange_failure(id, None, error))?
        .into_parts();
    emit(
        output,
        &NativeEvent::Http2BidiHead {
            request_id: id.to_owned(),
            status: parts.status.as_u16(),
            headers: parts
                .headers
                .iter()
                .map(|(name, value)| {
                    (
                        name.as_str().to_owned(),
                        String::from_utf8_lossy(value.as_bytes()).into_owned(),
                    )
                })
                .collect(),
        },
    )
    .await
    .map_err(|_| output_failure(id))?;
    while let Some(data) = body.data().await {
        let data = data.map_err(|error| exchange_failure(id, None, error))?;
        if !data.is_empty() {
            emit(
                output,
                &NativeEvent::Http2BidiChunk {
                    request_id: id.to_owned(),
                    data: STANDARD.encode(&data),
                },
            )
            .await
            .map_err(|_| output_failure(id))?;
            body.flow_control()
                .release_capacity(data.len())
                .map_err(|error| exchange_failure(id, None, error))?;
        }
    }
    Ok(())
}

async fn drive_upload(
    send: &mut SendStream<Bytes>,
    body: Bytes,
    mut commands: mpsc::Receiver<Command>,
    output: &Output<impl AsyncWrite + Unpin>,
    id: &str,
) -> ExchangeResult {
    send_bytes(send, body)
        .await
        .map_err(|error| exchange_failure(id, None, error))?;
    loop {
        let command = tokio::select! {
            reset = poll_fn(|cx| send.poll_reset(cx)) => {
                return Err(exchange_failure(id, None, reset.map_or_else(|error| error, h2::Error::from)));
            }
            command = commands.recv() => command,
        };
        let (command_id, result, finished) = match command {
            Some(Command::Send { command_id, data }) => {
                (command_id, send_bytes(send, data).await, false)
            }
            Some(Command::Finish { command_id }) => {
                (command_id, send.send_data(Bytes::new(), true), true)
            }
            None => {
                return Err(Box::new(setup_error(
                    id,
                    None,
                    "native HTTP/2 command channel closed",
                )));
            }
        };
        if let Err(error) = result {
            return Err(exchange_failure(id, Some(command_id), error));
        }
        emit(
            output,
            &NativeEvent::Http2BidiSent {
                request_id: id.to_owned(),
                command_id,
            },
        )
        .await
        .map_err(|_| output_failure(id))?;
        if finished {
            return Ok(());
        }
    }
}

async fn send_bytes(send: &mut SendStream<Bytes>, mut data: Bytes) -> Result<(), h2::Error> {
    while !data.is_empty() {
        send.reserve_capacity(data.len().min(WIRE_CHUNK_BYTES));
        while send.capacity() == 0 {
            poll_fn(|cx| send.poll_capacity(cx))
                .await
                .ok_or_else(|| h2::Error::from(Reason::STREAM_CLOSED))??;
        }
        let len = data.len().min(send.capacity()).min(WIRE_CHUNK_BYTES);
        send.send_data(data.split_to(len), false)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests;
