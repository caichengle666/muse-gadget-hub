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
const PROBE_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(5);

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
    let bytes = std::fs::read(directory.join(LOCKDOWN_FILE)).map_err(|_| crate::not_paired())?;
    let pf = PairingFile::from_bytes(&bytes).map_err(|e| format!("pairing file: {e:?}"))?;

    // Step by step, so a failure says where it stopped: the tunnel (before the
    // pairing file is used at all), the wrong device, or the device refusing this host.
    let stream = tcp(LOCKDOWN_PORT).await.map_err(|e| format!("[1/4 连 10.7.0.1:62078] {e}"))?;
    let mut idev = Idevice::new(Box::new(stream), HOST_NAME);
    match tokio::time::timeout(PROBE_TIMEOUT, idev.get_type()).await {
        Ok(Ok(_)) => {}
        Ok(Err(e)) if format!("{e:?}").contains("ConnectionReset") => return Err(format!(
            "[2/4 lockdown 应答] 隧道是通的（62078 接受了连接），但 lockdown 一收到请求就断开（{e:?}）：这台设备还没开无线连接，不接受网络上的 lockdown。\
             插 USB 到电脑开一次：Xcode「窗口 › 设备与模拟器」里选它勾「通过网络连接」，或用 idevice_pair 生成配对文件（会顺带打开）并重新导入，再点「连接」")),
        Ok(Err(e)) => return Err(format!(
            "[2/4 lockdown 应答] 连上了 62078 但 lockdown 没应答就断开（{e:?}）。这一步还没用到配对文件，问题在回环隧道：\
             确认 iPad 已连 Wi-Fi、LocalDevVPN 显示已连接（断开再连一次）、没有别的 VPN 在用，再点「连接」")),
        Err(_) => return Err("[2/4 lockdown 应答] 连上了 62078 但 lockdown 5 秒没应答。这一步还没用到配对文件：\
             确认 iPad 已连 Wi-Fi、LocalDevVPN 已连接（断开再连一次），再点「连接」".to_string()),
    }
    let mut lockdown = LockdownClient::new(idev);
    // Unauthenticated, so it works before the session: catches a file for another device.
    if let (Ok(Ok(v)), Some(want)) = (
        tokio::time::timeout(PROBE_TIMEOUT, lockdown.get_value(Some("UniqueDeviceID"), None)).await,
        pf.udid.as_deref(),
    ) {
        if let Some(have) = v.as_string() {
            if !have.eq_ignore_ascii_case(want) {
                return Err(format!(
                    "[3/4 核对设备] 配对文件是设备 {want} 的，这台是 {have}：在电脑上为这台设备重新生成或复制配对文件，到「工具 › 配对 › 换一个配对文件」导入"));
            }
        }
    }
    lockdown.start_session(&pf).await.map_err(|e| format!(
        "[4/4 lockdown 会话] 隧道和 lockdown 都通了，但设备拒绝了这份配对记录（{e:?}）。\
         常见原因：电脑上的信任已失效（iPad 上「还原位置与隐私」或「还原所有设置」后要重新点信任），或这份记录不允许无线连接。\
         在电脑上用 idevice_pair 或 iloader 为这台 iPad 重新生成配对文件（会顺带打开无线连接）再导入"))?;

    start_heartbeat(&mut lockdown, &pf).await;

    let (port, ssl) = lockdown
        .start_service(PROXY_SERVICE)
        .await
        .map_err(|e| format!("[会话后] 开 CoreDeviceProxy 失败（开发者模式打开了吗？）：{e:?}"))?;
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
