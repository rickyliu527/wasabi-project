//! Native baseline (group N): std-only HTTP/1.1 server with the same contract
//! as WasmBox: `GET /{app}` or `POST /{app}` with JSON `{"parameter": "..."}`;
//! response body `WASM output: <line>\n`, header `Execution-Time` (ms).
//! The function runs in-process on the connection's thread (thread per
//! connection, keep-alive), mirroring WasmBox's goroutine-per-request model.
//! `APP_KIND` fixes which workload this service runs; the path segment is the
//! logical app id and is echoed only.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::time::Instant;

fn extract_parameter(body: &str) -> String {
    // Minimal extractor for {"parameter":"..."}; our parameters never contain quotes.
    if let Some(i) = body.find("\"parameter\"") {
        let rest = &body[i + 11..];
        if let Some(q1) = rest.find('"') {
            let rest2 = &rest[q1 + 1..];
            if let Some(q2) = rest2.find('"') {
                return rest2[..q2].to_string();
            }
        }
    }
    String::new()
}

fn handle(stream: TcpStream, kind: &str) {
    let _ = stream.set_nodelay(true);
    let mut reader = BufReader::new(stream.try_clone().expect("clone"));
    let mut out = stream;
    loop {
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) | Err(_) => return,
            _ => {}
        }
        let mut parts = line.split_whitespace();
        let method = parts.next().unwrap_or("").to_string();
        let path = parts.next().unwrap_or("/").to_string();
        let mut content_length = 0usize;
        let mut close = false;
        loop {
            let mut h = String::new();
            if reader.read_line(&mut h).unwrap_or(0) == 0 {
                return;
            }
            let h = h.trim_end();
            if h.is_empty() {
                break;
            }
            if let Some((k, v)) = h.split_once(':') {
                let k = k.trim().to_ascii_lowercase();
                let v = v.trim();
                if k == "content-length" {
                    content_length = v.parse().unwrap_or(0);
                } else if k == "connection" && v.eq_ignore_ascii_case("close") {
                    close = true;
                }
            }
        }
        let mut body = vec![0u8; content_length];
        if content_length > 0 && reader.read_exact(&mut body).is_err() {
            return;
        }
        let (status, text, exec_ms) = if path == "/healthz" {
            ("200 OK", "ok\n".to_string(), 0u128)
        } else if method == "GET" || method == "POST" {
            let param = extract_parameter(&String::from_utf8_lossy(&body));
            let t0 = Instant::now();
            match wfuncs::dispatch(kind, &param) {
                Some(r) => ("200 OK", format!("WASM output: {}\n", r), t0.elapsed().as_millis()),
                None => ("500 Internal Server Error", "Failed to run module\n".into(), 0),
            }
        } else {
            ("405 Method Not Allowed", "method\n".into(), 0)
        };
        let resp = format!(
            "HTTP/1.1 {}\r\nContent-Type: text/plain\r\nContent-Length: {}\r\nExecution-Time: {}\r\nX-App-Path: {}\r\n{}\r\n{}",
            status,
            text.len(),
            exec_ms,
            path,
            if close { "Connection: close\r\n" } else { "" },
            text
        );
        if out.write_all(resp.as_bytes()).is_err() || close {
            return;
        }
    }
}

fn main() {
    let kind = std::env::var("APP_KIND").unwrap_or_else(|_| "hello".into());
    if wfuncs::dispatch(&kind, "n=2 mib=0 records=1").is_none() {
        eprintln!("unknown APP_KIND {}", kind);
        std::process::exit(2);
    }
    let port = std::env::var("PORT").unwrap_or_else(|_| "8080".into());
    let listener = TcpListener::bind(format!("0.0.0.0:{}", port)).expect("bind");
    eprintln!("native-server kind={} listening on {}", kind, port);
    for s in listener.incoming().flatten() {
        let k = kind.clone();
        std::thread::spawn(move || handle(s, &k));
    }
}
