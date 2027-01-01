//! iOS / iPadOS 17–26: no on-device pairing (Settings lists pairable hosts only
//! from 27 on), so the pairing comes from a computer: the classic lockdown
//! pairing file that iloader, jitterbugpair, idevice_pair or SideStore's tools
//! make over USB (.mobiledevicepairing / .plist). With it we open the same
//! tunnel StikDebug does: lockdown session on 62078 -> CoreDeviceProxy ->
//! CDTunnel -> userspace TCP -> RSD. A heartbeat keeps lockdown from dropping
//! the network connection.
//!
//! A RemotePairing file (rp_pairing.plist, from idevice's remote pairing) is
//! accepted too and stored where on-device pairing puts its own.

use std::ffi::c_char;
use std::path::Path;
use std::sync::Mutex as StdMutex;

use idevice::core_device_proxy::CoreDeviceProxy;
use idevice::heartbeat::HeartbeatClient;
use idevice::lockdown::LockdownClient;
use idevice::pairing_file::PairingFile;
use idevice::remote_pairing::RpPairingFile;
use idevice::rsd::RsdHandshake;
use idevice::Idevice;
use serde_json::json;

use super::{arg, dir, err, ffi, out, tcp, Conn, HOST_NAME, PAIRING_FILE, RT};

pub(crate) const LOCKDOWN_FILE: &str = "lockdown_pairing.plist";
const LOCKDOWN_PORT: u16 = 62078;
const PROXY_SERVICE: &str = "com.apple.internal.devicecompute.CoreDeviceProxy";
const HEARTBEAT_SERVICE: &str = "com.apple.mobile.heartbeat";

/// The heartbeat of the current lockdown tunnel, stopped when a new one opens.
static HEARTBEAT: StdMutex<Option<tokio::task::JoinHandle<()>>> = StdMutex::new(None);

/// Save a pairing file made on a computer. `path` is a file the app copied in.
/// {"ok":true,"kind":"lockdown"|"rp","udid":...}
#[no_mangle]
pub extern "C" fn mg_import_pairing(path: *const c_char) -> *mut c_char {
    ffi(|| {
        let p = arg(path);
        out(match import(Path::new(&p)) {
            Ok(v) => v,
            Err(e) => err(e),
        })
    })
}

fn import(path: &Path) -> Result<serde_json::Value, String> {
    let directory = dir()?;
    let bytes = std::fs::read(path).map_err(|e| format!("cannot read the file: {e}"))?;
    if bytes.len() > 1_000_000 {
        return Err("file too large for a pairing file".into());
    }
    if let Ok(pf) = PairingFile::from_bytes(&bytes) {
        let udid = pf.udid.clone();
        std::fs::write(directory.join(LOCKDOWN_FILE), &bytes).map_err(|e| format!("cannot save: {e}"))?;
        return Ok(json!({"ok": true, "kind": "lockdown", "udid": udid}));
    }
    // A RemotePairing file: check it parses before it replaces the current one.
    let tmp = directory.join("rp_pairing.import.plist");
    std::fs::write(&tmp, &bytes).map_err(|e| format!("cannot save: {e}"))?;
    let ok = RT.block_on(RpPairingFile::read_from_file(&tmp)).is_ok();
    if ok {
        std::fs::rename(&tmp, directory.join(PAIRING_FILE)).map_err(|e| format!("cannot save: {e}"))?;
        return Ok(json!({"ok": true, "kind": "rp"}));
    }
    let _ = std::fs::remove_file(&tmp);
    Err("not a pairing file (need the .mobiledevicepairing / .plist made for this device by iloader, jitterbugpair or idevice_pair)".into())
}

pub(crate) fn has_lockdown_file(directory: &Path) -> bool {
    directory.join(LOCKDOWN_FILE).exists()
}

/// Tunnel through lockdown + CoreDeviceProxy with the imported pairing file.
pub(crate) async fn open(directory: &Path) -> Result<Conn, String> {
    let bytes = std::fs::read(directory.join(LOCKDOWN_FILE)).map_err(|_| "not paired yet: import a pairing file".to_string())?;
    let pf = PairingFile::from_bytes(&bytes).map_err(|e| format!("pairing file: {e:?}"))?;

    let mut lockdown = LockdownClient::new(Idevice::new(Box::new(tcp(LOCKDOWN_PORT).await?), HOST_NAME));
    lockdown
        .start_session(&pf)
        .await
        .map_err(|e| format!("lockdown session failed (pairing file for another device, or the device was unpaired from that computer?): {e:?}"))?;

    start_heartbeat(&mut lockdown, &pf).await;

    let (port, ssl) = lockdown
        .start_service(PROXY_SERVICE)
        .await
        .map_err(|e| format!("CoreDeviceProxy (Developer Mode on?): {e:?}"))?;
    let mut dev = Idevice::new(Box::new(tcp(port).await?), HOST_NAME);
    if ssl {
        dev.start_session(&pf, false).await.map_err(|e| format!("CoreDeviceProxy TLS: {e:?}"))?;
    }
    let proxy = CoreDeviceProxy::new(dev).await.map_err(|e| format!("CDTunnel: {e:?}"))?;
    let rsd_port = proxy.tunnel_info().server_rsd_port;
    let adapter = proxy.create_software_tunnel().map_err(|e| format!("tunnel: {e:?}"))?;
    let mut adapter = adapter.to_async_handle();
    let rsd = adapter.connect(rsd_port).await.map_err(|e| format!("RSD connect: {e:?}"))?;
    let handshake = RsdHandshake::new(rsd).await.map_err(|e| format!("RSD handshake: {e:?}"))?;
    Ok(Conn { adapter, handshake })
}

/// Answer lockdown's Marco with Polo for as long as the connection lives.
async fn start_heartbeat(lockdown: &mut LockdownClient, pf: &PairingFile) {
    let Ok((port, ssl)) = lockdown.start_service(HEARTBEAT_SERVICE).await else { return };
    let Ok(stream) = tcp(port).await else { return };
    let mut dev = Idevice::new(Box::new(stream), HOST_NAME);
    if ssl && dev.start_session(pf, false).await.is_err() {
        return;
    }
    let task = RT.spawn(async move {
        let mut hb = HeartbeatClient::new(dev);
        let mut interval = 15u64;
        loop {
            match hb.get_marco(interval + 5).await {
                Ok(i) => interval = i.max(1),
                Err(_) => break,
            }
            if hb.send_polo().await.is_err() {
                break;
            }
        }
    });
    if let Some(old) = HEARTBEAT.lock().unwrap_or_else(|e| e.into_inner()).replace(task) {
        old.abort();
    }
}
