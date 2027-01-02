//! Apps, location, system log, IPA install and the XCTest runner that hosts
//! WebDriverAgent (the accessibility tree). Same calling rules as lib.rs:
//! blocking, JSON out, free with mg_free.

use std::ffi::c_char;
use std::sync::Mutex as StdMutex;
use std::time::{Duration, Instant};

use idevice::core_device::AppServiceClient;
use idevice::dvt::location_simulation::LocationSimulationClient;
use idevice::dvt::remote_server::RemoteServerClient;
use idevice::dvt::xctest::{listener::XCUITestListener, TestConfig, XCUITestService};
use idevice::installation_proxy::InstallationProxyClient;
use idevice::os_trace_relay::OsTraceRelayClient;
use idevice::{IdeviceError, RsdService};
use serde_json::{json, Value};
use tokio::sync::mpsc;

use super::{arg, block_bounded, conn, ffi, guarded, out, RT};

// ---- apps -------------------------------------------------------------------

async fn app_service() -> Result<AppServiceClient<Box<dyn idevice::ReadWrite>>, String> {
    let mut guard = conn().await?;
    let c = guard.as_mut().unwrap();
    AppServiceClient::connect_rsd(&mut c.adapter, &mut c.handshake)
        .await
        .map_err(|e| format!("app service (Developer Disk Image mounted?): {e:?}"))
}

/// Installed apps: [{bundle_id, name, version, path, removable, developer, system}].
/// `all` = 0 lists user apps only (plus developer apps), 1 adds system apps.
#[no_mangle]
pub extern "C" fn mg_apps(all: u8) -> *mut c_char {
    guarded(async move {
        let mut svc = app_service().await?;
        let apps = svc
            .list_apps(false, true, all != 0, false, all != 0)
            .await
            .map_err(|e| format!("list apps: {e:?}"))?;
        let list: Vec<Value> = apps
            .iter()
            .filter(|a| !a.is_hidden || all != 0)
            .map(|a| {
                json!({
                    "bundle_id": a.bundle_identifier,
                    "name": a.name,
                    "version": a.version,
                    "path": a.path,
                    "removable": a.is_removable,
                    "developer": a.is_developer_app,
                    "system": a.is_first_party,
                })
            })
            .collect();
        Ok(json!({"apps": list}))
    })
}

/// Running processes: [{pid, path}].
#[no_mangle]
pub extern "C" fn mg_processes() -> *mut c_char {
    guarded(async {
        let mut svc = app_service().await?;
        let procs = svc.list_processes().await.map_err(|e| format!("list processes: {e:?}"))?;
        let list: Vec<Value> = procs
            .iter()
            .map(|p| json!({"pid": p.pid, "path": p.executable_url.as_ref().map(|u| u.relative.clone())}))
            .collect();
        Ok(json!({"processes": list}))
    })
}

/// Pids of the running processes of `bundle_id` (matched by the app's bundle path).
async fn pids_of(svc: &mut AppServiceClient<Box<dyn idevice::ReadWrite>>, bundle_id: &str) -> Result<Vec<u32>, String> {
    let apps = svc.list_apps(true, true, true, true, true).await.map_err(|e| format!("list apps: {e:?}"))?;
    let app = apps
        .iter()
        .find(|a| a.bundle_identifier == bundle_id)
        .ok_or_else(|| format!("app not installed: {bundle_id}"))?;
    let base = app.path.trim_start_matches("file://").trim_end_matches('/').to_string();
    // An empty path would make the prefix "/" and match every process.
    if base.is_empty() {
        return Err(format!("no bundle path for {bundle_id}: cannot tell its processes"));
    }
    let procs = svc.list_processes().await.map_err(|e| format!("list processes: {e:?}"))?;
    Ok(procs
        .iter()
        .filter(|p| {
            p.executable_url
                .as_ref()
                .map(|u| u.relative.trim_start_matches("file://").starts_with(&format!("{base}/")))
                .unwrap_or(false)
        })
        .map(|p| p.pid)
        .collect())
}

/// Launch (or bring to the front) an app; `restart` = 1 kills a running copy first.
#[no_mangle]
pub extern "C" fn mg_app_launch(bundle_id: *const c_char, restart: u8) -> *mut c_char {
    let bundle_id = arg(bundle_id);
    guarded(async move {
        let mut svc = app_service().await?;
        let r = svc
            .launch_application(&bundle_id, &[], restart != 0, false, None, None, None)
            .await
            .map_err(|e| format!("launch {bundle_id}: {e:?}"))?;
        Ok(json!({"pid": r.pid}))
    })
}

/// Kill every process of an app (SIGKILL).
#[no_mangle]
pub extern "C" fn mg_app_kill(bundle_id: *const c_char) -> *mut c_char {
    let bundle_id = arg(bundle_id);
    guarded(async move {
        let mut svc = app_service().await?;
        let pids = pids_of(&mut svc, &bundle_id).await?;
        for pid in &pids {
            svc.send_signal(*pid, 9).await.map_err(|e| format!("kill {pid}: {e:?}"))?;
        }
        Ok(json!({"killed": pids, "was_running": !pids.is_empty()}))
    })
}

/// Is the app running: {"running": bool, "pids": [...]}.
#[no_mangle]
pub extern "C" fn mg_app_state(bundle_id: *const c_char) -> *mut c_char {
    let bundle_id = arg(bundle_id);
    guarded(async move {
        let mut svc = app_service().await?;
        let pids = pids_of(&mut svc, &bundle_id).await?;
        Ok(json!({"running": !pids.is_empty(), "pids": pids}))
    })
}

/// Uninstall an app.
#[no_mangle]
pub extern "C" fn mg_app_uninstall(bundle_id: *const c_char) -> *mut c_char {
    let bundle_id = arg(bundle_id);
    guarded(async move {
        let mut svc = app_service().await?;
        svc.uninstall_app(&bundle_id).await.map_err(|e| format!("uninstall {bundle_id}: {e:?}"))?;
        Ok(json!({}))
    })
}

/// Install a signed .ipa (or .app folder) from a path in our sandbox.
#[no_mangle]
pub extern "C" fn mg_install(path: *const c_char) -> *mut c_char {
    let path = arg(path);
    guarded(async move {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        idevice::utils::installation::install_package_rsd(&mut c.adapter, &mut c.handshake, &path, None)
            .await
            .map_err(|e| format!("install: {e:?}"))?;
        Ok(json!({}))
    })
}

// ---- location ---------------------------------------------------------------

/// The simulated location lasts while its DVT connection is open, so a task
/// owns the connection and takes new coordinates (None = clear and close).
/// With the task's own number, so an ending task clears only its own sender, never
/// one a later mg_location_set put there.
static LOCATION: StdMutex<Option<(u64, mpsc::UnboundedSender<Option<(f64, f64)>>)>> = StdMutex::new(None);
/// Held across check, spawn and store in location_set.
static LOCATION_SETUP: StdMutex<()> = StdMutex::new(());
static LOCATION_ID: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

async fn location_server() -> Result<RemoteServerClient<Box<dyn idevice::ReadWrite>>, String> {
    let mut guard = conn().await?;
    let c = guard.as_mut().unwrap();
    let mut server = RemoteServerClient::connect_rsd(&mut c.adapter, &mut c.handshake)
        .await
        .map_err(|e| format!("DVT (Developer Disk Image mounted?): {e:?}"))?;
    server.read_message(0).await.map_err(|e| format!("DVT: {e:?}"))?;
    Ok(server)
}

async fn location_task(
    mut server: RemoteServerClient<Box<dyn idevice::ReadWrite>>,
    first: (f64, f64),
    ready: tokio::sync::oneshot::Sender<Result<(), String>>,
    mut rx: mpsc::UnboundedReceiver<Option<(f64, f64)>>,
    id: u64,
) {
    let mut sim = match LocationSimulationClient::new(&mut server).await {
        Ok(s) => s,
        Err(e) => {
            let _ = ready.send(Err(format!("location channel: {e:?}")));
            return;
        }
    };
    if let Err(e) = sim.set(first.0, first.1).await {
        let _ = ready.send(Err(format!("set location: {e:?}")));
        return;
    }
    let _ = ready.send(Ok(()));
    while let Some(next) = rx.recv().await {
        match next {
            Some((lat, lon)) => {
                if sim.set(lat, lon).await.is_err() {
                    break;
                }
            }
            None => {
                let _ = sim.clear().await;
                break;
            }
        }
    }
    let mut g = LOCATION.lock().unwrap_or_else(|e| e.into_inner());
    if g.as_ref().map(|(own, _)| *own == id).unwrap_or(false) {
        *g = None;
    }
}

/// Simulate a GPS position until mg_location_clear (or the tunnel drops).
#[no_mangle]
pub extern "C" fn mg_location_set(lat: f64, lon: f64) -> *mut c_char {
    ffi(move || location_set(lat, lon))
}

fn location_set(lat: f64, lon: f64) -> *mut c_char {
    if !(-90.0..=90.0).contains(&lat) || !(-180.0..=180.0).contains(&lon) {
        return out(json!({"ok": false, "error": "latitude must be -90..90 and longitude -180..180"}));
    }
    // One setup at a time: two calls at once would each start a simulation and the
    // second store would orphan the first one's channel.
    let _setup = LOCATION_SETUP.lock().unwrap_or_else(|e| e.into_inner());
    if let Some((_, tx)) = LOCATION.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
        if tx.send(Some((lat, lon))).is_ok() {
            return out(json!({"ok": true, "lat": lat, "lon": lon}));
        }
    }
    let server = match block_bounded(Duration::from_secs(90), location_server()) {
        Ok(Ok(s)) => s,
        Ok(Err(e)) | Err(e) => return out(json!({"ok": false, "error": e})),
    };
    let (tx, rx) = mpsc::unbounded_channel();
    let (ready_tx, ready_rx) = tokio::sync::oneshot::channel();
    let id = LOCATION_ID.fetch_add(1, std::sync::atomic::Ordering::SeqCst) + 1;
    RT.spawn(location_task(server, (lat, lon), ready_tx, rx, id));
    let r = block_bounded(Duration::from_secs(20), ready_rx);
    match r {
        Ok(Ok(Ok(()))) => {
            *LOCATION.lock().unwrap_or_else(|e| e.into_inner()) = Some((id, tx));
            out(json!({"ok": true, "lat": lat, "lon": lon}))
        }
        Ok(Ok(Err(e))) => out(json!({"ok": false, "error": e})),
        _ => out(json!({"ok": false, "error": "location simulation did not start in 20 s"})),
    }
}

/// Back to the real location.
#[no_mangle]
pub extern "C" fn mg_location_clear() -> *mut c_char {
    let tx = LOCATION.lock().unwrap_or_else(|e| e.into_inner()).take();
    match tx {
        Some((_, tx)) => {
            let _ = tx.send(None);
            out(json!({"ok": true, "was_simulating": true}))
        }
        None => out(json!({"ok": true, "was_simulating": false})),
    }
}

// ---- system log -------------------------------------------------------------

/// Collect the system log for `seconds` (1-30): lines whose process, subsystem
/// or text contain `filter` (case-insensitive; empty = all), at most `max` lines.
#[no_mangle]
pub extern "C" fn mg_syslog(seconds: u32, filter: *const c_char, max: u32) -> *mut c_char {
    let filter = arg(filter).to_lowercase();
    let seconds = seconds.clamp(1, 30);
    let max = max.clamp(1, 2000) as usize;
    guarded(async move {
        let client = {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            OsTraceRelayClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                .await
                .map_err(|e| format!("os_trace_relay: {e:?}"))?
        };
        let mut rx = client.start_trace(None).await.map_err(|e| format!("start trace: {e:?}"))?;
        let deadline = Instant::now() + Duration::from_secs(seconds as u64);
        let mut lines = Vec::new();
        let mut seen = 0usize;
        while lines.len() < max {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            let log = match tokio::time::timeout(left, rx.next()).await {
                Ok(Ok(l)) => l,
                Ok(Err(e)) => return Err(format!("log stream: {e:?}")),
                Err(_) => break,
            };
            seen += 1;
            let process = log.filename.rsplit('/').next().unwrap_or("").to_string();
            let (subsystem, category) = log
                .label
                .as_ref()
                .map(|l| (l.subsystem.clone(), l.category.clone()))
                .unwrap_or_default();
            if !filter.is_empty() {
                let hay = format!("{process}\n{subsystem}\n{}", log.message).to_lowercase();
                if !hay.contains(&filter) {
                    continue;
                }
            }
            lines.push(json!({
                "time": log.timestamp.time().to_string(),
                "pid": log.pid,
                "process": process,
                "level": format!("{:?}", log.level).to_lowercase(),
                "subsystem": subsystem,
                "category": category,
                "message": log.message,
            }));
        }
        Ok(json!({"lines": lines, "scanned": seen, "truncated": lines.len() >= max}))
    })
}

// ---- XCTest runner (WebDriverAgent) ----------------------------------------

struct Wda {
    state: String,
    bundle: String,
    error: Option<String>,
    log: Vec<String>,
    task: Option<tokio::task::JoinHandle<()>>,
}

static WDA: StdMutex<Option<Wda>> = StdMutex::new(None);

fn wda_note(f: impl FnOnce(&mut Wda)) {
    if let Some(w) = WDA.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
        f(w);
    }
}

struct WdaListener;

impl XCUITestListener for WdaListener {
    async fn test_runner_ready_with_capabilities(&mut self) -> Result<(), IdeviceError> {
        wda_note(|w| w.state = "running".into());
        Ok(())
    }
    async fn log_message(&mut self, message: &str) -> Result<(), IdeviceError> {
        let m = message.to_string();
        wda_note(|w| {
            if w.log.len() >= 40 {
                w.log.remove(0);
            }
            w.log.push(m);
        });
        Ok(())
    }
    async fn initialization_for_ui_testing_did_fail(&mut self, description: &str) -> Result<(), IdeviceError> {
        let d = description.to_string();
        wda_note(|w| w.error = Some(format!("UI testing init failed: {d}")));
        Ok(())
    }
    async fn did_fail_to_bootstrap(&mut self, description: &str) -> Result<(), IdeviceError> {
        let d = description.to_string();
        wda_note(|w| w.error = Some(format!("bootstrap failed: {d}")));
        Ok(())
    }
}

/// Start the WebDriverAgent runner `bundle_id` (a *.xctrunner app signed with
/// the same Apple ID) on port `port` (0 = 8100). Returns at once; poll
/// mg_wda_state and the WDA HTTP status on 127.0.0.1:port.
#[no_mangle]
pub extern "C" fn mg_wda_start(bundle_id: *const c_char, port: u16) -> *mut c_char {
    let bundle_id = arg(bundle_id);
    ffi(move || wda_start(bundle_id, port))
}

fn wda_start(bundle_id: String, port: u16) -> *mut c_char {
    let port = if port == 0 { 8100 } else { port };
    if let Some(w) = WDA.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
        if w.task.as_ref().map(|t| !t.is_finished()).unwrap_or(false) {
            return out(json!({"ok": true, "already": true, "state": w.state, "bundle_id": w.bundle}));
        }
    }
    let prep = block_bounded(Duration::from_secs(90), async {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut ip = InstallationProxyClient::connect_rsd(&mut c.adapter, &mut c.handshake)
            .await
            .map_err(|e| format!("installation proxy: {e:?}"))?;
        let mut cfg = TestConfig::from_installation_proxy(&mut ip, &bundle_id, None)
            .await
            .map_err(|e| match e {
                IdeviceError::AppNotInstalled => format!("{bundle_id} is not installed"),
                other => format!("runner {bundle_id}: {other:?}"),
            })?;
        let mut env = plist::Dictionary::new();
        env.insert("USE_PORT".into(), plist::Value::String(port.to_string()));
        env.insert("MJPEG_SERVER_PORT".into(), plist::Value::String((port + 1000).to_string()));
        cfg.runner_env = Some(env);
        let mut lockdown = idevice::lockdown::LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake)
            .await
            .map_err(|e| format!("lockdown: {e:?}"))?;
        let major: u8 = lockdown
            .get_value(Some("ProductVersion"), None)
            .await
            .ok()
            .and_then(|v| v.as_string().and_then(|s| s.split('.').next()).and_then(|s| s.parse().ok()))
            .unwrap_or(17);
        Ok::<_, String>((cfg, major, c.adapter.clone(), c.handshake.clone()))
    });
    let (cfg, major, adapter, handshake) = match prep {
        Ok(Ok(v)) => v,
        Ok(Err(e)) | Err(e) => return out(json!({"ok": false, "error": e})),
    };
    *WDA.lock().unwrap_or_else(|e| e.into_inner()) = Some(Wda { state: "starting".into(), bundle: bundle_id.clone(), error: None, log: Vec::new(), task: None });
    let task = RT.spawn(async move {
        let mut listener = WdaListener;
        let r = XCUITestService::run_on_rsd(adapter, handshake, major, cfg, &mut listener, None).await;
        wda_note(|w| {
            w.state = "stopped".into();
            if let Err(e) = r {
                if w.error.is_none() {
                    w.error = Some(format!("{e:?}"));
                }
            }
        });
    });
    wda_note(|w| w.task = Some(task));
    out(json!({"ok": true, "state": "starting", "port": port}))
}

/// {"state": none|starting|running|stopped, "bundle_id", "error", "log": [...]}
#[no_mangle]
pub extern "C" fn mg_wda_state() -> *mut c_char {
    let g = WDA.lock().unwrap_or_else(|e| e.into_inner());
    out(match g.as_ref() {
        None => json!({"ok": true, "state": "none"}),
        Some(w) => {
            let finished = w.task.as_ref().map(|t| t.is_finished()).unwrap_or(false);
            json!({
                "ok": true,
                "state": if finished { "stopped" } else { w.state.as_str() },
                "bundle_id": w.bundle,
                "error": w.error,
                "log": w.log,
            })
        }
    })
}

#[no_mangle]
pub extern "C" fn mg_wda_stop() -> *mut c_char {
    let mut g = WDA.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(w) = g.as_mut() {
        if let Some(t) = w.task.take() {
            t.abort();
        }
        w.state = "stopped".into();
    }
    out(json!({"ok": true}))
}

// ---- home screen names ------------------------------------------------------

fn collect_names(v: &plist::Value, out: &mut serde_json::Map<String, Value>) {
    match v {
        plist::Value::Array(a) => a.iter().for_each(|x| collect_names(x, out)),
        plist::Value::Dictionary(d) => {
            if let (Some(b), Some(n)) = (
                d.get("bundleIdentifier").and_then(|x| x.as_string()),
                d.get("displayName").and_then(|x| x.as_string()),
            ) {
                out.insert(b.to_string(), Value::String(n.to_string()));
            }
            d.values().for_each(|x| collect_names(x, out));
        }
        _ => {}
    }
}

/// The names the Home Screen shows (localized, e.g. 设置), by bundle id. Apps
/// only in the App Library are not in the layout.
#[no_mangle]
pub extern "C" fn mg_app_names() -> *mut c_char {
    guarded(async {
        let mut sb = {
            let mut guard = conn().await?;
            let c = guard.as_mut().unwrap();
            idevice::springboardservices::SpringBoardServicesClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                .await
                .map_err(|e| format!("springboard services: {e:?}"))?
        };
        let state = sb.get_icon_state(Some("2")).await.map_err(|e| format!("icon state: {e:?}"))?;
        let mut names = serde_json::Map::new();
        collect_names(&state, &mut names);
        Ok(json!({"names": names}))
    })
}

/// Which way up SpringBoard draws the screen now (1 portrait, 2 upside down,
/// 3 landscape right, 4 landscape left), from SpringBoard services'
/// getInterfaceOrientation: no XCTest, so it answers where testmanagerd will not
/// (UI automation off). At most 3 s.
#[no_mangle]
pub extern "C" fn mg_interface_orientation() -> *mut c_char {
    guarded(async {
        let work = async {
            let mut sb = {
                let mut guard = conn().await?;
                let c = guard.as_mut().unwrap();
                idevice::springboardservices::SpringBoardServicesClient::connect_rsd(&mut c.adapter, &mut c.handshake)
                    .await
                    .map_err(|e| format!("springboard services: {e:?}"))?
            };
            let o = sb
                .get_interface_orientation()
                .await
                .map_err(|e| format!("interface orientation: {e:?}"))?;
            Ok::<Value, String>(json!({"orientation": o as u8, "via": "springboardservices"}))
        };
        match tokio::time::timeout(Duration::from_secs(3), work).await {
            Ok(r) => r,
            Err(_) => Err("springboard services: no answer within 3 s".to_string()),
        }
    })
}

// ---- UI automation inside this app (no WebDriverAgent) ---------------------

static XCT_HOLD: StdMutex<Option<tokio::task::JoinHandle<()>>> = StdMutex::new(None);
/// The tunnel the held sessions were opened on (crate::TUNNEL_EPOCH).
static XCT_EPOCH: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

/// Be the IDE for this app's own XCTest: open testmanagerd's control session
/// (authorizing `pid`, this app) and a test session under a fresh identifier,
/// and keep both open in the background. The app then sets
/// XCTestSessionIdentifier to the returned `session`, loads XCTest from the
/// Developer Disk Image and turns on automation mode in itself.
#[no_mangle]
pub extern "C" fn mg_xct_authorize(pid: u64) -> *mut c_char {
    ffi(move || xct_authorize(pid, false))
}

/// iOS/iPadOS 27 and later: the same sessions, authorized exactly as the iOS 27
/// iPhone device-tested it (7bf36ac, 2026-12-25): vendored
/// `self_session_on_rsd_v1` with `authorize_test` (reply not read). The RSD
/// testmanagerd names are still read, for the log only (no protocol change).
#[no_mangle]
pub extern "C" fn mg_xct_authorize_modern(pid: u64) -> *mut c_char {
    ffi(move || xct_authorize(pid, true))
}

fn xct_authorize(pid: u64, modern: bool) -> *mut c_char {
    if let Some(t) = XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()).take() {
        t.abort();
    }
    let prep = block_bounded(Duration::from_secs(90), async {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut lockdown = idevice::lockdown::LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake)
            .await
            .map_err(|e| format!("lockdown: {e:?}"))?;
        let major: u8 = lockdown
            .get_value(Some("ProductVersion"), None)
            .await
            .ok()
            .and_then(|v| v.as_string().and_then(|s| s.split('.').next()).and_then(|s| s.parse().ok()))
            .unwrap_or(17);
        let mut tm: Vec<String> = c.handshake.services.keys().filter(|k| k.contains("testmanagerd")).cloned().collect();
        tm.sort();
        Ok::<_, String>((major, c.adapter.clone(), c.handshake.clone(), crate::TUNNEL_EPOCH.load(std::sync::atomic::Ordering::SeqCst), tm))
    });
    let (major, adapter, handshake, epoch, tm_services) = match prep {
        Ok(Ok(v)) => v,
        Ok(Err(e)) | Err(e) => return out(json!({"ok": false, "error": e})),
    };
    let session = uuid::Uuid::new_v4();
    if modern {
        let r = match block_bounded(Duration::from_secs(30), XCUITestService::self_session_on_rsd_v1(adapter, handshake, major, pid, session)) {
            Ok(v) => Ok(v),
            Err(e) if e.contains("panic") => return out(json!({"ok": false, "error": format!("authorize: {e}")})),
            Err(_) => Err(()),
        };
        return match r {
            Ok(Ok(held)) => {
                let task = RT.spawn(async move {
                    let _held = held;
                    loop {
                        tokio::time::sleep(Duration::from_secs(3600)).await;
                    }
                });
                *XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()) = Some(task);
                XCT_EPOCH.store(epoch, std::sync::atomic::Ordering::SeqCst);
                out(json!({"ok": true, "pid": pid, "ios": major, "session": session.to_string().to_uppercase(),
                           "service": "com.apple.dt.testmanagerd.remote", "authorize": "authorize_test (7bf36ac)",
                           "authorize_reply": "not_read", "testmanagerd_services": tm_services}))
            }
            Ok(Err(e)) => out(json!({"ok": false, "error": format!("authorize: {e:?}"), "testmanagerd_services": tm_services})),
            Err(_) => out(json!({"ok": false, "error": "authorize timed out (30 s)", "testmanagerd_services": tm_services})),
        };
    }
    let r = match block_bounded(Duration::from_secs(30), XCUITestService::self_session_on_rsd(adapter, handshake, major, pid, session)) {
        Ok(v) => Ok(v),
        Err(e) if e.contains("panic") => return out(json!({"ok": false, "error": format!("authorize: {e}")})),
        Err(_) => Err(()),
    };
    match r {
        Ok(Ok((ctrl, main, handle, info))) => {
            let held = (ctrl, main, handle);
            let task = RT.spawn(async move {
                let _held = held;
                loop {
                    tokio::time::sleep(Duration::from_secs(3600)).await;
                }
            });
            *XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()) = Some(task);
            XCT_EPOCH.store(epoch, std::sync::atomic::Ordering::SeqCst);
            out(json!({"ok": true, "pid": pid, "ios": major, "session": session.to_string().to_uppercase(),
                       "service": info.service, "proxied": info.proxied, "authorize_reply": info.authorize_reply,
                       "testmanagerd_services": tm_services}))
        }
        Ok(Err(e)) => out(json!({"ok": false, "error": format!("authorize: {e:?}"), "testmanagerd_services": tm_services})),
        Err(_) => out(json!({"ok": false, "error": "authorize timed out (30 s)", "testmanagerd_services": tm_services})),
    }
}

/// testmanagerd's sessions for this app are held on the current tunnel: dropping the
/// tunnel now ends them (automation mode and its banner go, UI actions answer 41).
pub(crate) fn xct_held() -> bool {
    let held = XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|t| !t.is_finished()).unwrap_or(false);
    held && XCT_EPOCH.load(std::sync::atomic::Ordering::SeqCst) == crate::TUNNEL_EPOCH.load(std::sync::atomic::Ordering::SeqCst)
}

/// Whether the sessions mg_xct_authorize opened are still held on the tunnel
/// in use (a reopened tunnel means testmanagerd ended them).
#[no_mangle]
pub extern "C" fn mg_xct_state() -> *mut c_char {
    let held = XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|t| !t.is_finished()).unwrap_or(false);
    let now = crate::TUNNEL_EPOCH.load(std::sync::atomic::Ordering::SeqCst);
    let same = XCT_EPOCH.load(std::sync::atomic::Ordering::SeqCst) == now;
    out(json!({"ok": true, "held": held, "current": held && same}))
}

#[no_mangle]
pub extern "C" fn mg_xct_release() -> *mut c_char {
    let had = XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()).take().map(|t| t.abort()).is_some();
    out(json!({"ok": true, "released": had}))
}

// ---- runner_mode test_host: this app as its own UI test host ------------------
//
// iPadOS 26.7.3 (2027-01-02): testmanagerd authorized our pid (reply "true") and
// automation mode came on, yet every UI action was refused ("Not authorized for
// performing UI testing actions") while tree reads worked. A real runner differs
// from our in-process XCTest in two ways: XCTest's own driver joins the IDE's test
// session (testRunnerReady -> configuration -> startExecutingTestPlan) and a test
// is running. test_host does exactly that in this process: the bridge is the IDE
// (below), the app starts XCTest's driver in itself (_XCTestMain, MGXCT
// startTestHost) with the app's own PlugIns/MuseGadgetRunner.xctest, whose one
// test keeps running. Each stage lands in HOST_LOG for the app's 运行记录.

#[derive(Default)]
struct HostLog {
    events: Vec<String>,
    stage: String,
    error: Option<String>,
    finished: bool,
    started: Option<Instant>,
}

static HOST_LOG: StdMutex<Option<HostLog>> = StdMutex::new(None);

fn host_note(f: impl FnOnce(&mut HostLog)) {
    let mut g = HOST_LOG.lock().unwrap_or_else(|e| e.into_inner());
    let h = g.get_or_insert_with(HostLog::default);
    f(h);
}

fn host_event(line: String) {
    host_note(|h| {
        let t = h.started.map(|s| s.elapsed().as_secs_f64()).unwrap_or(0.0);
        if h.events.len() >= 60 {
            h.events.remove(0);
        }
        h.events.push(format!("{t:.1}s {line}"));
    });
}

struct HostListener;

impl XCUITestListener for HostListener {
    async fn log_debug_message(&mut self, message: &str) -> Result<(), IdeviceError> {
        if let Some(stage) = message.strip_prefix("mg:") {
            let s = stage.to_string();
            host_note(|h| h.stage = s.clone());
            host_event(s);
        }
        Ok(())
    }
    async fn log_message(&mut self, message: &str) -> Result<(), IdeviceError> {
        let mut m = message.to_string();
        if m.len() > 200 {
            let mut cut = 200;
            while !m.is_char_boundary(cut) { cut -= 1; }
            m.truncate(cut);
        }
        host_event(format!("log: {m}"));
        Ok(())
    }
    async fn exchange_protocol_version(&mut self, current: u64, minimum: u64) -> Result<(), IdeviceError> {
        host_event(format!("protocol {current} (min {minimum})"));
        Ok(())
    }
    async fn did_begin_executing_test_plan(&mut self) -> Result<(), IdeviceError> {
        host_note(|h| h.stage = "plan_running".into());
        host_event("didBeginExecutingTestPlan".into());
        Ok(())
    }
    async fn did_finish_executing_test_plan(&mut self) -> Result<(), IdeviceError> {
        host_note(|h| { h.stage = "plan_finished".into(); h.finished = true; });
        host_event("didFinishExecutingTestPlan".into());
        Ok(())
    }
    async fn did_begin_initializing_for_ui_testing(&mut self) -> Result<(), IdeviceError> {
        host_event("didBeginInitializingForUITesting".into());
        Ok(())
    }
    async fn initialization_for_ui_testing_did_fail(&mut self, description: &str) -> Result<(), IdeviceError> {
        let d = description.to_string();
        host_note(|h| h.error = Some(format!("UI testing init failed: {d}")));
        host_event(format!("initializationForUITestingDidFail: {description}"));
        Ok(())
    }
    async fn did_fail_to_bootstrap(&mut self, description: &str) -> Result<(), IdeviceError> {
        let d = description.to_string();
        host_note(|h| h.error = Some(format!("bootstrap failed: {d}")));
        host_event(format!("didFailToBootstrap: {description}"));
        Ok(())
    }
    async fn test_case_did_start(&mut self, test_class: &str, method: &str) -> Result<(), IdeviceError> {
        host_note(|h| h.stage = "test_running".into());
        host_event(format!("testCaseDidStart {test_class}/{method}"));
        Ok(())
    }
    async fn test_case_did_fail(&mut self, test_class: &str, method: &str, message: &str, _file: &str, _line: u64) -> Result<(), IdeviceError> {
        host_event(format!("testCaseDidFail {test_class}/{method}: {message}"));
        Ok(())
    }
    async fn test_case_did_finish(&mut self, result: idevice::dvt::xctest::listener::XCTestCaseResult) -> Result<(), IdeviceError> {
        host_event(format!("testCaseDidFinish {}/{} {}", result.test_class, result.method, result.status));
        Ok(())
    }
}

/// Be the IDE for this app as its own UI test host: control + test session with
/// the bootstrap handler (answers the runner's testRunnerReady with a
/// configuration naming `bundle_url`, the app's own .xctest), authorize `pid`,
/// then in the background wait for the runner's driver channel, start the test
/// plan and answer the runner for as long as it runs. Returns once authorized
/// (the app then starts XCTest in itself); poll mg_xct_host_state.
/// `ctrl_caps` = 1 sends Xcode's IDE capabilities on the control session too;
/// `session` = the test session id to use ("" = a new one).
#[no_mangle]
pub extern "C" fn mg_xct_host_start(pid: u64, bundle_url: *const c_char, module: *const c_char, ctrl_caps: u8, session: *const c_char) -> *mut c_char {
    let bundle_url = super::arg(bundle_url);
    let module = super::arg(module);
    let session = super::arg(session);
    ffi(move || xct_host_start(pid, bundle_url, module, ctrl_caps != 0, session))
}

fn xct_host_start(pid: u64, bundle_url: String, module: String, ctrl_caps: bool, session: String) -> *mut c_char {
    if let Some(t) = XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()).take() {
        t.abort();
    }
    *HOST_LOG.lock().unwrap_or_else(|e| e.into_inner()) = Some(HostLog { started: Some(Instant::now()), stage: "connecting".into(), ..Default::default() });
    let prep = block_bounded(Duration::from_secs(60), async {
        let mut guard = conn().await?;
        let c = guard.as_mut().unwrap();
        let mut lockdown = idevice::lockdown::LockdownClient::connect_rsd(&mut c.adapter, &mut c.handshake)
            .await
            .map_err(|e| format!("lockdown: {e:?}"))?;
        let major: u8 = lockdown
            .get_value(Some("ProductVersion"), None)
            .await
            .ok()
            .and_then(|v| v.as_string().and_then(|s| s.split('.').next()).and_then(|s| s.parse().ok()))
            .unwrap_or(17);
        let mut tm: Vec<String> = c.handshake.services.keys().filter(|k| k.contains("testmanagerd")).cloned().collect();
        tm.sort();
        Ok::<_, String>((major, c.adapter.clone(), c.handshake.clone(), crate::TUNNEL_EPOCH.load(std::sync::atomic::Ordering::SeqCst), tm))
    });
    let (major, adapter, handshake, epoch, tm_services) = match prep {
        Ok(Ok(v)) => v,
        Ok(Err(e)) | Err(e) => {
            host_note(|h| { h.stage = "failed".into(); h.error = Some(e.clone()); });
            return out(json!({"ok": false, "error": e}));
        }
    };
    // A relaunched test host names its session in its launch environment; else a new one.
    let session = uuid::Uuid::parse_str(session.trim()).unwrap_or_else(|_| uuid::Uuid::new_v4());
    let opts = idevice::dvt::xctest::HostOptions { test_bundle_url: bundle_url.clone(), product_module_name: module.clone(), ctrl_capabilities: ctrl_caps };
    let ready_before = idevice::dvt::xctest::RUNNER_READY_REPLIES.load(std::sync::atomic::Ordering::SeqCst);
    let r = block_bounded(Duration::from_secs(30), XCUITestService::host_session_on_rsd(adapter, handshake, major, pid, session, opts));
    let hs = match r {
        Ok(Ok(hs)) => hs,
        Ok(Err(e)) => {
            let e = format!("host session: {e:?}");
            host_note(|h| { h.stage = "failed".into(); h.error = Some(e.clone()); });
            return out(json!({"ok": false, "error": e, "testmanagerd_services": tm_services}));
        }
        Err(e) => {
            let e = if e.contains("panic") { format!("host session: {e}") } else { "host session timed out (30 s)".to_string() };
            host_note(|h| { h.stage = "failed".into(); h.error = Some(e.clone()); });
            return out(json!({"ok": false, "error": e, "testmanagerd_services": tm_services}));
        }
    };
    let info = hs.info.clone();
    host_note(|h| h.stage = "authorized".into());
    host_event(format!("authorized pid {pid}, reply {}", info.authorize_reply));
    let task = RT.spawn(async move {
        let mut hs = hs;
        let mut listener = HostListener;
        host_note(|h| h.stage = "waiting_for_runner".into());
        let r = hs.drive(&mut listener, 90.0).await;
        match r {
            Ok(()) => host_event("runner finished its test plan".into()),
            Err(e) => {
                let e = format!("{e:?}");
                host_note(|h| { if h.error.is_none() { h.error = Some(e.clone()); } h.finished = true; });
                host_event(format!("driver ended: {e}"));
            }
        }
        // Keep the sessions (and the authorization) until released.
        let _held = hs;
        loop {
            tokio::time::sleep(Duration::from_secs(3600)).await;
        }
    });
    *XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()) = Some(task);
    XCT_EPOCH.store(epoch, std::sync::atomic::Ordering::SeqCst);
    out(json!({"ok": true, "pid": pid, "ios": major, "session": session.to_string().to_uppercase(),
               "service": info.service, "proxied": info.proxied, "authorize_reply": info.authorize_reply,
               "testmanagerd_services": tm_services, "bundle_url": bundle_url, "ctrl_caps": ctrl_caps,
               "runner_ready_replies_before": ready_before}))
}

/// What the test host's IDE side has seen: stage (connecting / authorized /
/// waiting_for_runner / driver_channel / plan_started / plan_running /
/// test_running / plan_finished / failed), events (timed lines), error,
/// runner_ready_replies (configurations handed to a runner so far), held.
#[no_mangle]
pub extern "C" fn mg_xct_host_state() -> *mut c_char {
    let held = XCT_HOLD.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|t| !t.is_finished()).unwrap_or(false);
    let g = HOST_LOG.lock().unwrap_or_else(|e| e.into_inner());
    let ready = idevice::dvt::xctest::RUNNER_READY_REPLIES.load(std::sync::atomic::Ordering::SeqCst);
    match g.as_ref() {
        Some(h) => out(json!({"ok": true, "stage": h.stage, "events": h.events, "error": h.error, "finished": h.finished,
                              "runner_ready_replies": ready, "held": held,
                              "age_s": h.started.map(|s| s.elapsed().as_secs()).unwrap_or(0)})),
        None => out(json!({"ok": true, "stage": "none", "events": [], "runner_ready_replies": ready, "held": held})),
    }
}

/// Launch `bundle_id` (this app) again through DVT process control the way Xcode
/// launches a test host: KillExisting (this process ends here), ActivateSuspended,
/// the environment given as JSON {"KEY": "value"}. The caller does not see the
/// answer when it is itself the app being relaunched; the new process picks up.
#[no_mangle]
pub extern "C" fn mg_xct_relaunch(bundle_id: *const c_char, env_json: *const c_char) -> *mut c_char {
    let bundle_id = super::arg(bundle_id);
    let env_json = super::arg(env_json);
    guarded(async move {
        let env_map: serde_json::Map<String, Value> = serde_json::from_str(&env_json).map_err(|e| format!("env: {e}"))?;
        let mut env = plist::Dictionary::new();
        for (k, v) in env_map {
            env.insert(k, plist::Value::String(v.as_str().map(str::to_string).unwrap_or_else(|| v.to_string())));
        }
        let mut dvt = tokio::time::timeout(Duration::from_secs(15), location_server())
            .await
            .map_err(|_| "instruments: no answer within 15 s".to_string())??;
        let mut pc = idevice::dvt::process_control::ProcessControlClient::new(&mut dvt)
            .await
            .map_err(|e| format!("process control: {e:?}"))?;
        let mut opts = plist::Dictionary::new();
        opts.insert("StartSuspendedKey".into(), plist::Value::Boolean(false));
        opts.insert("KillExisting".into(), plist::Value::Boolean(true));
        opts.insert("ActivateSuspended".into(), plist::Value::Boolean(true));
        opts.insert("__ActivateSuspended".into(), plist::Value::Boolean(true));
        let args = vec![
            plist::Value::String("-NSTreatUnknownArgumentsAsOpen".into()),
            plist::Value::String("NO".into()),
            plist::Value::String("-ApplePersistenceIgnoreState".into()),
            plist::Value::String("YES".into()),
        ];
        let pid = pc
            .launch_with_options(bundle_id.clone(), env, args, opts)
            .await
            .map_err(|e| format!("launch {bundle_id}: {e:?}"))?;
        Ok(json!({"pid": pid}))
    })
}
