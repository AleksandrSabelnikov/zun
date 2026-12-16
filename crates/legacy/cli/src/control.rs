//! Private control channel for a manually started, single-model server.
use std::{
    fs,
    io::{Read, Write},
    os::unix::{
        fs::{DirBuilderExt, FileTypeExt, PermissionsExt},
        net::UnixListener,
    },
    sync::{Mutex, OnceLock},
    time::{Duration, Instant},
};

use anyhow::{Result, ensure};
use serde_json::{Value, json};

pub static SHUTDOWN: OnceLock<rocket::Shutdown> = OnceLock::new();
pub static SAMPLE: Mutex<Value> = Mutex::new(Value::Null);

pub fn listen(model: &str, profile: &str, port: u16) -> Result<()> {
    let dir = dirs::home_dir().ok_or_else(|| anyhow::anyhow!("HOME unavailable"))?.join(".cache/zun");
    fs::DirBuilder::new().recursive(true).mode(0o700).create(&dir)?;
    let meta = dir.symlink_metadata()?;
    ensure!(meta.is_dir() && meta.permissions().mode() & 0o077 == 0, "private ZUN directory required");
    let path = dir.join("control.sock");
    // The exclusive server lock is held for the life of this process.
    if let Ok(meta) = path.symlink_metadata() {
        ensure!(meta.file_type().is_socket(), "unexpected control path");
        fs::remove_file(&path)?;
    }
    let listener = UnixListener::bind(&path)?;
    let name = std::path::Path::new(model).file_name().unwrap_or_default().to_string_lossy().into_owned();
    let profile = profile.to_owned();
    let started = Instant::now();
    std::thread::Builder::new().name("zun-control".into()).spawn(move || {
        for connection in listener.incoming() {
            let Ok(mut client) = connection else { break };
            let timeout = Some(Duration::from_secs(1));
            if client.set_read_timeout(timeout).is_err() || client.set_write_timeout(timeout).is_err() {
                continue;
            }
            let mut action = [0; 1];
            if client.read_exact(&mut action).is_err() {
                continue;
            }
            match action[0] {
                b'?' => {
                    let (passes, matched, bypassed) = uzu_engine::quiet::draft_totals();
                    let sample = SAMPLE.lock().unwrap().clone();
                    let info = json!({
                        "state": if SHUTDOWN.get().is_some() { "ready" } else { "loading" },
                        "model": name, "profile": profile, "port": port, "uptime_s": started.elapsed().as_secs(),
                        "telemetry": sample, "returned_tokens": uzu_engine::quiet::returned_tokens(),
                        "dflash": {"passes": passes, "matched": matched, "bypassed": bypassed}
                    });
                    let _ = writeln!(client, "{info}");
                },
                b'!' => {
                    let _ = fs::remove_file(&path);
                    let _ = writeln!(client, "{{\"state\":\"stopping\"}}");
                    if let Some(shutdown) = SHUTDOWN.get() {
                        shutdown.clone().notify();
                        break;
                    }
                    // Rocket has not launched yet; abort a pending load.
                    std::process::exit(0);
                },
                _ => {},
            }
        }
    })?;
    Ok(())
}
