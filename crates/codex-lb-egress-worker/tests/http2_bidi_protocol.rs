use std::process::Stdio;
use std::time::Duration;

use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpListener;
use tokio::process::Command;

#[tokio::test]
async fn http2_bidi_ipc_rejects_queue_overflow_and_cancels_pending_tls() {
    tokio::time::timeout(Duration::from_secs(8), async {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let mut helper = Command::new(env!("CARGO_BIN_EXE_codex-lb-native-egress"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        let mut stdin = helper.stdin.take().unwrap();
        let mut lines = BufReader::new(helper.stdout.take().unwrap()).lines();
        stdin.write_all(b"{\"type\":\"client_hello\",\"min_protocol_version\":1,\"max_protocol_version\":1}\n").await.unwrap();
        let hello: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(hello["type"], "server_hello");
        assert!(hello["capabilities"].as_array().unwrap().contains(&json!("http2_bidi_v1")));

        let mut commands = format!("{}\n", json!({
            "type": "http2_bidi_open", "request_id": "cursor", "method": "POST",
            "url": format!("https://{}/run", listener.local_addr().unwrap()),
            "headers": [], "body": "aW5pdGlhbA==", "connect_timeout_ms": 60000,
        }));
        for command_id in 0..8 {
            commands.push_str(&format!("{}\n", json!({
                "type": "http2_bidi_send_bytes", "request_id": "cursor", "command_id": command_id.to_string(), "data": "AA==",
            })));
        }
        commands.push_str("{\"type\":\"http2_bidi_finish\",\"request_id\":\"cursor\",\"command_id\":\"finish\"}\n");
        stdin.write_all(commands.as_bytes()).await.unwrap();
        // Accept TCP but leave the TLS handshake pending so upload commands stay queued.
        let (_socket, _) = listener.accept().await.unwrap();
        let full: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(full, json!({
            "type": "http2_bidi_error", "request_id": "cursor", "command_id": "finish",
            "message": "native HTTP/2 command channel is full", "failure_phase": "setup",
            "retryable_same_contract": false, "is_tls_verification_failure": false,
        }));
        stdin.write_all(b"{\"type\":\"cancel\",\"request_id\":\"cursor\"}\n").await.unwrap();
        let cancelled: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(cancelled, json!({"type": "cancelled", "request_id": "cursor"}));
        drop(stdin);
        assert!(helper.wait().await.unwrap().success());
        assert!(lines.next_line().await.unwrap().is_none());
    }).await.unwrap();
}
