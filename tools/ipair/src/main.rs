//! mg-ipair: the pairing file the iOS Muse Gadget app needs on iOS / iPadOS 17–26,
//! made on a computer over USB (on-device pairing only exists from 27 on).
//!
//! It does what idevice_pair (github.com/jkcoxson/idevice_pair, src/backend/pairing.rs)
//! does, with the same idevice crate the iOS bridge vendors:
//!
//! 1. usbmuxd (macOS built in; Windows: Apple Mobile Device Service from the Apple
//!    Devices app / iTunes, 127.0.0.1:27015; Linux: the usbmuxd daemon) lists the device.
//! 2. Trust: the computer's own lockdown pair record from usbmuxd; when there is none
//!    (or the device forgot it), lockdown Pair (the device shows 「信任此电脑？」 and
//!    asks for its passcode) and the record is saved back to usbmuxd, as `idevicepair
//!    pair` does, so the system knows the device too.
//! 3. Remote pairing (recommended): a fresh RPPairing identity (Ed25519 keys) paired
//!    over `com.apple.dt.remotepairingdeviced.lockdown` (remotepairingdeviced reached
//!    through the trusted lockdown session: no second prompt), then verified on a
//!    second connection, exactly like idevice_pair's "Remote pairing".
//!    Lockdown (fallback): the pair record itself, with its UDID.
//! 4. The file is written to --out (mode 0600). Its contents are never printed.
//!
//! Output: one JSON object per line on stdout. Progress lines have "event":"progress";
//! the last line has "event":"result" and "ok". Nothing secret is ever printed.
//!
//!   mg-ipair list
//!   mg-ipair pair --kind rp|lockdown --out FILE [--udid UDID] [--timeout SECONDS] [--no-wifi-debugging]
//!   mg-ipair version

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use idevice::lockdown::LockdownClient;
use idevice::pairing_file::PairingFile;
use idevice::provider::UsbmuxdProvider;
use idevice::remote_pairing::{RemotePairingLockdownService, RpPairingFile};
use idevice::usbmuxd::{Connection, UsbmuxdAddr, UsbmuxdConnection, UsbmuxdDevice};
use idevice::{IdeviceError, IdeviceService};
use serde_json::{json, Value};

const DESCRIBE_TIMEOUT: Duration = Duration::from_secs(5);
const STEP_TIMEOUT: Duration = Duration::from_secs(60);
const DEFAULT_TRUST_TIMEOUT: u64 = 180;

fn emit(v: Value) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{v}");
    let _ = out.flush();
}

fn progress(step: &str, message: &str) {
    emit(json!({"event": "progress", "step": step, "message": message}));
}

struct Fail {
    code: &'static str,
    error: String,
}

fn fail(code: &'static str, error: impl Into<String>) -> Fail {
    Fail { code, error: error.into() }
}

fn text(e: &IdeviceError) -> String {
    let mut s = e.to_string();
    let mut src = std::error::Error::source(e);
    while let Some(c) = src {
        s = format!("{s}: {c}");
        src = c.source();
    }
    s
}

/// The label this computer pairs under: a new one for every file, as idevice_pair does
/// (an RP identity's identifier is derived from it, so each file is a new identity).
fn host_label() -> String {
    let id = uuid::Uuid::new_v4().simple().to_string();
    format!("MuseGadget-{}", &id[..6])
}

fn addr() -> UsbmuxdAddr {
    UsbmuxdAddr::from_env_var().unwrap_or_default()
}

async fn muxer() -> Result<UsbmuxdConnection, Fail> {
    match addr().connect(0).await {
        Ok(c) => Ok(c),
        Err(e) => Err(fail("no_usbmuxd", format!("usbmuxd not reachable: {}", text(&e)))),
    }
}

fn connection_name(c: &Connection) -> &'static str {
    match c {
        Connection::Usb => "usb",
        Connection::Network(_) => "network",
        Connection::Unknown(_) => "unknown",
    }
}

async fn string_value(client: &mut LockdownClient, key: &str) -> Option<String> {
    client.get_value(Some(key), None).await.ok()?.as_string().map(str::to_owned)
}

/// DeveloperModeStatus (iOS 16+; None on older systems or without a session).
async fn developer_mode(client: &mut LockdownClient) -> Option<bool> {
    client
        .get_value(Some("DeveloperModeStatus"), Some("com.apple.security.mac.amfi"))
        .await
        .ok()?
        .as_boolean()
}

async fn describe(device: &UsbmuxdDevice) -> Value {
    let provider = device.to_provider(addr(), host_label());
    let mut info = json!({
        "udid": device.udid,
        "connection": connection_name(&device.connection_type),
    });
    let work = async {
        let mut client = LockdownClient::connect(&provider).await.map_err(|e| text(&e))?;
        for (key, name) in [
            ("DeviceName", "name"),
            ("ProductType", "model"),
            ("ProductVersion", "version"),
            ("BuildVersion", "build"),
            ("DeviceClass", "device_class"),
        ] {
            if let Some(v) = string_value(&mut client, key).await {
                info[name] = json!(v);
            }
        }
        // Trusted = usbmuxd holds a record the device still accepts.
        let record = match muxer().await {
            Ok(mut m) => m.get_pair_record(&device.udid).await.ok(),
            Err(_) => None,
        };
        info["pair_record"] = json!(record.is_some());
        if let Some(pf) = record {
            let mut session = LockdownClient::connect(&provider).await.map_err(|e| text(&e))?;
            match session.start_session(&pf).await {
                Ok(_) => {
                    info["trusted"] = json!(true);
                    if let Some(on) = developer_mode(&mut session).await {
                        info["developer_mode"] = json!(on);
                    }
                    if let Some(name) = string_value(&mut session, "DeviceName").await {
                        info["name"] = json!(name);
                    }
                }
                Err(e) => {
                    info["trusted"] = json!(false);
                    info["session_error"] = json!(error_code(&e));
                }
            }
        } else {
            info["trusted"] = json!(false);
        }
        Ok::<(), String>(())
    };
    match tokio::time::timeout(DESCRIBE_TIMEOUT, work).await {
        Ok(Ok(())) => {}
        Ok(Err(e)) => info["error"] = json!(e),
        Err(_) => info["error"] = json!("timed out asking the device"),
    }
    info
}

fn error_code(e: &IdeviceError) -> &'static str {
    match e {
        IdeviceError::PasswordProtected => "locked",
        IdeviceError::DeviceLocked => "locked",
        IdeviceError::UserDeniedPairing => "denied",
        IdeviceError::PairingDialogResponsePending => "pending",
        IdeviceError::InvalidHostID => "not_trusted",
        _ => "error",
    }
}

async fn list() -> Result<Value, Fail> {
    let devices = muxer().await?.get_devices().await.map_err(|e| fail("no_usbmuxd", text(&e)))?;
    let mut out = Vec::new();
    for d in &devices {
        out.push(describe(d).await);
    }
    Ok(json!({"devices": out}))
}

struct PairArgs {
    kind: String,
    out: PathBuf,
    udid: Option<String>,
    timeout: Duration,
    wifi_debugging: bool,
}

async fn pick(udid: Option<&str>) -> Result<UsbmuxdDevice, Fail> {
    let devices = muxer().await?.get_devices().await.map_err(|e| fail("no_usbmuxd", text(&e)))?;
    let usb: Vec<_> = devices.into_iter().filter(|d| d.connection_type == Connection::Usb).collect();
    match udid {
        Some(want) => usb
            .into_iter()
            .find(|d| d.udid.eq_ignore_ascii_case(want))
            .ok_or_else(|| fail("device_not_found", format!("no device {want} on USB"))),
        None => match usb.len() {
            0 => Err(fail("device_not_found", "no iPhone / iPad on USB")),
            1 => Ok(usb.into_iter().next().unwrap()),
            _ => Err(fail("several_devices", "several devices on USB: pass --udid")),
        },
    }
}

/// A lockdown session with the computer's pair record, pairing first when needed.
async fn ensure_trust(
    device: &UsbmuxdDevice,
    provider: &UsbmuxdProvider,
    label: &str,
    deadline: Instant,
) -> Result<(PairingFile, LockdownClient, bool), Fail> {
    let mut told_unlock = false;
    let mut told_trust = false;
    loop {
        let record = muxer().await?.get_pair_record(&device.udid).await.ok();
        if let Some(pf) = record {
            progress("session", "checking the existing trust");
            let mut client = LockdownClient::connect(provider).await.map_err(|e| fail("connect_failed", text(&e)))?;
            match client.start_session(&pf).await {
                Ok(_) => return Ok((pf, client, true)),
                Err(IdeviceError::InvalidHostID) => {
                    progress("stale", "the device no longer trusts this computer: asking again");
                }
                Err(e @ (IdeviceError::PasswordProtected | IdeviceError::DeviceLocked)) => {
                    if Instant::now() >= deadline {
                        return Err(fail("locked", text(&e)));
                    }
                    if !told_unlock {
                        progress("unlock", "unlock the device (enter its passcode)");
                        told_unlock = true;
                    }
                    tokio::time::sleep(Duration::from_secs(2)).await;
                    continue;
                }
                Err(e) => return Err(fail("session_failed", text(&e))),
            }
        }
        let buid = muxer().await?.get_buid().await.map_err(|e| fail("no_usbmuxd", text(&e)))?;
        let mut client = LockdownClient::connect(provider).await.map_err(|e| fail("connect_failed", text(&e)))?;
        if !told_trust {
            progress("trust", "tap Trust on the device and enter its passcode");
            told_trust = true;
        }
        let left = deadline.saturating_duration_since(Instant::now());
        let host_id = uuid::Uuid::new_v4().to_string().to_uppercase();
        match tokio::time::timeout(left, client.pair(host_id, buid, Some(label))).await {
            Ok(Ok(mut pf)) => {
                pf.udid = Some(device.udid.clone());
                let bytes = pf.clone().serialize().map_err(|e| fail("trust_failed", text(&e)))?;
                progress("trusted", "the device trusts this computer");
                if let Err(e) = muxer().await?.save_pair_record(&device.udid, bytes).await {
                    // The pairing itself worked; without the saved record the RP step
                    // cannot open its lockdown service (pair() refuses rp then).
                    progress("save_record_failed", &format!("usbmuxd did not keep the record: {}", text(&e)));
                    let mut client =
                        LockdownClient::connect(provider).await.map_err(|e| fail("connect_failed", text(&e)))?;
                    client.start_session(&pf).await.map_err(|e| fail("session_failed", text(&e)))?;
                    return Ok((pf, client, false));
                }
                tokio::time::sleep(Duration::from_millis(500)).await;
                continue; // next round opens the session with the saved record
            }
            Ok(Err(e @ (IdeviceError::PasswordProtected | IdeviceError::DeviceLocked))) => {
                if Instant::now() >= deadline {
                    return Err(fail("locked", text(&e)));
                }
                if !told_unlock {
                    progress("unlock", "unlock the device (enter its passcode), then tap Trust");
                    told_unlock = true;
                }
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
            Ok(Err(IdeviceError::UserDeniedPairing)) => {
                return Err(fail("denied", "Don't Trust was tapped on the device"));
            }
            Ok(Err(e)) => return Err(fail("trust_failed", text(&e))),
            Err(_) => return Err(fail("trust_timeout", "nobody tapped Trust on the device in time")),
        }
    }
}

async fn rp_file(provider: &UsbmuxdProvider, label: &str) -> Result<RpPairingFile, Fail> {
    let mut file = RpPairingFile::generate(label);
    for (step, message) in [
        ("rp_pair", "pairing through lockdown (RemotePairing)"),
        ("rp_verify", "checking the pairing on the device"),
    ] {
        progress(step, message);
        let work = async {
            RemotePairingLockdownService::connect(provider)
                .await?
                .into_client(label)?
                .connect(&mut file, || async { "000000".to_string() })
                .await
        };
        match tokio::time::timeout(STEP_TIMEOUT, work).await {
            Ok(Ok(())) => {}
            Ok(Err(e)) => return Err(fail("rp_failed", text(&e))),
            Err(_) => return Err(fail("rp_failed", "the device did not answer the RemotePairing step")),
        }
    }
    Ok(file)
}

fn write_private(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)?;
        }
    }
    let tmp = path.with_extension("partial");
    // Any failure after the temporary file exists (a short write, sync, or the final
    // rename) removes it, so no <out>.partial is left behind (audit of b5adc89, item 8).
    let written = (|| -> std::io::Result<()> {
        let mut opts = std::fs::OpenOptions::new();
        opts.write(true).create(true).truncate(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.mode(0o600);
        }
        let mut f = opts.open(&tmp)?;
        f.write_all(bytes)?;
        f.sync_all()?;
        drop(f);
        std::fs::rename(&tmp, path)
    })();
    if written.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    written
}

async fn pair(args: PairArgs) -> Result<Value, Fail> {
    let deadline = Instant::now() + args.timeout;
    progress("find", "looking for the device on USB");
    let device = pick(args.udid.as_deref()).await?;
    let label = host_label();
    let provider = device.to_provider(addr(), label.clone());
    let mut info = describe(&device).await;
    if let Some(o) = info.as_object_mut() {
        o.remove("error");
        o.remove("session_error");
    }
    let (pf, mut session, saved) = ensure_trust(&device, &provider, &label, deadline).await?;
    if args.kind == "rp" && !saved {
        return Err(fail("record_not_saved", "usbmuxd did not keep this computer's pair record; try the lockdown file"));
    }
    let dev_mode = developer_mode(&mut session).await;
    if let Some(v) = string_value(&mut session, "DeviceName").await {
        info["name"] = json!(v);
    }
    let mut wifi = Value::Null;
    if args.wifi_debugging {
        // idevice_pair turns this on for every USB device it opens; the network connection
        // the iOS app's lockdown fallback uses needs it.
        wifi = match session
            .set_value("EnableWifiDebugging", true.into(), Some("com.apple.mobile.wireless_lockdown"))
            .await
        {
            Ok(()) => json!(true),
            Err(e) => json!(format!("not set: {}", error_code(&e))),
        };
    }
    drop(session);
    let bytes = match args.kind.as_str() {
        "rp" => rp_file(&provider, &label).await?.to_bytes(),
        _ => {
            let mut pf = pf;
            pf.udid = Some(device.udid.clone());
            pf.serialize().map_err(|e| fail("write_failed", text(&e)))?
        }
    };
    progress("write", "saving the pairing file");
    write_private(&args.out, &bytes).map_err(|e| fail("write_failed", e.to_string()))?;
    Ok(json!({
        "kind": args.kind,
        "path": args.out.to_string_lossy(),
        "bytes": bytes.len(),
        "device": info,
        "developer_mode": dev_mode,
        "wifi_debugging": wifi,
        "host_label": label,
    }))
}

fn parse_pair(mut it: impl Iterator<Item = String>) -> Result<PairArgs, Fail> {
    let mut kind = "rp".to_string();
    let mut out = None;
    let mut udid = None;
    let mut timeout = DEFAULT_TRUST_TIMEOUT;
    let mut wifi_debugging = true;
    while let Some(a) = it.next() {
        match a.as_str() {
            "--kind" => kind = it.next().unwrap_or_default(),
            "--out" => out = it.next().map(PathBuf::from),
            "--udid" => udid = it.next(),
            "--timeout" => timeout = it.next().and_then(|s| s.parse().ok()).unwrap_or(DEFAULT_TRUST_TIMEOUT),
            "--no-wifi-debugging" => wifi_debugging = false,
            other => return Err(fail("usage", format!("unknown argument {other}"))),
        }
    }
    if kind != "rp" && kind != "lockdown" {
        return Err(fail("usage", "--kind is rp or lockdown"));
    }
    let out = out.ok_or_else(|| fail("usage", "--out FILE is needed"))?;
    Ok(PairArgs { kind, out, udid, timeout: Duration::from_secs(timeout.clamp(10, 900)), wifi_debugging })
}

fn main() {
    let mut args = std::env::args().skip(1);
    let command = args.next().unwrap_or_default();
    let rt = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .thread_stack_size(8 * 1024 * 1024)
        .build()
        .expect("tokio runtime");
    let result = match command.as_str() {
        "list" => rt.block_on(list()),
        "pair" => match parse_pair(args) {
            Ok(a) => rt.block_on(pair(a)),
            Err(e) => Err(e),
        },
        "version" => Ok(json!({"version": env!("CARGO_PKG_VERSION")})),
        _ => Err(fail("usage", "mg-ipair list | pair --kind rp|lockdown --out FILE [--udid U] [--timeout S] | version")),
    };
    let code = match result {
        Ok(mut v) => {
            v["event"] = json!("result");
            v["ok"] = json!(true);
            emit(v);
            0
        }
        Err(f) => {
            emit(json!({"event": "result", "ok": false, "error_code": f.code, "error": f.error}));
            1
        }
    };
    std::process::exit(code);
}
