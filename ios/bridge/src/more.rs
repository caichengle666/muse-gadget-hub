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
    ffi(move || xct_authorize(pid))
}

fn xct_authorize(pid: u64) -> *mut c_char {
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
