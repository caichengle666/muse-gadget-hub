//! musebridge: the iPhone controlling itself through its own developer services.
//!
//! With a loopback VPN (LocalDevVPN, Shadowrocket "Include Route 10.7.0.1/32",
//! Loon IP Rewrite reflect...) connections from this app to 10.7.0.1 reach the
//! phone's RemotePairing service. From there:
//!   pair once (the phone shows a code under Settings > Developer Mode)
//!   -> TLS-PSK CoreDevice tunnel -> userspace TCP -> RSD
//!   -> DVT screenshot, displayservice media stream + HID touch/keys.
//!
//! Every call is blocking and returns a JSON string the caller frees with
//! `mg_free`: {"ok":true,...} or {"ok":false,"error":"..."}. Call from a
//! background queue. Built on idevice (MIT, Jackson Coxson); the media-stream
//! helper and the key table follow idevice's tools (MIT).

use std::ffi::{c_char, CStr, CString};
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::path::PathBuf;
use std::sync::Mutex as StdMutex;
use std::time::Duration;

use idevice::core_device::hid::{self, ButtonState, IndigoHidClient, UniversalHidServiceClient};
use idevice::core_device::{
    build_screen_audio_offer, build_screen_video_offer, build_start_audio_parameters,
    build_start_video_parameters, build_liveness, is_rtcp, CallInfoBlob, DisplayServiceClient, ReportBlock,
    SenderReport,
};
use idevice::lockdown::LockdownClient;
use idevice::cryptexd::{self, Cryptex1Assets, CryptexInstallRequest, CryptexdClient};
use idevice::mobile_image_mounter::ImageMounter;
use idevice::remote_pairing::{
    connect_tls_psk_tunnel_native, PairableHost, PairableHostInfo, RemotePairingClient, RpPairingFile,
    RpPairingSocket, RpPairingSocketProvider,
};
use idevice::rsd::RsdHandshake;
use idevice::tcp::handle::AdapterHandle;
use idevice::{ReadWrite, RsdService};
use once_cell::sync::Lazy;
use serde_json::{json, Value};
use tokio::runtime::Runtime;
use tokio::sync::{oneshot, Mutex};

mod lockpair;
mod more;

const HOST_NAME: &str = "Muse Gadget";
/// A real Mac model, so the phone shows a computer icon (an unknown model such
/// as idevice's default "computer-model" may be left out of the list).
const HOST_MODEL: &str = "Mac17,7";
const PAIRING_PORT: u16 = 49152;
const PAIRING_FILE: &str = "rp_pairing.plist";
const CONNECT_TIMEOUT: Duration = Duration::from_secs(8);
/// What we (the controller) support for screen sharing (Device Hub sends 140).
const CLIENT_SUPPORTED_FEATURES: u64 = 140;

static RT: Lazy<Runtime> = Lazy::new(|| {
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .expect("tokio runtime")
});

struct Conn {
    adapter: AdapterHandle,
    handshake: RsdHandshake,
}

static DIR: StdMutex<Option<PathBuf>> = StdMutex::new(None);
static CONN: Lazy<Mutex<Option<Conn>>> = Lazy::new(|| Mutex::new(None));
/// Counts the tunnels opened: anything holding a connection made on an older
/// one (the XCTest sessions) knows it is gone.
pub(crate) static TUNNEL_EPOCH: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
/// Pairing in progress: its state for mg_pair_state, and where a PIN goes.
static PAIR_STATE: StdMutex<Value> = StdMutex::new(Value::Null);
/// The waiting attempt's number with its sender.
static PIN_TX: StdMutex<Option<(u64, oneshot::Sender<String>)>> = StdMutex::new(None);
/// Each pairing attempt's number: a task from an older attempt never writes the state.
static PAIR_GEN: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
/// The running pairing task, aborted when a new attempt starts.
static PAIR_TASK: StdMutex<Option<tokio::task::JoinHandle<()>>> = StdMutex::new(None);
/// Longest the phone's code may take to be typed in (mg_pair_pin).
const PIN_WAIT: Duration = Duration::from_secs(300);
/// What happened on the wire during on-device pairing, oldest first (mg_pair_state "steps").
static STEPS: StdMutex<Vec<String>> = StdMutex::new(Vec::new());
const HOST_IRK_FILE: &str = "host_alt_irk";
/// The phone's `_remotepairing._tcp` port (dynamic; the app finds it over Bonjour).
static RP_PORT: std::sync::atomic::AtomicU16 = std::sync::atomic::AtomicU16::new(0);
const RP_PORT_FILE: &str = "rp_port";

fn rp_port() -> u16 {
    let p = RP_PORT.load(std::sync::atomic::Ordering::Relaxed);
    if p != 0 {
        return p;
    }
    dir()
        .ok()
        .and_then(|d| std::fs::read_to_string(d.join(RP_PORT_FILE)).ok())
        .and_then(|t| t.trim().parse().ok())
        .unwrap_or(PAIRING_PORT)
}

/// Use this port for RemotePairing (0 = back to the saved one / 49152). Saved for next launch.
#[no_mangle]
pub extern "C" fn mg_set_rp_port(port: u16) -> *mut c_char {
    RP_PORT.store(port, std::sync::atomic::Ordering::Relaxed);
    if port != 0 {
        if let Ok(d) = dir() {
            let _ = std::fs::write(d.join(RP_PORT_FILE), port.to_string());
        }
    }
    out(json!({"ok": true, "port": rp_port()}))
}

fn out(v: Value) -> *mut c_char {
    CString::new(v.to_string()).unwrap_or_default().into_raw()
}

fn err(e: impl std::fmt::Display) -> Value {
    json!({"ok": false, "error": e.to_string()})
}

fn arg(p: *const c_char) -> String {
    if p.is_null() {
        return String::new();
    }
    unsafe { CStr::from_ptr(p) }.to_string_lossy().into_owned()
}

/// Run `f` on the runtime, turning a panic into an error instead of a crash.
fn guarded<F>(f: F) -> *mut c_char
where
    F: std::future::Future<Output = Result<Value, String>>,
{
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| RT.block_on(f)));
    out(match r {
        Ok(Ok(mut v)) => {
            if let Some(m) = v.as_object_mut() {
                m.entry("ok").or_insert(Value::Bool(true));
            }
            v
        }
        Ok(Err(e)) => err(e),
        Err(_) => err("internal error (panic)"),
    })
}

/// `RT.block_on(f)` for FFI calls that cannot go through `guarded` whole: a panic
/// becomes an error instead of unwinding into Swift (an abort), and a future that
/// never finishes gives up after `limit` instead of blocking the caller forever.
/// The timeout is built inside the runtime: tokio::time::timeout outside it panics
/// (no reactor), which made every caller (XCTest authorize, WDA, location, pairing) fail.
pub(crate) fn block_bounded<T>(limit: Duration, f: impl std::future::Future<Output = T>) -> Result<T, String> {
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| RT.block_on(async move { tokio::time::timeout(limit, f).await }))) {
        Ok(Ok(v)) => Ok(v),
        Ok(Err(_)) => Err(format!("no answer within {} s", limit.as_secs())),
        Err(_) => Err("internal error (panic)".to_string()),
    }
}

/// The whole body of an FFI call that does not use `guarded`: a panic anywhere
/// in it (a poisoned lock, an unexpected value) becomes an error, not an abort.
pub(crate) fn ffi(f: impl FnOnce() -> *mut c_char) -> *mut c_char {
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(f)) {
        Ok(p) => p,
        Err(_) => out(err("internal error (panic)")),
    }
}

fn dir() -> Result<PathBuf, String> {
    DIR.lock().unwrap_or_else(|e| e.into_inner()).clone().ok_or_else(|| "mg_init was not called".to_string())
}

/// The one route: the loopback VPN (LocalDevVPN / Shadowrocket / Loon) points
/// 10.7.0.1 back at this phone's own developer services.
const LOOPBACK: std::net::Ipv4Addr = std::net::Ipv4Addr::new(10, 7, 0, 1);

/// Whether the open tunnel is up (for status: "route").
static TUNNEL_UP: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// A connection to the phone's own service on `port` over 10.7.0.1.
async fn tcp(port: u16) -> Result<tokio::net::TcpStream, String> {
    match tokio::time::timeout(CONNECT_TIMEOUT, tokio::net::TcpStream::connect((LOOPBACK, port))).await {
        Ok(Ok(s)) => Ok(s),
        Ok(Err(e)) => Err(format!(
            "cannot reach 10.7.0.1:{port} ({e}); is the loopback VPN (LocalDevVPN / Shadowrocket / Loon) on and the phone online?"
        )),
        Err(_) => Err(format!("10.7.0.1:{port} timed out; is the loopback VPN on and the phone online?")),
    }
}

#[no_mangle]
pub extern "C" fn mg_free(p: *mut c_char) {
    if !p.is_null() {
        unsafe { drop(CString::from_raw(p)) };
    }
}

/// Where the pairing file lives (the app's Application Support folder).
#[no_mangle]
pub extern "C" fn mg_init(directory: *const c_char) -> *mut c_char {
    let d = PathBuf::from(arg(directory));
    let _ = std::fs::create_dir_all(&d);
    let kind = lockpair::pairing_kind(&d);
    let udid = lockpair::saved_udid(&d);
    *DIR.lock().unwrap_or_else(|e| e.into_inner()) = Some(d);
    out(json!({"ok": true, "paired": kind.is_some(), "kind": kind, "device_udid": udid}))
}


/// This app's own host identity (UDID, serial, MAC), made once and kept, so the
/// phone never confuses it with another tool that pairs the same way.
const HOST_ID_FILE: &str = "host_identity.json";
fn host_identity(directory: &std::path::Path, info: &mut PairableHostInfo) {
    let path = directory.join(HOST_ID_FILE);
    let saved: Option<Value> = std::fs::read(&path).ok().and_then(|b| serde_json::from_slice(&b).ok());
    let v = match saved {
        Some(v) if v["udid"].is_string() && v["serial"].is_string() && v["mac"].is_string() => v,
        _ => {
            // 32 random bytes from two fresh host keys (the library's own RNG).
            let mut r = [0u8; 32];
            r[..16].copy_from_slice(&PairableHostInfo::generate("", "").alt_irk);
            r[16..].copy_from_slice(&PairableHostInfo::generate("", "").alt_irk);
            let hex = |b: &[u8]| b.iter().map(|x| format!("{x:02X}")).collect::<String>();
            let u = hex(&r[0..16]);
            let udid = format!("{}-{}-{}-{}-{}", &u[0..8], &u[8..12], &u[12..16], &u[16..20], &u[20..32]);
            let serial: String = r[16..22].iter().map(|x| b"ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"[(*x as usize) % 34] as char).collect::<String>() + "MG";
            let mut mac = [0u8; 6];
            mac.copy_from_slice(&r[16..22]);
            mac[0] = (mac[0] | 0x02) & 0xFE; // locally administered, unicast
            let v = json!({"udid": udid, "serial": serial, "mac": hex(&mac)});
            let _ = std::fs::write(&path, v.to_string());
            v
        }
    };
    info.udid = v["udid"].as_str().unwrap_or_default().to_string();
    info.serial = v["serial"].as_str().unwrap_or_default().to_string();
    let m = v["mac"].as_str().unwrap_or_default();
    for i in 0..6 {
        if let Some(h) = m.get(i * 2..i * 2 + 2) {
            info.mac[i] = u8::from_str_radix(h, 16).unwrap_or(0);
        }
    }
}

// ---- pairing ---------------------------------------------------------------

/// Set the state only while attempt `gen` is still the current one.
fn set_pair_state_for(gen: u64, v: Value) {
    let mut st = PAIR_STATE.lock().unwrap_or_else(|e| e.into_inner());
    if PAIR_GEN.load(std::sync::atomic::Ordering::SeqCst) == gen {
        *st = v;
    }
}

/// A new pairing attempt: stop the old one (its task and its PIN wait) and return its number.
/// The caller holds PAIR_TASK (`task`) from here until it stores the new task, so two
/// attempts at once never leave an older attempt's task stored over a newer one.
fn new_pair_attempt(task: &mut Option<tokio::task::JoinHandle<()>>) -> u64 {
    let gen = PAIR_GEN.fetch_add(1, std::sync::atomic::Ordering::SeqCst) + 1;
    if let Some(t) = task.take() {
        t.abort();
    }
    PIN_TX.lock().unwrap_or_else(|e| e.into_inner()).take();
    gen
}

/// Start pairing in the background; poll mg_pair_state. When it says
/// "need_pin", the phone shows a code (Settings > Privacy & Security >
/// Developer Mode): pass it to mg_pair_pin.
#[no_mangle]
pub extern "C" fn mg_pair_begin() -> *mut c_char {
    ffi(pair_begin)
}

fn pair_begin() -> *mut c_char {
    let directory = match dir() {
        Ok(d) => d,
        Err(e) => return out(err(e)),
    };
    let mut task_slot = PAIR_TASK.lock().unwrap_or_else(|e| e.into_inner());
    let gen = new_pair_attempt(&mut task_slot);
    set_pair_state_for(gen, json!({"state": "connecting"}));
    let task = RT.spawn(async move {
        let result = tokio::time::timeout(Duration::from_secs(600), async {
            let stream = tcp(rp_port()).await?;
            let mut rpc = RemotePairingClient::new(RpPairingSocket::new(stream), HOST_NAME);
            let mut file = RpPairingFile::generate(HOST_NAME);
            // Our own identity in M5 (the same key and MAC the advert uses), so
            // the phone lists this app as its own computer and recognises it
            // when it advertises.
            let mut info = PairableHostInfo::generate(HOST_NAME, HOST_MODEL);
            host_identity(&directory, &mut info);
            let irk_path = directory.join(HOST_IRK_FILE);
            match std::fs::read(&irk_path) {
                Ok(b) if b.len() == 16 => info.alt_irk.copy_from_slice(&b),
                _ => { let _ = std::fs::write(&irk_path, info.alt_irk); }
            }
            rpc.set_host_identity(idevice::remote_pairing::HostIdentity {
                alt_irk: info.alt_irk, mac: info.mac, serial: info.serial.clone(), model: HOST_MODEL.to_string(),
            });
            rpc.connect(&mut file, || async move {
                let (tx, rx) = oneshot::channel();
                {
                    let mut slot = PIN_TX.lock().unwrap_or_else(|e| e.into_inner());
                    if PAIR_GEN.load(std::sync::atomic::Ordering::SeqCst) == gen {
                        *slot = Some((gen, tx));
                    }
                }
                set_pair_state_for(gen, json!({"state": "need_pin"}));
                // No code within PIN_WAIT: an empty one, so the attempt fails instead of hanging.
                tokio::time::timeout(PIN_WAIT, rx).await.ok().and_then(|r| r.ok()).unwrap_or_default()
            })
            .await
            .map_err(|e| format!("pairing failed (port {}): {e:?}", rp_port()))?;
            file.write_to_file(directory.join(PAIRING_FILE))
                .await
                .map_err(|e| format!("cannot save the pairing: {e:?}"))?;
            Ok::<(), String>(())
        })
        .await
        .unwrap_or_else(|_| Err("pairing did not finish within 10 minutes".to_string()));
        set_pair_state_for(gen, match result {
            Ok(()) => json!({"state": "paired"}),
            Err(e) => json!({"state": "failed", "error": e}),
        });
    });
    *task_slot = Some(task);
    drop(task_slot);
    out(json!({"ok": true, "state": "connecting"}))
}

/// iOS 27+: on-device pairing. We play the computer: listen on a port and
/// return it with the Bonjour TXT records; the app advertises
/// `_remotepairing-pairable-host._tcp`, the user taps "Pair with Muse Gadget"
/// in Settings › Privacy & Security › Developer Mode, and types the code we
/// show (state `show_pin`). The phone connects to us and runs pair-setup.
#[no_mangle]
pub extern "C" fn mg_host_pair_begin(name: *const c_char) -> *mut c_char {
    let name = arg(name);
    ffi(move || host_pair_begin(name))
}

fn host_pair_begin(name: String) -> *mut c_char {
    let directory = match dir() {
        Ok(d) => d,
        Err(e) => return out(err(e)),
    };
    let name = if name.trim().is_empty() { HOST_NAME.to_string() } else { name };
    // Listen on IPv6 and IPv4 with the same port; the phone may use either.
    let v6 = block_bounded(Duration::from_secs(5), tokio::net::TcpListener::bind(SocketAddr::new(IpAddr::V6(std::net::Ipv6Addr::UNSPECIFIED), 0)))
        .ok()
        .and_then(|r| r.ok());
    let first_port = v6.as_ref().and_then(|l| l.local_addr().ok()).map(|a| a.port()).unwrap_or(0);
    let v4 = block_bounded(Duration::from_secs(5), tokio::net::TcpListener::bind(SocketAddr::new(IpAddr::V4(Ipv4Addr::UNSPECIFIED), first_port)))
        .ok()
        .and_then(|r| r.ok());
    let port = match (&v6, &v4) {
        (Some(l), _) | (None, Some(l)) => match l.local_addr() {
            Ok(a) => a.port(),
            Err(e) => return out(err(format!("cannot listen: {e}"))),
        },
        (None, None) => return out(err("cannot listen on a port")),
    };
    let file = RpPairingFile::generate(&name);
    let mut info = PairableHostInfo::generate(name.clone(), HOST_MODEL);
    host_identity(&directory, &mut info);
    info.identifier = file.identifier.clone();
    // Keep the same mDNS identity key across attempts (the phone matches it to the authTag).
    let irk_path = directory.join(HOST_IRK_FILE);
    match std::fs::read(&irk_path) {
        Ok(b) if b.len() == 16 => info.alt_irk.copy_from_slice(&b),
        _ => {
            let _ = std::fs::write(&irk_path, info.alt_irk);
        }
    }
    let identifier = file.identifier.clone();
    let txt: serde_json::Map<String, Value> = info
        .mdns_txt_records(&identifier)
        .into_iter()
        .map(|(k, v)| (k, Value::String(v)))
        .collect();
    let mut task_slot = PAIR_TASK.lock().unwrap_or_else(|e| e.into_inner());
    let gen = new_pair_attempt(&mut task_slot);
    STEPS.lock().unwrap_or_else(|e| e.into_inner()).clear();
    set_pair_state_for(gen, json!({"state": "waiting"}));
    let task = RT.spawn(async move {
        let result = async {
            async fn one(l: &Option<tokio::net::TcpListener>) -> std::io::Result<(tokio::net::TcpStream, SocketAddr)> {
                match l {
                    Some(l) => l.accept().await,
                    None => std::future::pending().await,
                }
            }
            let deadline = tokio::time::Instant::now() + Duration::from_secs(600);
            let mut last_error = String::from("nobody connected within 10 minutes");
            // The phone may connect more than once (a probe, a retry after a wrong code):
            // keep accepting until one connection pairs, or 10 minutes pass.
            loop {
                let accepted = match tokio::time::timeout_at(deadline, async {
                    tokio::select! {
                        r = one(&v6) => r,
                        r = one(&v4) => r,
                    }
                })
                .await
                {
                    Err(_) => return Err(last_error),
                    Ok(Err(e)) => {
                        step(format!("accept: {e}"));
                        tokio::time::sleep(Duration::from_millis(200)).await;
                        continue;
                    }
                    Ok(Ok(a)) => a,
                };
                step(format!("connection from {}", accepted.1));
                set_pair_state_for(gen, json!({"state": "connected"}));
                let mut file = file.clone();
                let mut stream = accepted.0;
                let mut host = PairableHost::new(LogSock(RpPairingSocket::new_device(&mut stream)), info.clone());
                // One connection may not hold the attempt past its deadline (a phone
                // that stops answering half way, or a code never typed).
                let paired = match tokio::time::timeout_at(
                    deadline.min(tokio::time::Instant::now() + PIN_WAIT),
                    host.accept(&mut file, |pin| async move {
                        step("code shown".to_string());
                        set_pair_state_for(gen, json!({"state": "show_pin", "pin": pin}));
                    }),
                )
                .await
                {
                    Ok(r) => r,
                    Err(_) => {
                        drop(host);
                        return Err("the code was not entered in time".to_string());
                    }
                };
                drop(host);
                match paired {
                    Ok(peer) => {
                        step(format!("paired with {} ({})", peer.name, peer.model));
                        file.write_to_file(directory.join(PAIRING_FILE))
                            .await
                            .map_err(|e| format!("cannot save the pairing: {e:?}"))?;
                        // Do not hang up right after M6: a close with unread data resets the
                        // connection and the phone may lose M6. Read until the phone closes.
                        let _ = tokio::time::timeout(Duration::from_secs(20), async {
                            use tokio::io::AsyncReadExt;
                            let mut buf = [0u8; 4096];
                            loop {
                                match stream.read(&mut buf).await {
                                    Ok(0) | Err(_) => break,
                                    Ok(n) => step(format!("← {n} more bytes after M6")),
                                }
                            }
                        })
                        .await;
                        step("connection closed".to_string());
                        return Ok::<(), String>(());
                    }
                    Err(e) => {
                        last_error = format!("pairing failed: {e:?}");
                        step(last_error.clone());
                        set_pair_state_for(gen, json!({"state": "waiting", "error": last_error}));
                    }
                }
            }
        }
        .await;
        set_pair_state_for(gen, match result {
            Ok(()) => json!({"state": "paired"}),
            Err(e) => json!({"state": "failed", "error": e}),
        });
    });
    *task_slot = Some(task);
    drop(task_slot);
    out(json!({"ok": true, "port": port, "service": identifier, "txt": txt}))
}

/// The system's major version (kern.osproductversion, "26.2" -> 26); 0 if unreadable.
pub(crate) fn os_major() -> u32 {
    let mut buf = [0u8; 32];
    let mut len: libc::size_t = buf.len();
    let name = b"kern.osproductversion\0";
    // SAFETY: a NUL-terminated name and a buffer of `len` bytes.
    let rc = unsafe {
        libc::sysctlbyname(name.as_ptr() as *const c_char, buf.as_mut_ptr() as *mut libc::c_void, &mut len, std::ptr::null_mut(), 0)
    };
    if rc != 0 {
        return 0;
    }
    let text = String::from_utf8_lossy(&buf[..len.min(buf.len())]);
    text.trim_end_matches('\0').split('.').next().and_then(|m| m.trim().parse().ok()).unwrap_or(0)
}

/// "iPad" on an iPad, "iPhone" on an iPhone (uname machine, e.g. "iPad13,4"):
/// the word user-facing texts use for this device.
pub(crate) fn device_word() -> &'static str {
    static WORD: Lazy<&'static str> = Lazy::new(|| {
        // SAFETY: uname fills a zeroed utsname; machine is NUL-terminated.
        let mut u: libc::utsname = unsafe { std::mem::zeroed() };
        if unsafe { libc::uname(&mut u) } != 0 {
            return "iPhone";
        }
        let machine = unsafe { CStr::from_ptr(u.machine.as_ptr()) }.to_string_lossy();
        if machine.starts_with("iPad") { "iPad" } else { "iPhone" }
    });
    *WORD
}

/// "Not paired yet", naming the exact place in the app for this system version:
/// iOS/iPadOS 27+ pair on the device (step 1 「本机配对」), 26 and older import a
/// pairing file a computer made (step 1 「导入配对文件」).
pub(crate) fn not_paired() -> String {
    not_paired_for(os_major())
}

pub(crate) fn not_paired_for(major: u32) -> String {
    if major >= 27 {
        "not paired yet: in the app, step 1 「本机配对」 › tap 「配对」, then pick Muse Gadget under Settings › Developer Mode".to_string()
    } else {
        "not paired yet (iOS/iPadOS 26 or older has no on-device pairing): in the app, step 1 「导入配对文件」 › tap 「导入」 › 「从剪贴板粘贴」 or 「选择文件」 (a pairing file made for this device on a computer: idevice_pair's 「Remote pairing」 file is recommended; a lockdown file from iloader or jitterbugpair is the fallback)".to_string()
    }
}

/// Listener behind the post-pairing advert (kept for the life of the app).
/// Held while checking and binding, so two calls at once never start two listeners.
static ADVERT_PORT: StdMutex<u16> = StdMutex::new(0);

/// After pairing: what the app needs to keep advertising itself as the paired
/// host, so it stays listed under Settings › Developer Mode › 配对设备 (the phone
/// lists advertising hosts and matches their authTag to the saved pairing).
/// Same service name (the pairing identifier) and IRK as at pairing time; a
/// listener on the port closes any connection at once.
#[no_mangle]
pub extern "C" fn mg_host_advert(name: *const c_char) -> *mut c_char {
    let name = arg(name);
    ffi(move || host_advert(name))
}

fn host_advert(name: String) -> *mut c_char {
    let directory = match dir() {
        Ok(d) => d,
        Err(e) => return out(err(e)),
    };
    let name = if name.trim().is_empty() { HOST_NAME.to_string() } else { name };
    let file = match block_bounded(Duration::from_secs(5), RpPairingFile::read_from_file(directory.join(PAIRING_FILE))) {
        Ok(Ok(f)) => f,
        Ok(Err(_)) => return out(err(not_paired())),
        Err(e) => return out(err(format!("pairing file: {e}"))),
    };
    let irk = match std::fs::read(directory.join(HOST_IRK_FILE)) {
        Ok(b) if b.len() == 16 => b,
        _ => return out(err("no host identity key (paired the old way?): pair again: step 1 「本机配对」 › 「配对」")),
    };
    let mut info = PairableHostInfo::generate(name, HOST_MODEL);
    host_identity(&directory, &mut info);
    info.identifier = file.identifier.clone();
    info.alt_irk.copy_from_slice(&irk);
    let identifier = file.identifier.clone();
    let txt: serde_json::Map<String, Value> = info
        .mdns_txt_records(&identifier)
        .into_iter()
        .map(|(k, v)| (k, Value::String(v)))
        .collect();
    let mut advert = ADVERT_PORT.lock().unwrap_or_else(|e| e.into_inner());
    let mut port = *advert;
    if port == 0 {
        let bind = |ip: IpAddr| block_bounded(Duration::from_secs(5), tokio::net::TcpListener::bind(SocketAddr::new(ip, 0)));
        let l = match bind(IpAddr::V6(std::net::Ipv6Addr::UNSPECIFIED)) {
            Ok(Ok(l)) => l,
            _ => match bind(IpAddr::V4(Ipv4Addr::UNSPECIFIED)) {
                Ok(Ok(l)) => l,
                Ok(Err(e)) => return out(err(format!("cannot listen: {e}"))),
                Err(e) => return out(err(format!("cannot listen: {e}"))),
            },
        };
        port = l.local_addr().map(|a| a.port()).unwrap_or(0);
        if port == 0 {
            return out(err("cannot listen: no port"));
        }
        *advert = port;
        RT.spawn(async move {
            loop {
                // The phone may try pair-verify here; we only list ourselves, so
                // close at once (as an offline Mac would) instead of leaving it waiting.
                match l.accept().await {
                    Ok((s, _)) => drop(s),
                    // Out of file descriptors and the like: do not spin on the error.
                    Err(_) => tokio::time::sleep(Duration::from_millis(200)).await,
                }
            }
        });
    }
    drop(advert);
    out(json!({"ok": true, "port": port, "service": identifier, "txt": txt}))
}

#[no_mangle]
pub extern "C" fn mg_pair_pin(pin: *const c_char) -> *mut c_char {
    let pin = arg(pin).trim().to_string();
    let waiting = PIN_TX.lock().unwrap_or_else(|e| e.into_inner()).take();
    match waiting {
        Some((gen, tx)) => {
            // Before the send (the task may answer at once), and only while this attempt
            // is current and still waiting for the code: never over failed/paired.
            {
                let mut st = PAIR_STATE.lock().unwrap_or_else(|e| e.into_inner());
                if PAIR_GEN.load(std::sync::atomic::Ordering::SeqCst) == gen
                    && st.get("state").and_then(|v| v.as_str()) == Some("need_pin")
                {
                    *st = json!({"state": "verifying"});
                }
            }
            if tx.send(pin).is_err() {
                return out(err("that pairing attempt is no longer waiting for a code"));
            }
            out(json!({"ok": true}))
        }
        None => out(err("no pairing is waiting for a code")),
    }
}

#[no_mangle]
pub extern "C" fn mg_pair_state() -> *mut c_char {
    let mut v = PAIR_STATE.lock().unwrap_or_else(|e| e.into_inner()).clone();
    if v.is_null() {
        v = json!({"state": "idle"});
    }
    v["steps"] = json!(*STEPS.lock().unwrap_or_else(|e| e.into_inner()));
    v["ok"] = Value::Bool(true);
    out(v)
}

// ---- tunnel ----------------------------------------------------------------

/// Longest a tunnel open (pair-verify, TLS-PSK, RSD handshake) may take: a phone that
/// stops answering half way would otherwise hold the CONN lock, and every call, forever.
const TUNNEL_OPEN_TIMEOUT: Duration = Duration::from_secs(20);

async fn open_tunnel() -> Result<Conn, String> {
    match tokio::time::timeout(TUNNEL_OPEN_TIMEOUT, open_tunnel_inner()).await {
        Ok(r) => r,
        Err(_) => Err(format!("tunnel: no answer within {} s (is the loopback VPN on and the phone awake?)", TUNNEL_OPEN_TIMEOUT.as_secs())),
    }
}

async fn open_tunnel_inner() -> Result<Conn, String> {
    let directory = dir()?;
    let path = directory.join(PAIRING_FILE);
    if RpPairingFile::read_from_file(&path).await.is_err() {
        // iOS 17–26: the pairing file a computer made (imported), through lockdown.
        if lockpair::has_lockdown_file(&directory) {
            let c = lockpair::open(&directory).await?;
            TUNNEL_UP.store(true, std::sync::atomic::Ordering::Relaxed);
            return Ok(c);
        }
        return Err(not_paired());
    }
    let stream = tcp(rp_port()).await?;
    let c = tunnel_on(&path, stream).await.map_err(|e| {
        if e.contains("pair-verify") { format!("pair-verify failed (pair again?): {e}") } else { e }
    })?;
    TUNNEL_UP.store(true, std::sync::atomic::Ordering::Relaxed);
    Ok(c)
}

async fn tunnel_on(path: &std::path::Path, stream: tokio::net::TcpStream) -> Result<Conn, String> {
    let mut file = RpPairingFile::read_from_file(path)
        .await
        .map_err(|_| not_paired())?;
    let mut rpc = RemotePairingClient::new(RpPairingSocket::new(stream), HOST_NAME);
    rpc.connect(&mut file, || async { String::new() })
        .await
        .map_err(|e| format!("pair-verify: {e:?}"))?;
    let port = rpc
        .create_tcp_listener()
        .await
        .map_err(|e| format!("tunnel listener: {e:?}"))?;
    let raw = tcp(port).await?;
    let tunnel = connect_tls_psk_tunnel_native(raw, rpc.encryption_key())
        .await
        .map_err(|e| format!("TLS-PSK tunnel: {e:?}"))?;
    let client_ip: IpAddr = tunnel.info.client_address.parse().map_err(|e| format!("client ip: {e}"))?;
    let server_ip: IpAddr = tunnel.info.server_address.parse().map_err(|e| format!("server ip: {e}"))?;
    let rsd_port = tunnel.info.server_rsd_port;
    let adapter = idevice::tcp::adapter::Adapter::new(Box::new(tunnel.into_inner()), client_ip, server_ip);
    let mut adapter = adapter.to_async_handle();
    let rsd = adapter.connect(rsd_port).await.map_err(|e| format!("RSD connect: {e:?}"))?;
    let handshake = RsdHandshake::new(rsd).await.map_err(|e| format!("RSD handshake: {e:?}"))?;
    Ok(Conn { adapter, handshake })
}

/// The open tunnel, opening it when there is none.
async fn conn() -> Result<tokio::sync::MutexGuard<'static, Option<Conn>>, String> {
    let mut guard = CONN.lock().await;
    if guard.is_none() {
        *guard = Some(open_tunnel().await?);
        TUNNEL_EPOCH.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    }
    Ok(guard)
}

async fn drop_conn() {
    TUNNEL_UP.store(false, std::sync::atomic::Ordering::Relaxed);
    // A kept HID stream belongs to the tunnel that is going away: keeping it
    // would make the next gesture skip the auth gate and be dropped silently.
    // Same lock order as the gestures (CONN, then KEPT).
    let mut conn = CONN.lock().await;
    KEPT.lock().await.take();
    *conn = None;
}

/// Open (or reopen) the tunnel; the developer services the phone offers now.
/// Without the Developer Disk Image there is no DVT, displayservice or HID.
fn service_summary(c: &Conn) -> Value {
    let mut names: Vec<String> = c.handshake.services.keys().cloned().collect();
    names.sort();
    let has = |part: &str| names.iter().any(|n| n.contains(part));
    let missing: Vec<&str> = [
        ("instruments", "com.apple.instruments.dtservicehub"),
        ("appservice", "com.apple.coredevice.appservice"),
        ("hid", "com.apple.coredevice.hid.universalhidservice"),
    ]
    .iter()
    .filter(|(part, _)| !has(part))
    .map(|(_, full)| *full)
    .collect();
    json!({
        "services": names.len(),
        "screenshot": has("instruments"),
        "display": has("displayservice"),
        "hid": has("hid"),
        // Mounted only counts when the services commands use are really offered.
        "ddi_mounted": (has("instruments") || has("dtuhid")) && missing.is_empty(),
        "missing": missing,
        "names": names,
        "route": if TUNNEL_UP.load(std::sync::atomic::Ordering::Relaxed) { json!("vpn") } else { Value::Null },
    })
}

/// Open (or reopen) the tunnel; the developer services the phone offers now.
/// Without the Developer Disk Image there is no DVT, displayservice or HID.
#[no_mangle]
pub extern "C" fn mg_connect() -> *mut c_char {
    guarded(async {
        drop_conn().await;
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let udid = remember_udid(c).await;
        let mut v = service_summary(c);
        if let Some(u) = udid {
            v["device_udid"] = json!(u);
        }
        Ok(v)
    })
}

/// Read this device's UDID over the tunnel's lockdown and keep it, so an import
/// can refuse a lockdown file made for another device. Best effort, 3 s at most.
async fn remember_udid(c: &mut Conn) -> Option<String> {
    let directory = dir().ok()?;
    let udid = tokio::time::timeout(Duration::from_secs(3), async {
        let mut l = LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake).await.ok()?;
        l.get_value(Some("UniqueDeviceID"), None).await.ok()?.as_string().map(str::to_string)
    })
    .await
    .ok()
    .flatten()?;
    if udid.is_empty() {
        return None;
    }
    lockpair::save_udid(&directory, &udid);
    Some(udid)
}

fn none_missing(v: &Value) -> bool {
    v["missing"].as_array().map(|m| m.is_empty()).unwrap_or(false)
}

/// After a mount the disk image's CoreDevice services (appservice, HID) can
/// register a few seconds after DVT (instruments) does, and RSD lists only what
/// is registered when the tunnel opens: reopen the tunnel after each wait until
/// none is missing. The summary of the last tunnel, with how long it took.
async fn settle_services(waits_ms: &[u64]) -> Value {
    let started = std::time::Instant::now();
    let mut last = json!({});
    let mut tries = 0;
    for w in waits_ms {
        tokio::time::sleep(Duration::from_millis(*w)).await;
        tries += 1;
        drop_conn().await;
        match conn().await {
            Ok(guard) => {
                last = service_summary(guard.as_ref().unwrap());
                if none_missing(&last) {
                    break;
                }
            }
            Err(e) => last = json!({"settle_error": e}),
        }
    }
    // mg_status need not reopen again at once for the same missing services.
    *LAST_MISSING_REOPEN.lock().unwrap_or_else(|e| e.into_inner()) = Some(std::time::Instant::now());
    last["settle_tries"] = json!(tries);
    last["settle_ms"] = json!(started.elapsed().as_millis() as u64);
    last
}

/// Last time mg_status reopened a working tunnel only because services were missing.
static LAST_MISSING_REOPEN: StdMutex<Option<std::time::Instant>> = StdMutex::new(None);
const MISSING_REOPEN_EVERY: Duration = Duration::from_secs(30);

/// Status without disturbing a working tunnel: probe it with a lockdown
/// connection; only when that fails (VPN switched, phone slept) reopen it.
#[no_mangle]
pub extern "C" fn mg_status() -> *mut c_char {
    guarded(async {
        {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            let probe = tokio::time::timeout(
                Duration::from_secs(5),
                LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake),
            )
            .await;
            // The tunnel answers: keep it when no developer service is missing.
            // When some are missing (right after mg_mount_ddi the new tunnel's service
            // list can still lack HID/appservice), reopening is what brings them in
            // (device-proven), but each reopen bumps the epoch and drops the XCTest
            // sessions and the kept HID stream: reopen for that at most once per
            // MISSING_REOPEN_EVERY, and otherwise report the tunnel as it is.
            // 2027-01-02: reopening the tunnel ends testmanagerd's sessions for this app
            // (automation mode and its banner go; UI actions answer XCTDaemonErrorDomain 41
            // until XCTest is authorized again). While they are held, a probe that only
            // timed out (a busy phone) or services still missing do not reopen it.
            let held = more::xct_held();
            if held && probe.is_err() {
                let mut v = service_summary(c);
                v["reopened"] = Value::Bool(false);
                v["probe"] = json!("lockdown probe timed out; tunnel kept (XCTest sessions held on it)");
                v["hid_stream"] = Value::Bool(KEPT.lock().await.is_some() && stream_alive());
                return Ok(v);
            }
            if let Ok(Ok(mut lockdown)) = probe {
                let complete = service_summary(c)["missing"].as_array().map(|m| m.is_empty()).unwrap_or(true);
                let reopen_now = !complete && !held && {
                    let mut last = LAST_MISSING_REOPEN.lock().unwrap_or_else(|e| e.into_inner());
                    let due = last.map(|t| t.elapsed() >= MISSING_REOPEN_EVERY).unwrap_or(true);
                    if due {
                        *last = Some(std::time::Instant::now());
                    }
                    due
                };
                if !reopen_now {
                    let mut v = service_summary(c);
                    v["reopened"] = Value::Bool(false);
                    v["locked"] = locked(&mut lockdown).await;
                    v["hid_stream"] = Value::Bool(KEPT.lock().await.is_some() && stream_alive());
                    return Ok(v);
                }
            }
        }
        drop_conn().await;
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut v = service_summary(c);
        v["reopened"] = Value::Bool(true);
        if let Ok(Ok(mut lockdown)) =
            tokio::time::timeout(Duration::from_secs(5), LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake)).await
        {
            v["locked"] = locked(&mut lockdown).await;
        }
        v["hid_stream"] = Value::Bool(false);
        Ok(v)
    })
}

/// Whether the phone needs its passcode now (lockdown's PasswordProtected, as
/// devicectl's passcodeRequired; iOS 27's disk image has no getlockstate). A
/// phone with no passcode always reads false. Null when it cannot be read.
async fn locked(l: &mut LockdownClient) -> Value {
    match tokio::time::timeout(Duration::from_secs(3), l.get_value(Some("PasswordProtected"), None)).await {
        Ok(Ok(v)) => v.as_boolean().map(Value::Bool).unwrap_or(Value::Null),
        _ => Value::Null,
    }
}

#[no_mangle]
pub extern "C" fn mg_disconnect() -> *mut c_char {
    guarded(async {
        drop_conn().await;
        Ok(json!({}))
    })
}

// ---- Developer Disk Image --------------------------------------------------

/// Mount the personalized Developer Disk Image (Image.dmg, its trust cache and
/// BuildManifest.plist from Xcode's iOS DDI). Needs internet for Apple's TSS.
#[no_mangle]
pub extern "C" fn mg_mount_ddi(image: *const c_char, trust_cache: *const c_char, manifest: *const c_char) -> *mut c_char {
    let (image, trust_cache, manifest) = (arg(image), arg(trust_cache), arg(manifest));
    guarded(async move {
        let image = tokio::fs::read(&image).await.map_err(|e| format!("Image.dmg: {e}"))?;
        let trust_cache = tokio::fs::read(&trust_cache).await.map_err(|e| format!("trust cache: {e}"))?;
        let manifest = tokio::fs::read(&manifest).await.map_err(|e| format!("BuildManifest: {e}"))?;
        let mut remounted = false;
        for attempt in 0..2 {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            let mut lockdown = LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                .await
                .map_err(|e| format!("lockdown: {e:?}"))?;
            let chip = lockdown
                .get_value(Some("UniqueChipID"), None)
                .await
                .map_err(|e| format!("UniqueChipID: {e:?}"))?
                .as_unsigned_integer()
                .ok_or("UniqueChipID is not a number")?;
            let mut mounter = ImageMounter::connect_rsd(&mut c.adapter, &mut c.handshake)
                .await
                .map_err(|e| format!("image mounter: {e:?}"))?;
            let missing = !none_missing(&service_summary(c));
            if let Ok(sig) = mounter.lookup_image("Personalized").await {
                if !sig.is_empty() {
                    if !missing {
                        return Ok(json!({"already": true}));
                    }
                    if attempt == 0 {
                        // Mounted, services missing: they may only be late (a mount a
                        // moment ago). Reopen over a few seconds before touching the image.
                        drop(mounter);
                        drop(guard);
                        let mut v = settle_services(&[1000, 2500, 3500]).await;
                        if none_missing(&v) {
                            v["already"] = json!(true);
                            v["settled"] = json!(true);
                            return Ok(v);
                        }
                        continue;
                    }
                    // Still none of the image's CoreDevice services (HID, appservice):
                    // unmount and mount again, which makes the phone start them.
                    mounter
                        .unmount_image("/System/Developer")
                        .await
                        .map_err(|e| format!("unmount (to mount again): {e:?}"))?;
                    remounted = true;
                }
            }
            let (adapter, handshake) = (&mut c.adapter, &mut c.handshake);
            mounter
                .mount_personalized_rsd(adapter, handshake, image, trust_cache, &manifest, None, chip)
                .await
                .map_err(|e| format!("mount failed: {e:?}"))?;
            // The service list is read when the tunnel opens: open fresh ones
            // until the image's services are all listed (~10 s at most).
            drop(guard);
            let mut v = settle_services(&[1500, 2000, 2500, 3000]).await;
            v["mounted"] = json!(true);
            v["remounted"] = json!(remounted);
            return Ok(v);
        }
        Err("mount: no attempt left".to_string())
    })
}

/// iOS/iPadOS 26.4+: install the Developer Disk Image as a cryptex through
/// cryptexd (the way Xcode does there; the image mounter's Personalized mount
/// "succeeds" but the phone starts none of its CoreDevice services). `restore_dir`
/// holds BuildManifest.plist, Image.dmg, Image.dmg.trustcache,
/// Image.dmg.cryptex_info and Image.dmg.root_hash (doronz88 Xcode_iOS_DDI_Cryptex).
/// Needs internet for Apple's TSS (the Cryptex1 ticket).
#[no_mangle]
pub extern "C" fn mg_install_ddi_cryptex(restore_dir: *const c_char) -> *mut c_char {
    let restore_dir = arg(restore_dir);
    guarded(async move {
        let mut reinstalled = false;
        let mut unmounted_personalized = false;
        for attempt in 0..2 {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            let installed = tokio::time::timeout(
                Duration::from_secs(10),
                cryptexd::installed_ddi(&mut c.adapter, &mut c.handshake),
            )
            .await
            .map_err(|_| "cryptexd 没有应答（10 秒）".to_string())?
            .map_err(|e| cryptex_error("读取已装的 cryptex", e))?;
            let missing = !none_missing(&service_summary(c));
            if let Some(ref cx) = installed {
                if !missing {
                    return Ok(json!({"already": true, "method": "cryptex", "cryptex_version": cx.version}));
                }
                if attempt == 0 {
                    // Installed, services missing: they may only be late. Reopen
                    // over a few seconds before touching the cryptex.
                    drop(guard);
                    let mut v = settle_services(&[1000, 2500, 3500]).await;
                    if none_missing(&v) {
                        v["already"] = json!(true);
                        v["settled"] = json!(true);
                        v["method"] = json!("cryptex");
                        return Ok(v);
                    }
                    continue;
                }
                // Still missing: uninstall and install again, which makes the phone
                // start the image's services.
                tokio::time::timeout(Duration::from_secs(20), async {
                    CryptexdClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                        .await?
                        .uninstall(&cx.identifier, Some(&cx.version))
                        .await
                })
                .await
                .map_err(|_| "卸载旧的 DDI cryptex 超时（20 秒）".to_string())?
                .map_err(|e| cryptex_error("卸载旧的 DDI cryptex（为了重装）", e))?;
                reinstalled = true;
            }
            // A Personalized image mounted at /System/Developer by the image mounter
            // can block the cryptex, which mounts at the same path: unmount it first.
            if let Ok(Ok(mut mounter)) = tokio::time::timeout(
                Duration::from_secs(5),
                ImageMounter::connect_rsd(&mut c.adapter, &mut c.handshake),
            )
            .await
            {
                if let Ok(sig) = mounter.lookup_image("Personalized").await {
                    if !sig.is_empty() {
                        mounter
                            .unmount_image("/System/Developer")
                            .await
                            .map_err(|e| format!("先卸载 Personalized 镜像失败（它会挡住 cryptex）：{e:?}"))?;
                        unmounted_personalized = true;
                    }
                }
            }
            let assets = Cryptex1Assets::load(&restore_dir)
                .await
                .map_err(|e| format!("DDI cryptex 文件不完整（删掉 App 里的 DDI 文件夹后重新挂载会重新下载）：{e}"))?;
            install_cryptex(&mut c.adapter, &mut c.handshake, &assets).await?;
            // The service list is read when the tunnel opens: open fresh ones
            // until the image's services are all listed (~12 s at most).
            drop(guard);
            let mut v = settle_services(&[1500, 2000, 2500, 3000, 3000]).await;
            v["installed"] = json!(true);
            v["method"] = json!("cryptex");
            v["reinstalled"] = json!(reinstalled);
            v["unmounted_personalized"] = json!(unmounted_personalized);
            return Ok(v);
        }
        Err("DDI cryptex：重试次数用完".to_string())
    })
}

/// cryptexd's install, step by step so a failure says which step (and whether
/// it is the network): identifiers, nonce, Apple's TSS ticket, install.
async fn install_cryptex(
    adapter: &mut AdapterHandle,
    handshake: &mut RsdHandshake,
    assets: &Cryptex1Assets,
) -> Result<(), String> {
    const STEP: Duration = Duration::from_secs(20);
    let chip = tokio::time::timeout(STEP, async {
        CryptexdClient::connect_rsd(adapter, handshake).await?.read_personalization_identifiers().await
    })
    .await
    .map_err(|_| "cryptexd 读取设备标识超时".to_string())?
    .map_err(|e| cryptex_error("读取设备标识", e))?;
    let domain = assets.nonce_domain().map_err(|e| format!("DDI cryptex 清单有误：{e}"))?;
    let nonce = tokio::time::timeout(STEP, async {
        CryptexdClient::connect_rsd(adapter, handshake).await?.cryptex_nonce(domain).await
    })
    .await
    .map_err(|_| "cryptexd 读取 nonce 超时".to_string())?
    .map_err(|e| cryptex_error("读取 nonce", e))?;
    let mut request = idevice::tss::TSSRequest::new();
    request
        .add_cryptex1_tags(&assets.build_identity, &chip, &nonce)
        .map_err(|e| format!("DDI cryptex 签名请求组不起来：{e}"))?;
    let response = tokio::time::timeout(Duration::from_secs(45), request.send())
        .await
        .map_err(|_| "Apple 签名服务器（TSS）45 秒没应答：要联网（Wi-Fi / 蜂窝数据能上网）后再挂载".to_string())?
        .map_err(|e| match e {
            idevice::IdeviceError::UnexpectedResponse(m) => format!("Apple 签名服务器（TSS）拒绝了：{m}"),
            e => format!("连不上 Apple 签名服务器（TSS），要联网后再挂载：{e}"),
        })?;
    let im4m = response
        .as_dictionary()
        .and_then(|d| d.get("Cryptex1,Ticket").or_else(|| d.get("ApImg4Ticket")))
        .and_then(|v| v.as_data())
        .ok_or("Apple 签名服务器（TSS）的回复里没有 Cryptex1 票据")?
        .to_vec();
    let properties = assets.cryptex1_properties().map_err(|e| format!("DDI cryptex 清单有误：{e}"))?;
    tokio::time::timeout(Duration::from_secs(120), async {
        CryptexdClient::connect_rsd(adapter, handshake)
            .await?
            .install(CryptexInstallRequest::new(
                assets.image.clone(),
                assets.trustcache.clone(),
                im4m,
                assets.info.clone(),
                assets.volumehash.clone(),
                properties,
            ))
            .await
    })
    .await
    .map_err(|_| "cryptexd 安装 DDI 超时（120 秒）".to_string())?
    .map_err(|e| cryptex_error("安装 DDI", e))
}

/// A cryptexd failure in words: which step, and the daemon's own reason.
fn cryptex_error(step: &str, e: idevice::IdeviceError) -> String {
    match e {
        idevice::IdeviceError::ServiceNotFound => {
            format!("{step}：这台 {} 的开发者服务里没有 cryptexd（iOS/iPadOS 26.4 以下用 Personalized 挂载）", device_word())
        }
        idevice::IdeviceError::Cryptexd(e) => format!("cryptexd 拒绝了（{step}）：{e}"),
        e => format!("cryptexd {step} 失败：{e} ({e:?})"),
    }
}

/// Unmount the Developer Disk Image (screenshots and input stop until 挂载):
/// the DDI cryptex (26.4+) through cryptexd, and a Personalized image through
/// the image mounter, whichever is there.
#[no_mangle]
pub extern "C" fn mg_unmount_ddi() -> *mut c_char {
    guarded(async {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut done: Vec<&str> = Vec::new();
        // No cryptexd (below 26.4) or no DDI cryptex: nothing to uninstall there.
        let installed = tokio::time::timeout(
            Duration::from_secs(10),
            cryptexd::installed_ddi(&mut c.adapter, &mut c.handshake),
        )
        .await
        .ok()
        .and_then(|r| r.ok())
        .flatten();
        if let Some(cx) = installed {
            tokio::time::timeout(Duration::from_secs(20), async {
                CryptexdClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                    .await?
                    .uninstall(&cx.identifier, Some(&cx.version))
                    .await
            })
            .await
            .map_err(|_| "卸载 DDI cryptex 超时（20 秒）".to_string())?
            .map_err(|e| cryptex_error("卸载 DDI cryptex", e))?;
            done.push("cryptex");
        }
        let mut mounter = ImageMounter::connect_rsd(&mut c.adapter, &mut c.handshake)
            .await
            .map_err(|e| format!("image mounter: {e:?}"));
        let personalized = match mounter.as_mut() {
            Ok(m) => m.lookup_image("Personalized").await.map(|s| !s.is_empty()).unwrap_or(true),
            Err(_) => false,
        };
        if personalized || done.is_empty() {
            let mut m = mounter?;
            let r = m.unmount_image("/System/Developer").await;
            match r {
                Ok(()) => done.push("personalized"),
                Err(e) if done.is_empty() => return Err(format!("unmount: {e:?}")),
                Err(_) => {}
            }
        }
        drop(guard);
        drop_conn().await;
        Ok(json!({"unmounted": true, "method": done.join("+")}))
    })
}

/// What is mounted at /System/Developer now, as seen on the phone (not what the
/// app planned): "cryptex" (cryptexd lists the DeveloperDiskImage cryptex),
/// "personalized" (the image mounter has a Personalized signature), "none", or
/// "unknown" when neither could be asked. device.health ddi_mounted_method.
#[no_mangle]
pub extern "C" fn mg_ddi_mounted() -> *mut c_char {
    guarded(async {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut v = json!({});
        // Below 26.4 there is no cryptexd: that is "no cryptex", not an error.
        let cx = tokio::time::timeout(Duration::from_secs(4), cryptexd::installed_ddi(&mut c.adapter, &mut c.handshake)).await;
        let cryptex = match cx {
            Ok(Ok(Some(cx))) => {
                v["cryptex_version"] = json!(cx.version);
                Some(true)
            }
            Ok(Ok(None)) | Ok(Err(idevice::IdeviceError::ServiceNotFound)) => Some(false),
            Ok(Err(e)) => {
                v["cryptex_error"] = json!(format!("{e:?}"));
                None
            }
            Err(_) => {
                v["cryptex_error"] = json!("cryptexd: no answer within 4 s");
                None
            }
        };
        let personalized = match tokio::time::timeout(Duration::from_secs(3), async {
            let mut m = ImageMounter::connect_rsd(&mut c.adapter, &mut c.handshake).await?;
            m.lookup_image("Personalized").await
        })
        .await
        {
            Ok(Ok(sig)) => Some(!sig.is_empty()),
            // The image mounter answers "not mounted" as an error on some versions.
            Ok(Err(idevice::IdeviceError::ImageNotMounted)) | Ok(Err(idevice::IdeviceError::NotFound)) => Some(false),
            Ok(Err(e)) => {
                v["personalized_error"] = json!(format!("{e:?}"));
                None
            }
            Err(_) => {
                v["personalized_error"] = json!("image mounter: no answer within 3 s");
                None
            }
        };
        let method = match (cryptex, personalized) {
            (Some(true), _) => "cryptex",
            (_, Some(true)) => "personalized",
            (Some(false), Some(false)) => "none",
            _ => "unknown",
        };
        v["method"] = json!(method);
        Ok(v)
    })
}

/// iOS/iPadOS 27 and later go back to the Personalized image (device-tested on
/// iOS 27, 2026-12-25): a DDI cryptex an earlier build installed is uninstalled
/// first, since it sits at the same /System/Developer. The tunnel is reopened
/// afterwards (its service list changed). Nothing installed: uninstalled false.
#[no_mangle]
pub extern "C" fn mg_uninstall_ddi_cryptex() -> *mut c_char {
    guarded(async {
        let version = {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            let installed = tokio::time::timeout(
                Duration::from_secs(10),
                cryptexd::installed_ddi(&mut c.adapter, &mut c.handshake),
            )
            .await
            .map_err(|_| "cryptexd 没有应答（10 秒）".to_string())?;
            let installed = match installed {
                Ok(x) => x,
                Err(idevice::IdeviceError::ServiceNotFound) => None,
                Err(e) => return Err(cryptex_error("读取已装的 cryptex", e)),
            };
            let Some(cx) = installed else {
                return Ok(json!({"uninstalled": false}));
            };
            tokio::time::timeout(Duration::from_secs(20), async {
                CryptexdClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                    .await?
                    .uninstall(&cx.identifier, Some(&cx.version))
                    .await
            })
            .await
            .map_err(|_| "卸载 DDI cryptex 超时（20 秒）".to_string())?
            .map_err(|e| cryptex_error("卸载 DDI cryptex（改回 Personalized）", e))?;
            cx.version
        };
        drop_conn().await;
        Ok(json!({"uninstalled": true, "cryptex_version": version}))
    })
}

// ---- screenshot -------------------------------------------------------------

/// A PNG of the screen, written to `path`; its size in bytes.
#[no_mangle]
pub extern "C" fn mg_screenshot(path: *const c_char) -> *mut c_char {
    let path = arg(path);
    guarded(async move {
        let (png, reused, tries) = {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            let epoch = TUNNEL_EPOCH.load(std::sync::atomic::Ordering::SeqCst);
            // Same lock order as everywhere: CONN, then SHOT.
            let mut cached = SHOT.lock().await;
            if cached.as_ref().map(|(e, _)| *e != epoch).unwrap_or(false) { *cached = None; }
            let mut reused = cached.is_some();
            let mut tries = 0;
            loop {
                tries += 1;
                if cached.is_none() {
                    reused = false;
                    let mut server = tokio::time::timeout(
                        SHOT_STEP_TIMEOUT,
                        idevice::dvt::remote_server::RemoteServerClient::connect_rsd(&mut c.adapter, &mut c.handshake),
                    )
                    .await
                    .map_err(|_| "DVT: connect timed out".to_string())?
                    .map_err(|e| format!("DVT (is the Developer Disk Image mounted?): {e:?}"))?;
                    tokio::time::timeout(SHOT_STEP_TIMEOUT, server.read_message(0))
                        .await
                        .map_err(|_| "DVT: no first message (timed out)".to_string())?
                        .map_err(|e| format!("DVT: {e:?}"))?;
                    *cached = Some((epoch, server));
                }
                let server = &mut cached.as_mut().unwrap().1;
                // A kept connection may have gone stale without the tunnel changing (a
                // service restarted): its first try waits 3 s, then a fresh connection.
                // (6cb3dec cut a reused connection's first try at 3 s; an iPhone's full-size
                // PNG can take longer, and a cut shot dropped the connection mid-message: back
                // to one limit for every try, as before.)
                let limit = SHOT_STEP_TIMEOUT;
                let shot: Result<Vec<u8>, String> = match tokio::time::timeout(limit, async {
                    let mut shot = idevice::dvt::screenshot::ScreenshotClient::new(server)
                        .await
                        .map_err(|e| format!("screenshot channel: {e:?}"))?;
                    shot.take_screenshot().await.map_err(|e| format!("screenshot: {e:?}"))
                })
                .await
                {
                    Ok(r) => r,
                    Err(_) => Err("screenshot: timed out".to_string()),
                };
                match shot {
                    Ok(png) => break (png, reused, tries),
                    // A kept DVT connection that went stale: one fresh try.
                    Err(e) => {
                        *cached = None;
                        if tries >= 2 { return Err(e); }
                    }
                }
            }
        };
        use std::hash::{Hash, Hasher};
        let mut hasher = std::collections::hash_map::DefaultHasher::new();
        png.hash(&mut hasher);
        let digest = hasher.finish();
        let same = {
            let mut last = LAST_SHOT.lock().unwrap_or_else(|e| e.into_inner());
            let same = *last == Some(digest);
            *last = Some(digest);
            same
        };
        tokio::fs::write(&path, &png).await.map_err(|e| format!("write: {e}"))?;
        // digest: callers that need "unchanged since *my* last look" (screen.capture
        // skip_same) keep their own, since any screenshot moves LAST_SHOT.
        Ok(json!({"bytes": png.len(), "same_as_last": same, "digest": format!("{digest:016x}"), "reused_connection": reused, "tries": tries}))
    })
}

/// The DVT connection screenshots go through, kept between shots (a new one
/// costs a connect and a handshake each time), with the tunnel it was made on.
static SHOT: Lazy<Mutex<Option<(u64, idevice::dvt::remote_server::RemoteServerClient<Box<dyn ReadWrite>>)>>> =
    Lazy::new(|| Mutex::new(None));
/// Longest one DVT step of a screenshot (connect, first message, the shot) may take.
const SHOT_STEP_TIMEOUT: Duration = Duration::from_secs(15);
/// Hash of the last screenshot, to tell an unchanged screen.
static LAST_SHOT: StdMutex<Option<u64>> = StdMutex::new(None);

// ---- touch and keys ---------------------------------------------------------

/// Tunables for the HID auth gate (input.hid_config), so a new iOS can be probed
/// without a rebuild.
static HID_CFG: Lazy<StdMutex<Value>> = Lazy::new(|| StdMutex::new(json!({
    "settle_ms": 600, "keep_stream": true, "audio": true,
    // A kept stream (with its HID connection and keyboard) is closed this long
    // after the last gesture, as Pinky does: the phone's screen session costs
    // power and can hold the camera and microphone from other apps while up.
    "idle_close_ms": 15000,
    // Replace a kept stream older than this (0 = never). Our RTCP receiver
    // reports keep a session honoured, so this is only a backstop.
    "max_age_s": 0,
    "device_type": "Mac17,7", "framework_version": "2205.3.1", "os_version": "25F71",
})));
/// The stream kept up between gestures when keep_stream is on.
static KEPT: Lazy<Mutex<Option<Stream>>> = Lazy::new(|| Mutex::new(None));

fn cfg_str(k: &str) -> String { HID_CFG.lock().unwrap_or_else(|e| e.into_inner())[k].as_str().unwrap_or("").to_string() }
fn cfg_u64(k: &str) -> u64 { HID_CFG.lock().unwrap_or_else(|e| e.into_inner())[k].as_u64().unwrap_or(0) }
fn gate_kept() -> bool { cfg_bool("keep_stream") }
fn cfg_bool(k: &str) -> bool { HID_CFG.lock().unwrap_or_else(|e| e.into_inner())[k].as_bool().unwrap_or(false) }

/// Merge a JSON object into the HID tunables; "{}" just reads them.
#[no_mangle]
pub extern "C" fn mg_hid_config(json_in: *const c_char) -> *mut c_char {
    let text = arg(json_in);
    let patch: Value = serde_json::from_str(if text.is_empty() { "{}" } else { &text }).unwrap_or(json!({}));
    {
        let mut c = HID_CFG.lock().unwrap_or_else(|e| e.into_inner());
        if let (Some(dst), Some(src)) = (c.as_object_mut(), patch.as_object()) {
            for (k, v) in src { if dst.contains_key(k) { dst.insert(k.clone(), v.clone()); } }
        }
    }
    let keep = cfg_bool("keep_stream");
    guarded(async move {
        if !keep {
            if let Some(s) = KEPT.lock().await.take() { close_stream(s).await; }
        }
        Ok(json!({"config": HID_CFG.lock().unwrap_or_else(|e| e.into_inner()).clone(), "stream_kept": KEPT.lock().await.is_some()}))
    })
}

/// When the last gesture finished (ms since RT start), for the idle close.
static LAST_USE: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

/// Close the kept stream once no gesture has used it for idle_close_ms.
fn schedule_idle_close() {
    let idle = cfg_u64("idle_close_ms");
    if idle == 0 { return; }
    let stamp = now_ms();
    LAST_USE.store(stamp, std::sync::atomic::Ordering::Relaxed);
    RT.spawn(async move {
        tokio::time::sleep(Duration::from_millis(idle)).await;
        if LAST_USE.load(std::sync::atomic::Ordering::Relaxed) != stamp { return; }
        // Same lock order as the gestures (CONN, then KEPT): never mid-gesture.
        let _conn = CONN.lock().await;
        if LAST_USE.load(std::sync::atomic::Ordering::Relaxed) != stamp { return; }
        if let Some(s) = KEPT.lock().await.take() { close_stream(s).await; }
    });
}

/// Open the auth gate: None when the kept stream is (now) up, else a stream just for this call.
async fn gate_open(c: &mut Conn) -> Result<Option<Stream>, String> {
    if cfg_bool("keep_stream") {
        let mut kept = KEPT.lock().await;
        let max_age = cfg_u64("max_age_s");
        let too_old = |k: &Stream| max_age > 0 && k.started.elapsed() > Duration::from_secs(max_age);
        if kept.as_ref().is_some_and(|k| !stream_fresh(k) || too_old(k)) {
            if let Some(old) = kept.take() { close_stream(old).await; }
        }
        let new = kept.is_none();
        STREAM_NEW.store(new, std::sync::atomic::Ordering::Relaxed);
        if new { *kept = Some(start_stream(c).await?); }
        return Ok(None);
    }
    STREAM_NEW.store(true, std::sync::atomic::Ordering::Relaxed);
    Ok(Some(start_stream(c).await?))
}

/// Whether the last gate_open started a new screen stream (touch diagnostics).
static STREAM_NEW: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// Close what gate_open opened; a failure also drops the kept stream so the next call starts fresh.
async fn gate_close(s: Option<Stream>, failed: bool) {
    match s {
        Some(s) => {
            tokio::time::sleep(Duration::from_millis(150)).await;
            close_stream(s).await;
        }
        None if failed => {
            if let Some(k) = KEPT.lock().await.take() { close_stream(k).await; }
        }
        None => schedule_idle_close(),
    }
}

struct Stream {
    client: DisplayServiceClient<Box<dyn ReadWrite>>,
    /// Tasks that read and drop the RTP/RTCP the phone sends: the tunnel's UDP
    /// queues are unbounded, so an unread stream grows memory until iOS kills
    /// the app. They also stamp LAST_PACKET, which tells a live stream.
    drains: Vec<tokio::task::JoinHandle<()>>,
    started: std::time::Instant,
    /// PACKETS when this stream started: whether the phone has sent anything on it.
    packets_at_start: u64,
    /// One HID connection, touchscreen and keyboard for the whole stream (as
    /// Pinky does), instead of a new connection and keyboard for every gesture.
    hid: Option<UniversalHidServiceClient<Box<dyn ReadWrite>>>,
    surface: Option<(u64, Value)>,
    kb: Option<hid::MainKeyboardService>,
}

/// Take the keyboard off the phone, then stop the stream.
async fn close_stream(mut s: Stream) {
    if let (Some(h), Some(kb)) = (s.hid.as_mut(), s.kb.as_mut()) {
        let _ = h.remove_main_keyboard(kb).await;
    }
    let _ = s.client.stop_media_stream().await;
}

impl Stream {
    async fn hid(&mut self, c: &mut Conn) -> Result<&mut UniversalHidServiceClient<Box<dyn ReadWrite>>, String> {
        if self.hid.is_none() {
            let h = UniversalHidServiceClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                .await
                .map_err(|e| format!("hid service: {e:?}"))?;
            self.hid = Some(h);
        }
        Ok(self.hid.as_mut().unwrap())
    }

    async fn touchscreen(&mut self, c: &mut Conn) -> Result<(u64, Value), String> {
        if self.surface.is_none() {
            let list = self.hid(c).await?.list_connected_services().await.unwrap_or_default();
            self.surface = Some((pick_touchscreen(&list), surfaces_json(&list)));
        }
        Ok(self.surface.clone().unwrap())
    }

    /// The keyboard registered on this stream's HID connection.
    async fn keyboard(&mut self, c: &mut Conn) -> Result<(), String> {
        if self.kb.is_none() {
            let kb = self.hid(c).await?.create_main_keyboard().await.map_err(|e| format!("register keyboard: {e:?}"))?;
            self.kb = Some(kb);
            // backboardd needs a moment before the new keyboard's first report.
            tokio::time::sleep(Duration::from_millis(300)).await;
        }
        Ok(())
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        for d in &self.drains { d.abort(); }
    }
}

/// Milliseconds since RT start when the stream last sent anything.
static LAST_PACKET: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
/// Datagrams the phone has sent on any stream (a stream's own count is this minus packets_at_start).
static PACKETS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
static RT_START: Lazy<std::time::Instant> = Lazy::new(std::time::Instant::now);
fn now_ms() -> u64 { RT_START.elapsed().as_millis() as u64 }

/// What the phone last sent on one media port, for our RTCP replies.
#[derive(Default, Clone, Copy)]
struct Seen {
    rtp_port: u16,
    rtcp_port: u16,
    /// RFC 3550 A.1: the highest sequence number seen and how many times it wrapped.
    max_seq: u16,
    cycles: u32,
    seq_started: bool,
    sr: Option<(SenderReport, std::time::Instant)>,
}

/// Read and drop what the phone sends on one media port, and send it an RTCP
/// receiver report every second, as a real receiver does (Pinky,
/// pymobiledevice3): without one the phone can stop honouring the session
/// while still sending, which drops taps and keys silently.
fn drain(sock: idevice::tcp::handle::UdpSocketHandle) -> Vec<tokio::task::JoinHandle<()>> {
    let sock = std::sync::Arc::new(sock);
    let seen = std::sync::Arc::new(StdMutex::new(Seen::default()));
    let (rs, rseen) = (sock.clone(), seen.clone());
    let reader = RT.spawn(async move {
        while let Ok(dg) = rs.recv().await {
            LAST_PACKET.store(now_ms(), std::sync::atomic::Ordering::Relaxed);
            PACKETS.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            let mut st = rseen.lock().unwrap_or_else(|e| e.into_inner());
            if is_rtcp(&dg.data) {
                st.rtcp_port = dg.source_port;
                if let Some(sr) = SenderReport::parse_first(&dg.data) {
                    st.sr = Some((sr, std::time::Instant::now()));
                }
            } else if dg.data.len() >= 4 {
                st.rtp_port = dg.source_port;
                let seq = u16::from_be_bytes([dg.data[2], dg.data[3]]);
                if !st.seq_started {
                    st.seq_started = true;
                    st.max_seq = seq;
                } else {
                    // Ahead of max_seq (modulo 2^16, within half the space): newer. A
                    // lower number then means the 16-bit counter wrapped. Late packets
                    // (behind) leave it as it is.
                    let delta = seq.wrapping_sub(st.max_seq);
                    if delta != 0 && delta < 0x8000 {
                        if seq < st.max_seq {
                            st.cycles = st.cycles.wrapping_add(1 << 16);
                        }
                        st.max_seq = seq;
                    }
                }
            }
        }
    });
    let our_ssrc = uuid::Uuid::new_v4().as_u128() as u32;
    let reporter = RT.spawn(async move {
        loop {
            tokio::time::sleep(Duration::from_secs(1)).await;
            let st = *seen.lock().unwrap_or_else(|e| e.into_inner());
            let port = if st.rtcp_port != 0 { st.rtcp_port } else { st.rtp_port };
            if port == 0 { continue; }
            let blocks: Vec<ReportBlock> = match st.sr {
                Some((sr, at)) => vec![ReportBlock {
                    source_ssrc: sr.ssrc,
                    // Extended highest sequence number: wrap count in the high 16 bits.
                    highest_seq: st.cycles | st.max_seq as u32,
                    lsr: sr.ntp_middle,
                    dlsr: (at.elapsed().as_secs_f64() * 65536.0) as u32,
                    ..Default::default()
                }],
                None => vec![],
            };
            if sock.send_to(port, build_liveness(our_ssrc, "musegadget", &blocks)).await.is_err() { break; }
        }
    });
    vec![reader, reporter]
}

/// The kept stream is alive when the phone sent something in the last 10 s
/// (RTCP sender reports come every second even on a still screen).
fn stream_alive() -> bool {
    now_ms().saturating_sub(LAST_PACKET.load(std::sync::atomic::Ordering::Relaxed)) < 10_000
}

/// Whether a kept stream is still trusted for the next gesture (2027-01-02: on an
/// iPhone with iOS 27.2.1 the first HID taps of a run landed and later ones, sent a
/// few seconds apart on the kept stream, did not). A phone that sends (RTCP every
/// second) and went quiet for 4 s, or one that never sent anything on this stream
/// (so no receiver report ever went back) 3 s after it started, is replaced before
/// the gesture: a fresh stream costs about a second, a silently dropped tap more.
fn stream_fresh(s: &Stream) -> bool {
    let got = PACKETS.load(std::sync::atomic::Ordering::Relaxed) > s.packets_at_start;
    let quiet = now_ms().saturating_sub(LAST_PACKET.load(std::sync::atomic::Ordering::Relaxed));
    if got { quiet < 4_000 } else { s.started.elapsed() < Duration::from_millis(3_000) }
}

/// What a touch went out on: a new or the kept stream, its age, what the phone sent on it.
fn stream_info(s: &Stream) -> Value {
    json!({
        "new": STREAM_NEW.load(std::sync::atomic::Ordering::Relaxed),
        "age_ms": s.started.elapsed().as_millis() as u64,
        "packets": PACKETS.load(std::sync::atomic::Ordering::Relaxed).saturating_sub(s.packets_at_start),
        "last_packet_ms_ago": now_ms().saturating_sub(LAST_PACKET.load(std::sync::atomic::Ordering::Relaxed)),
    })
}

/// When the last touch gesture ended (ms since RT start): the next one waits until
/// MIN_TOUCH_GAP_MS have passed, so two taps sent back to back never run together.
static LAST_TOUCH_END: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
const MIN_TOUCH_GAP_MS: u64 = 150;

/// HID events only land while a displayservice media stream is up (dtuhidd's
/// auth gate). Start one (audio then video, one session); its RTP is ignored.
async fn start_stream(c: &mut Conn) -> Result<Stream, String> {
    let adapter = &mut c.adapter;
    let mut client = DisplayServiceClient::connect_rsd(adapter, &mut c.handshake)
        .await
        .map_err(|e| format!("displayservice (Developer Disk Image mounted?): {e:?}"))?;
    let audio = adapter.bind_udp(0).await.map_err(|e| format!("udp: {e:?}"))?;
    let video = adapter.bind_udp(0).await.map_err(|e| format!("udp: {e:?}"))?;
    let receiver_ip = adapter.host_ip().to_string();
    let sender_ip = adapter.peer_ip().to_string();
    let info = CallInfoBlob {
        call_id: 0,
        client_version: 1,
        device_type: cfg_str("device_type"),
        framework_version: cfg_str("framework_version"),
        os_version: cfg_str("os_version"),
        device_name: None,
        audio_device_uid: None,
    };
    let session = uuid::Uuid::new_v4();
    let audio_call = uuid::Uuid::new_v4().to_string().to_uppercase();
    let offer = build_screen_audio_offer(&audio_call, &info).map_err(|e| format!("audio offer: {e:?}"))?;
    let params = build_start_audio_parameters(&receiver_ip, audio.local_port(), &sender_ip, 50000, offer,
                                              CLIENT_SUPPORTED_FEATURES, session);
    client.start_media_stream(params).await.map_err(|e| format!("audio stream: {e:?}"))?;
    let video_call = uuid::Uuid::new_v4().to_string().to_uppercase();
    let ssrc = uuid::Uuid::new_v4().as_u128() as u32;
    let offer = build_screen_video_offer(&video_call, &info, ssrc).map_err(|e| format!("video offer: {e:?}"))?;
    let params = build_start_video_parameters(&receiver_ip, video.local_port(), &sender_ip, 50001, offer,
                                              CLIENT_SUPPORTED_FEATURES, 1, session);
    client.start_media_stream(params).await.map_err(|e| format!("video stream: {e:?}"))?;
    // backboardd re-matches the HID surfaces against the authenticated stream.
    tokio::time::sleep(Duration::from_millis(cfg_u64("settle_ms"))).await;
    LAST_PACKET.store(now_ms(), std::sync::atomic::Ordering::Relaxed);
    let packets_at_start = PACKETS.load(std::sync::atomic::Ordering::Relaxed);
    let mut drains = drain(audio);
    drains.extend(drain(video));
    Ok(Stream { client, drains, started: std::time::Instant::now(), packets_at_start, hid: None, surface: None, kb: None })
}

enum Gesture {
    Tap(u16, u16),
    /// Two taps 50 ms long with `gap` ms between them, in one screen session
    /// (two separate taps were about a second apart and read as two single taps).
    DoubleTap(u16, u16, u32),
    Drag(u16, u16, u16, u16, u32),
    /// Press and hold still, move, hold at the end, lift: what dragging a home
    /// screen icon (or anything picked up by a long press) needs. A move that
    /// starts at once is read as a swipe (page scroll, pull-down search).
    HoldDrag { from: (u16, u16), to: (u16, u16), move_ms: u32, hold_ms: u32, end_ms: u32 },
    /// Several fingers: each stroke is a finger that touches at its first point's
    /// time, follows its points (t ms from the start, linear between them) and
    /// lifts after its last one. At most 5 strokes touch at once.
    Strokes(Vec<Vec<(u32, u16, u16)>>),
}

/// The touchscreen surface to post to. iOS 26 registers CoreDevice's touchscreen
/// as service 257; later releases can number it differently, so look it up
/// (product "...touchscreen...", not the gesture surface; or usage page 0x0D,
/// usage 0x04) and fall back to 257.
fn pick_touchscreen(list: &[hid::HidSurface]) -> u64 {
    let by_name = list.iter().find(|s| {
        let p = s.product.as_deref().unwrap_or("").to_lowercase();
        p.contains("touchscreen") && !p.contains("gesture")
    });
    let by_usage = list.iter().find(|s| s.primary_usage_page == Some(0x0D) && s.primary_usage == Some(0x04));
    by_name.or(by_usage).map(|s| s.service_id).unwrap_or(hid::DIGITIZER_SURFACE_MAIN_TOUCHSCREEN)
}

fn surfaces_json(list: &[hid::HidSurface]) -> Value {
    Value::Array(list.iter().map(|s| json!({
        "id": s.service_id, "product": s.product, "usage_page": s.primary_usage_page, "usage": s.primary_usage,
    })).collect())
}

/// Contact identities handed to strokes: 2 first, as the single-finger reports use.
const STROKE_IDS: [u8; 5] = [2, 3, 4, 0, 1];

fn stroke_at(points: &[(u32, u16, u16)], t: u32) -> (u16, u16) {
    let mut prev = points[0];
    for p in points {
        if p.0 >= t {
            if p.0 == prev.0 { return (p.1, p.2); }
            let f = (t - prev.0) as f64 / (p.0 - prev.0) as f64;
            let x = prev.1 as f64 + (p.1 as f64 - prev.1 as f64) * f;
            let y = prev.2 as f64 + (p.2 as f64 - prev.2 as f64) * f;
            return (x.round() as u16, y.round() as u16);
        }
        prev = *p;
    }
    let l = points[points.len() - 1];
    (l.1, l.2)
}

/// Play several fingers: one report every 16 ms holding every finger down at
/// that moment; a finger that ends is sent once more as lifted.
async fn play_strokes(h: &mut UniversalHidServiceClient<Box<dyn ReadWrite>>, id: u64, strokes: &[Vec<(u32, u16, u16)>]) -> Result<(), String> {
    let end = strokes.iter().filter_map(|s| s.last().map(|p| p.0)).max().unwrap_or(0);
    // identity per stroke while it is down
    let mut ids: Vec<Option<u8>> = vec![None; strokes.len()];
    let mut done: Vec<bool> = vec![false; strokes.len()];
    let t0 = tokio::time::Instant::now();
    let mut t: u32 = 0;
    loop {
        tokio::time::sleep_until(t0 + Duration::from_millis(t as u64)).await;
        let mut contacts: Vec<hid::TouchscreenContact> = Vec::new();
        for (i, s) in strokes.iter().enumerate() {
            if done[i] || s.is_empty() { continue; }
            let (first, last) = (s[0].0, s[s.len() - 1].0);
            if t < first { continue; }
            if ids[i].is_none() {
                let used: Vec<u8> = ids.iter().zip(done.iter()).filter(|(x, d)| x.is_some() && !**d).map(|(x, _)| x.unwrap()).collect();
                ids[i] = STROKE_IDS.iter().copied().find(|c| !used.contains(c));
                if ids[i].is_none() { return Err("more than 5 fingers touch at once".into()); }
            }
            let (x, y) = stroke_at(s, t);
            // Down until its last point; at the last point it is sent lifted.
            contacts.push(hid::TouchscreenContact { identity: ids[i].unwrap(), touching: t < last, x, y });
            if t >= last { done[i] = true; }
        }
        if !contacts.is_empty() {
            let r = hid::build_multitouch_report(&contacts, None).map_err(|e| format!("touch: {e:?}"))?;
            h.send_report(id, r).await.map_err(|e| format!("touch: {e:?}"))?;
        }
        if t >= end { break; }
        t = (t + 16).min(end);
    }
    Ok(())
}

/// Lift every identity a stroke could hold (after a failure part way).
async fn lift_all(h: &mut UniversalHidServiceClient<Box<dyn ReadWrite>>, id: u64, n: usize) -> Result<(), String> {
    let contacts: Vec<hid::TouchscreenContact> = STROKE_IDS.iter().take(n.clamp(1, 5))
        .map(|&c| hid::TouchscreenContact { identity: c, touching: false, x: 0, y: 0 }).collect();
    let r = hid::build_multitouch_report(&contacts, None).map_err(|e| format!("touch: {e:?}"))?;
    h.send_report(id, r).await.map_err(|e| format!("touch: {e:?}"))
}

async fn touch_report(h: &mut UniversalHidServiceClient<Box<dyn ReadWrite>>, id: u64, state: u8, x: u16, y: u16) -> Result<(), String> {
    h.send_report(id, hid::build_touchscreen_report(state, x, y, None)).await.map_err(|e| format!("touch: {e:?}"))
}

async fn touch(g: Gesture) -> Result<Value, String> {
    let mut guard = conn().await?;
    let c = guard.as_mut().unwrap();
    let mut own = gate_open(c).await?;
    // Same lock order as everywhere else: CONN, then KEPT.
    let mut kept = KEPT.lock().await;
    let result = async {
        let s: &mut Stream = match own.as_mut() {
            Some(s) => s,
            None => kept.as_mut().ok_or_else(|| "screen stream closed; try again".to_string())?,
        };
        let (id, surfaces) = s.touchscreen(c).await?;
        let stream = stream_info(s);
        let since = now_ms().saturating_sub(LAST_TOUCH_END.load(std::sync::atomic::Ordering::Relaxed));
        let waited = MIN_TOUCH_GAP_MS.saturating_sub(since);
        if waited > 0 { tokio::time::sleep(Duration::from_millis(waited)).await; }
        let h = s.hid(c).await?;
        use hid::{TOUCHSCREEN_STATE_CONTACT as DOWN, TOUCHSCREEN_STATE_RELEASE as UP};
        // Every report goes out on a clock (start + planned offset), so a gesture
        // takes the time asked for instead of steps x (sleep + send time); and a
        // gesture that fails half way lifts its fingers instead of leaving one
        // pressed on the screen.
        let mut last = (0u16, 0u16);
        let played: Result<(), String> = async {
            match &g {
                Gesture::Tap(x, y) => {
                    last = (*x, *y);
                    touch_report(h, id, DOWN, *x, *y).await?;
                    tokio::time::sleep(Duration::from_millis(60)).await;
                    touch_report(h, id, UP, *x, *y).await?;
                }
                Gesture::DoubleTap(x, y, gap) => {
                    last = (*x, *y);
                    for i in 0..2 {
                        touch_report(h, id, DOWN, *x, *y).await?;
                        tokio::time::sleep(Duration::from_millis(50)).await;
                        touch_report(h, id, UP, *x, *y).await?;
                        if i == 0 { tokio::time::sleep(Duration::from_millis(*gap as u64)).await; }
                    }
                }
                Gesture::Drag(x1, y1, x2, y2, ms) => {
                    let steps = (ms / 16).clamp(5, 300);
                    let t0 = tokio::time::Instant::now();
                    for i in 0..=steps {
                        let t = i as f64 / steps as f64;
                        let x = (*x1 as f64 + (*x2 as f64 - *x1 as f64) * t).round() as u16;
                        let y = (*y1 as f64 + (*y2 as f64 - *y1 as f64) * t).round() as u16;
                        tokio::time::sleep_until(t0 + Duration::from_millis((*ms as f64 * t) as u64)).await;
                        last = (x, y);
                        touch_report(h, id, DOWN, x, y).await?;
                    }
                    touch_report(h, id, UP, *x2, *y2).await?;
                }
                Gesture::HoldDrag { from: (x1, y1), to: (x2, y2), move_ms, hold_ms, end_ms } => {
                    // Still contact, reported every 20 ms like a resting finger.
                    async fn rest(h: &mut UniversalHidServiceClient<Box<dyn ReadWrite>>, id: u64, x: u16, y: u16, ms: u32) -> Result<(), String> {
                        let t0 = tokio::time::Instant::now();
                        let mut k = 0u64;
                        loop {
                            touch_report(h, id, DOWN, x, y).await?;
                            k += 1;
                            if k * 20 > ms as u64 { return Ok(()); }
                            tokio::time::sleep_until(t0 + Duration::from_millis(k * 20)).await;
                        }
                    }
                    last = (*x1, *y1);
                    rest(h, id, *x1, *y1, *hold_ms).await?;
                    // Ease in and out so the lift-off point is not overshot.
                    let steps = (move_ms / 16).clamp(10, 300);
                    let t0 = tokio::time::Instant::now();
                    for i in 1..=steps {
                        let t = i as f64 / steps as f64;
                        let e = t * t * (3.0 - 2.0 * t);
                        let x = (*x1 as f64 + (*x2 as f64 - *x1 as f64) * e).round() as u16;
                        let y = (*y1 as f64 + (*y2 as f64 - *y1 as f64) * e).round() as u16;
                        tokio::time::sleep_until(t0 + Duration::from_millis((*move_ms as f64 * t) as u64)).await;
                        last = (x, y);
                        touch_report(h, id, DOWN, x, y).await?;
                    }
                    rest(h, id, *x2, *y2, *end_ms).await?;
                    touch_report(h, id, UP, *x2, *y2).await?;
                }
                Gesture::Strokes(strokes) => play_strokes(h, id, strokes).await?,
            }
            Ok(())
        }
        .await;
        LAST_TOUCH_END.store(now_ms(), std::sync::atomic::Ordering::Relaxed);
        if let Err(e) = played {
            // Lift whatever may still be down (best effort), then report.
            match &g {
                Gesture::Strokes(strokes) => { let _ = lift_all(h, id, strokes.len()).await; }
                _ => { let _ = touch_report(h, id, UP, last.0, last.1).await; }
            }
            return Err(e);
        }
        Ok::<Value, String>(json!({"surface": id, "surfaces": surfaces, "kept_stream": gate_kept(), "stream": stream, "gap_wait_ms": waited}))
    }
    .await;
    drop(kept);
    gate_close(own, result.is_err()).await;
    result
}

/// The HID surfaces the phone has registered (diagnostics for touch).
#[no_mangle]
pub extern "C" fn mg_hid_surfaces() -> *mut c_char {
    guarded(async {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut h = UniversalHidServiceClient::connect_rsd(&mut c.adapter, &mut c.handshake)
            .await
            .map_err(|e| format!("hid service: {e:?}"))?;
        let list = h.list_connected_services().await.map_err(|e| format!("hid list: {e:?}"))?;
        Ok(json!({"touchscreen": pick_touchscreen(&list), "surfaces": surfaces_json(&list)}))
    })
}

/// Tap at (x, y) in 0-65535 screen units (0 top/left, 65535 bottom/right).
#[no_mangle]
pub extern "C" fn mg_tap(x: u16, y: u16) -> *mut c_char {
    guarded(touch(Gesture::Tap(x, y)))
}

/// Drag from (x1, y1) to (x2, y2) over about `ms` milliseconds.
#[no_mangle]
pub extern "C" fn mg_drag(x1: u16, y1: u16, x2: u16, y2: u16, ms: u32) -> *mut c_char {
    // Bounded like HoldDrag: a huge ms would hold the HID stream (and CONN) for hours.
    guarded(touch(Gesture::Drag(x1, y1, x2, y2, ms.min(30_000))))
}

/// Two quick taps at (x, y), `gap_ms` apart (default 80 when 0).
#[no_mangle]
pub extern "C" fn mg_double_tap(x: u16, y: u16, gap_ms: u32) -> *mut c_char {
    guarded(touch(Gesture::DoubleTap(x, y, if gap_ms == 0 { 80 } else { gap_ms.min(400) })))
}

/// Several fingers, as JSON: {"strokes": [[[t_ms, x, y], ...], ...]}, x/y in
/// 0..65535 of the screen. Each stroke is one finger; at most 5 at once; 30 s at most.
#[no_mangle]
pub extern "C" fn mg_touch_strokes(json: *const c_char) -> *mut c_char {
    let text = arg(json);
    let parsed: Result<Vec<Vec<(u32, u16, u16)>>, String> = (|| {
        let v: Value = serde_json::from_str(&text).map_err(|e| format!("strokes: {e}"))?;
        let list = v.get("strokes").and_then(|s| s.as_array()).ok_or("strokes: an array is required")?;
        let mut out = Vec::new();
        for s in list {
            let mut pts: Vec<(u32, u16, u16)> = Vec::new();
            for p in s.as_array().ok_or("strokes: each stroke is an array of [t_ms, x, y]")? {
                let a = p.as_array().filter(|a| a.len() == 3).ok_or("strokes: each point is [t_ms, x, y]")?;
                let n = |i: usize| a[i].as_f64().unwrap_or(0.0).max(0.0);
                let t = n(0).min(30_000.0) as u32;
                if let Some(l) = pts.last() { if t < l.0 { return Err("strokes: times must not go back".into()); } }
                pts.push((t, n(1).min(65535.0) as u16, n(2).min(65535.0) as u16));
            }
            if !pts.is_empty() { out.push(pts); }
        }
        if out.is_empty() { return Err("strokes: nothing to play".into()); }
        if out.len() > 20 { return Err("strokes: at most 20 strokes".into()); }
        Ok(out)
    })();
    match parsed {
        Ok(strokes) => guarded(touch(Gesture::Strokes(strokes))),
        Err(e) => out(err(e)),
    }
}

/// Press at (x1, y1) and hold still `hold_ms`, move to (x2, y2) over `move_ms`,
/// hold there `end_ms` (over another icon: makes a folder), then lift.
#[no_mangle]
pub extern "C" fn mg_hold_drag(x1: u16, y1: u16, x2: u16, y2: u16, move_ms: u32, hold_ms: u32, end_ms: u32) -> *mut c_char {
    guarded(touch(Gesture::HoldDrag {
        from: (x1, y1), to: (x2, y2),
        move_ms: move_ms.clamp(100, 10_000), hold_ms: hold_ms.min(5_000), end_ms: end_ms.min(5_000),
    }))
}

const BUTTONS: &[(&str, u64, u64, u64)] = &[
    ("home", 0x0C, 0x40, 80),
    ("power", 0x0C, 0x30, 500),
    ("lock", 0x0C, 0x30, 500),
    ("volume-up", 0x0C, 0xE9, 80),
    ("volume-down", 0x0C, 0xEA, 80),
    ("mute", 0x0C, 0xE2, 80),
    ("siri", 0x0C, 0xCF, 1200),
    ("play-pause", 0x0C, 0xCD, 80),
    ("next-track", 0x0C, 0xB5, 80),
    ("prev-track", 0x0C, 0xB6, 80),
    ("media-stop", 0x0C, 0xB7, 80),
    // Display brightness: real user activity, but not a keyboard key, so no text field
    // sees it. keep-awake sends down then up (net change none).
    ("brightness-up", 0x0C, 0x6F, 30),
    ("brightness-down", 0x0C, 0x70, 30),
];
const KEY_LEFT_SHIFT: u64 = 0xE1;
const KEY_LEFT_GUI: u64 = 0xE3;

fn ascii_to_usage(c: char) -> Option<(u64, bool)> {
    Some(match c {
        'a'..='z' => (0x04 + (c as u64 - 'a' as u64), false),
        'A'..='Z' => (0x04 + (c as u64 - 'A' as u64), true),
        '1'..='9' => (0x1E + (c as u64 - '1' as u64), false),
        '0' => (0x27, false),
        '\n' => (0x28, false),
        '\t' => (0x2B, false),
        ' ' => (0x2C, false),
        '!' => (0x1E, true),
        '@' => (0x1F, true),
        '#' => (0x20, true),
        '$' => (0x21, true),
        '%' => (0x22, true),
        '^' => (0x23, true),
        '&' => (0x24, true),
        '*' => (0x25, true),
        '(' => (0x26, true),
        ')' => (0x27, true),
        '-' => (0x2D, false),
        '_' => (0x2D, true),
        '=' => (0x2E, false),
        '+' => (0x2E, true),
        '[' => (0x2F, false),
        '{' => (0x2F, true),
        ']' => (0x30, false),
        '}' => (0x30, true),
        '\\' => (0x31, false),
        '|' => (0x31, true),
        ';' => (0x33, false),
        ':' => (0x33, true),
        '\'' => (0x34, false),
        '"' => (0x34, true),
        '`' => (0x35, false),
        '~' => (0x35, true),
        ',' => (0x36, false),
        '<' => (0x36, true),
        '.' => (0x37, false),
        '>' => (0x37, true),
        '/' => (0x38, false),
        '?' => (0x38, true),
        _ => return None,
    })
}

fn named_key(name: &str) -> Option<u64> {
    Some(match name.to_ascii_lowercase().as_str() {
        "return" | "enter" => 0x28,
        "esc" | "escape" => 0x29,
        "backspace" => 0x2A,
        "delete" => 0x4C,
        "tab" => 0x2B,
        "space" => 0x2C,
        "right" => 0x4F,
        "left" => 0x50,
        "down" => 0x51,
        "up" => 0x52,
        _ => return None,
    })
}

enum Keys {
    Button(u64, u64, u64),
    Text(String),
    Key(u64, bool),     // usage, with Cmd (paste: cmd+v)
}

/// One key on the virtual keyboard, with an optional modifier held around it.
/// The phone takes typing from a keyboard registered on universalhidservice
/// (as macOS Universal Control does); Indigo keyboard events are dropped on
/// iOS 27.2. The 12 ms hold matches a person's key press.
async fn press(
    h: &mut UniversalHidServiceClient<Box<dyn ReadWrite>>,
    kb: &mut hid::MainKeyboardService,
    usage: u64,
    modifier: Option<u64>,
) -> Result<(), String> {
    let u = |v: u64| hid::KeyboardUsage::new(v as u16).map_err(|e| format!("key {v:#x}: {e:?}"));
    let e = |e: hid::MainKeyboardError| format!("key: {e:?}");
    let key = u(usage)?;
    let m = match modifier { Some(m) => Some(u(m)?), None => None };
    let pressed: Vec<hid::KeyboardUsage> = m.into_iter().chain(std::iter::once(key)).collect();
    if let Some(m) = m {
        h.set_main_keyboard_usages(kb, [m]).await.map_err(e)?;
    }
    h.set_main_keyboard_usages(kb, pressed).await.map_err(e)?;
    tokio::time::sleep(Duration::from_millis(12)).await;
    h.set_main_keyboard_usages(kb, m).await.map_err(e)?;
    if m.is_some() {
        h.set_main_keyboard_usages(kb, []).await.map_err(e)?;
    }
    tokio::time::sleep(Duration::from_millis(12)).await;
    Ok(())
}

async fn keys(what: Keys) -> Result<Value, String> {
    let mut guard = conn().await?;
    let c = guard.as_mut().unwrap();
    let mut own = gate_open(c).await?;
    let mut kept = KEPT.lock().await;
    let result = async {
        let mut skipped = 0usize;
        match what {
            Keys::Button(page, code, hold) => {
                let mut k = IndigoHidClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                    .await
                    .map_err(|e| format!("hid.indigo: {e:?}"))?;
                k.send_button(page, code, ButtonState::Down).await.map_err(|e| format!("button: {e:?}"))?;
                tokio::time::sleep(Duration::from_millis(hold)).await;
                k.send_button(page, code, ButtonState::Up).await.map_err(|e| format!("button: {e:?}"))?;
            }
            other => {
                let s: &mut Stream = match own.as_mut() {
                    Some(s) => s,
                    None => kept.as_mut().ok_or_else(|| "screen stream closed; try again".to_string())?,
                };
                s.keyboard(c).await?;
                let (h, kb) = (s.hid.as_mut().unwrap(), s.kb.as_mut().unwrap());
                match other {
                    Keys::Text(text) => {
                        for ch in text.chars() {
                            match ascii_to_usage(ch) {
                                Some((usage, shift)) => press(h, kb, usage, shift.then_some(KEY_LEFT_SHIFT)).await?,
                                None => skipped += 1,
                            }
                        }
                    }
                    Keys::Key(usage, cmd) => press(h, kb, usage, cmd.then_some(KEY_LEFT_GUI)).await?,
                    Keys::Button(..) => {}
                }
            }
        }
        Ok::<Value, String>(json!({"skipped": skipped, "keyboard": "universal"}))
    }
    .await;
    drop(kept);
    gate_close(own, result.is_err()).await;
    result
}

/// home, power, lock, volume-up, volume-down, mute, siri.
#[no_mangle]
pub extern "C" fn mg_button(name: *const c_char) -> *mut c_char {
    let name = arg(name);
    match BUTTONS.iter().find(|b| b.0 == name) {
        Some(&(_, page, code, hold)) => guarded(keys(Keys::Button(page, code, hold))),
        None => out(err(format!("unknown button {name}"))),
    }
}

/// Type ASCII text on the hardware keyboard path; other characters are
/// skipped (count in "skipped"): put those on the pasteboard and mg_key("paste").
#[no_mangle]
pub extern "C" fn mg_type(text: *const c_char) -> *mut c_char {
    guarded(keys(Keys::Text(arg(text))))
}

/// A named key (return, esc, backspace, delete, tab, space, up/down/left/right)
/// or "paste" (Cmd+V), "select_all" (Cmd+A).
#[no_mangle]
pub extern "C" fn mg_key(name: *const c_char) -> *mut c_char {
    let name = arg(name);
    let k = match name.as_str() {
        "paste" => Some((0x19, true)),
        "select_all" => Some((0x04, true)),
        other => named_key(other).map(|u| (u, false)),
    };
    match k {
        Some((usage, cmd)) => guarded(keys(Keys::Key(usage, cmd))),
        None => out(err(format!("unknown key {name}"))),
    }
}

// ---- pairing wire log -------------------------------------------------------

fn step(s: String) {
    let mut steps = STEPS.lock().unwrap_or_else(|e| e.into_inner());
    if steps.len() < 100 {
        steps.push(s);
    }
}

/// Wraps the pairing socket and writes a short line per message into STEPS,
/// so the app log shows how far the phone got.
#[derive(Debug)]
struct LogSock<S>(S);

fn tlv_summary(bytes: &[u8]) -> String {
    let (mut state, mut error, mut i) = (None, None, 0);
    while i + 2 <= bytes.len() {
        let (t, n) = (bytes[i], bytes[i + 1] as usize);
        let d = bytes.get(i + 2..i + 2 + n).unwrap_or(&[]);
        match t {
            6 => state = d.first().copied(),
            7 => error = d.first().copied(),
            _ => {}
        }
        i += 2 + n;
    }
    let mut s = match state {
        Some(n) => format!("M{n}"),
        None => "pairing data".to_string(),
    };
    if let Some(e) = error {
        s += &format!(" error {e}");
    }
    s
}

fn describe<S: RpPairingSocketProvider>(v: &plist::Value) -> String {
    let d = |v: &plist::Value, k: &str| v.as_dictionary().and_then(|x| x.get(k)).cloned();
    let path = |keys: &[&str]| keys.iter().try_fold(v.clone(), |acc, k| d(&acc, k));
    if let Some(h) = path(&["request", "_0", "handshake", "_0"]) {
        let verify = path(&["request", "_0", "handshake", "_0", "hostOptions", "attemptPairVerify"])
            .and_then(|x| x.as_boolean())
            .unwrap_or(false);
        let _ = h;
        return format!("handshake{}", if verify { " (pair-verify)" } else { "" });
    }
    if path(&["response", "_1", "handshake"]).is_some() {
        return "handshake reply".to_string();
    }
    if let Some(data) = path(&["event", "_0", "pairingData", "_0", "data"]) {
        return match S::deserialize_bytes(data) {
            Some(b) => tlv_summary(&b),
            None => "pairing data (unreadable)".to_string(),
        };
    }
    let keys = |x: &plist::Value| {
        x.as_dictionary()
            .map(|m| m.keys().cloned().collect::<Vec<_>>().join(","))
            .unwrap_or_default()
    };
    let mut s = keys(v);
    for k in ["event", "request", "response", "message"] {
        if let Some(inner) = d(v, k) {
            s += &format!(" {k}:{}", keys(&inner));
            if let Some(z) = d(&inner, "_0") {
                s += &format!(" _0:{}", keys(&z));
            }
        }
    }
    s
}

impl<S: RpPairingSocketProvider + Send> RpPairingSocketProvider for LogSock<S> {
    fn send_plain(
        &mut self,
        value: impl serde::Serialize,
        seq: usize,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = Result<(), idevice::IdeviceError>> + Send + '_>> {
        if let Ok(v) = plist::to_value(&value) {
            step(format!("→ {}", describe::<S>(&v)));
        }
        self.0.send_plain(value, seq)
    }

    fn send_encrypted(
        &mut self,
        ciphertext: Vec<u8>,
        seq: usize,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = Result<(), idevice::IdeviceError>> + Send + '_>> {
        step("→ encrypted".to_string());
        self.0.send_encrypted(ciphertext, seq)
    }

    fn recv_plain<'a>(
        &'a mut self,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = Result<plist::Value, idevice::IdeviceError>> + Send + 'a>> {
        Box::pin(async move {
            let r = self.0.recv_plain().await;
            match &r {
                Ok(v) => step(format!("← {}", describe::<S>(v))),
                Err(e) => step(format!("← closed / error: {e:?}")),
            }
            r
        })
    }

    fn serialize_bytes(b: &[u8]) -> plist::Value {
        S::serialize_bytes(b)
    }

    fn deserialize_bytes(v: plist::Value) -> Option<Vec<u8>> {
        S::deserialize_bytes(v)
    }
}
