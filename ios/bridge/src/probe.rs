//! VPN-free probe: can this app reach its own lockdownd (62078) and
//! RemotePairing listener without the loopback VPN?
//!
//! Routes tried, each with plain BSD socket calls (our own code):
//!   vpn       10.7.0.1 (the loopback VPN, today's route; the baseline)
//!   ff00      fe80:ff00::1 scoped to lo0, socket bound to lo0 (IPV6_BOUND_IF)
//!   own:<if>  ::ffff:<this phone's IPv4 on <if>> on a dual-stack IPv6 socket
//!             bound to lo0, so lockdownd sees a real on-link source address
//!             (the technique zhosix/ldprobe described for iOS 26.4+)
//! Each port per route: TCP connect, then
//!   62078: lockdown QueryType (unauthenticated: only shows lockdownd answers)
//!   RemotePairing: pair-verify with our saved pairing, and when that passes
//!   the whole tunnel (listener port on the same route, TLS-PSK, RSD), which
//!   is what screenshots, touch and XCTest need.
//! Never touches the open tunnel.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, SocketAddrV6};
use std::time::{Duration, Instant};

use idevice::remote_pairing::{connect_tls_psk_tunnel_native, RemotePairingClient, RpPairingFile, RpPairingSocket};
use idevice::rsd::RsdHandshake;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

use crate::{dir, guarded, rp_port, HOST_NAME, PAIRING_FILE};

const LOCKDOWN_PORT: u16 = 62078;
const STEP_TIMEOUT: Duration = Duration::from_secs(4);

#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Route {
    Vpn,
    Ff00,
    Own { ifname: String, ip: Ipv4Addr },
    /// The phone's own global IPv6 address on <ifname> (source is also a GUA);
    /// untested whether remotepairingd lets a GUA-sourced connection through.
    Own6 { ifname: String, ip: Ipv6Addr },
}

impl Route {
    pub(crate) fn name(&self) -> String {
        match self {
            Route::Vpn => "vpn".into(),
            Route::Ff00 => "ff00".into(),
            Route::Own { ifname, .. } => format!("own:{ifname}"),
            Route::Own6 { ifname, .. } => format!("own6:{ifname}"),
        }
    }
    fn target(&self) -> String {
        match self {
            Route::Vpn => "10.7.0.1".into(),
            Route::Ff00 => "fe80:ff00::1%lo0".into(),
            Route::Own { ip, .. } => format!("::ffff:{ip} via lo0"),
            Route::Own6 { ip, .. } => format!("{ip} via lo0"),
        }
    }
}

/// Up, non-loopback, non-point-to-point interfaces with an IPv4 address
/// (en0 Wi-Fi, bridge100 Personal Hotspot...), plus the VPN's own utun ones
/// left out: 10.7.x is the VPN route already.
fn own_ipv4() -> Vec<(String, Ipv4Addr)> {
    let mut out = Vec::new();
    #[cfg(unix)]
    unsafe {
        let mut head: *mut libc::ifaddrs = std::ptr::null_mut();
        if libc::getifaddrs(&mut head) != 0 {
            return out;
        }
        let mut p = head;
        while !p.is_null() {
            let ifa = &*p;
            p = ifa.ifa_next;
            if ifa.ifa_addr.is_null() || (*ifa.ifa_addr).sa_family as i32 != libc::AF_INET {
                continue;
            }
            let flags = ifa.ifa_flags as i32;
            if flags & libc::IFF_UP == 0 || flags & libc::IFF_LOOPBACK != 0 || flags & libc::IFF_POINTOPOINT != 0 {
                continue;
            }
            let sin = &*(ifa.ifa_addr as *const libc::sockaddr_in);
            let ip = Ipv4Addr::from(u32::from_be(sin.sin_addr.s_addr));
            if ip.is_loopback() || ip.is_link_local() || ip.octets()[0..2] == [10, 7] {
                continue;
            }
            let name = std::ffi::CStr::from_ptr(ifa.ifa_name).to_string_lossy().into_owned();
            if !out.iter().any(|(n, a): &(String, Ipv4Addr)| n == &name && *a == ip) {
                out.push((name, ip));
            }
        }
        libc::freeifaddrs(head);
    }
    out
}

/// The phone's own global (2000::/3) IPv6 addresses on up, non-loopback,
/// non-point-to-point interfaces (en0's GUA). Link-local, ULA and the VPN's
/// own addresses are left out.
fn own_ipv6() -> Vec<(String, Ipv6Addr)> {
    let mut out = Vec::new();
    #[cfg(unix)]
    unsafe {
        let mut head: *mut libc::ifaddrs = std::ptr::null_mut();
        if libc::getifaddrs(&mut head) != 0 {
            return out;
        }
        let mut p = head;
        while !p.is_null() {
            let ifa = &*p;
            p = ifa.ifa_next;
            if ifa.ifa_addr.is_null() || (*ifa.ifa_addr).sa_family as i32 != libc::AF_INET6 {
                continue;
            }
            let flags = ifa.ifa_flags as i32;
            if flags & libc::IFF_UP == 0 || flags & libc::IFF_LOOPBACK != 0 || flags & libc::IFF_POINTOPOINT != 0 {
                continue;
            }
            let sin6 = &*(ifa.ifa_addr as *const libc::sockaddr_in6);
            let ip = Ipv6Addr::from(sin6.sin6_addr.s6_addr);
            // Global unicast only: first three bits 001 (2000::/3).
            if ip.segments()[0] & 0xE000 != 0x2000 {
                continue;
            }
            let name = std::ffi::CStr::from_ptr(ifa.ifa_name).to_string_lossy().into_owned();
            if !out.iter().any(|(n, a): &(String, Ipv6Addr)| n == &name && *a == ip) {
                out.push((name, ip));
            }
        }
        libc::freeifaddrs(head);
    }
    out
}

const ROUTE_FILE: &str = "route";

/// The route the last whole tunnel came up on (saved; vpn when none).
fn saved_route() -> Option<String> {
    dir().ok().and_then(|d| std::fs::read_to_string(d.join(ROUTE_FILE)).ok()).map(|t| t.trim().to_string()).filter(|t| !t.is_empty())
}

fn save_route(r: &Route) {
    if let Ok(d) = dir() {
        let _ = std::fs::write(d.join(ROUTE_FILE), r.name());
    }
}

/// Every route there is now: vpn, ff00, then own:<if> per interface.
fn all_routes() -> Vec<Route> {
    let mut routes = vec![Route::Vpn, Route::Ff00];
    for (ifname, ip) in own_ipv4() {
        routes.push(Route::Own { ifname, ip });
    }
    for (ifname, ip) in own_ipv6() {
        routes.push(Route::Own6 { ifname, ip });
    }
    routes
}

/// Order to try: the saved route first (own:<if> follows the interface's
/// current address), then vpn, ff00, own:*.
const FORCE_FILE: &str = "route_force";

/// A route chosen by hand (设置 › 连接路线): only it is tried. "auto" or none = all.
fn forced_route() -> Option<String> {
    dir().ok()
        .and_then(|d| std::fs::read_to_string(d.join(FORCE_FILE)).ok())
        .map(|t| t.trim().to_string())
        .filter(|t| !t.is_empty() && t != "auto")
}

/// Set the route by hand: "auto", "vpn", "ff00" or "own" (every own:<if>).
#[no_mangle]
pub extern "C" fn mg_set_route(name: *const std::ffi::c_char) -> *mut std::ffi::c_char {
    let name = crate::arg(name);
    guarded(async move {
        let d = dir()?;
        if !["auto", "vpn", "ff00", "own", "own6"].contains(&name.as_str()) {
            return Err(format!("unknown route {name}: auto, vpn, ff00, own or own6"));
        }
        std::fs::write(d.join(FORCE_FILE), &name).map_err(|e| e.to_string())?;
        Ok(json!({"route_force": name}))
    })
}

pub(crate) fn ordered_routes() -> Vec<Route> {
    if let Some(f) = forced_route() {
        return all_routes().into_iter().filter(|r| r.name() == f || (f == "own" && r.name().starts_with("own:")) || (f == "own6" && r.name().starts_with("own6:"))).collect();
    }
    let mut all = all_routes();
    if let Some(name) = saved_route() {
        if let Some(i) = all.iter().position(|r| r.name() == name) {
            let r = all.remove(i);
            all.insert(0, r);
        }
    }
    all
}

/// Connect to `port` on the first route that answers. Errors keep the
/// 10.7.0.1 wording the app looks for (it refreshes the RemotePairing port).
pub(crate) async fn tcp_any(port: u16) -> Result<(TcpStream, Route), String> {
    let mut errors = Vec::new();
    for r in ordered_routes() {
        match connect(&r, port).await {
            Ok(s) => return Ok((s, r)),
            Err(e) => errors.push(format!("{}: {e}", r.name())),
        }
    }
    Err(format!(
        "cannot reach 10.7.0.1:{port} or a VPN-free route ({}); is the loopback VPN (LocalDevVPN / Shadowrocket / Loon) on, or Wi-Fi / Personal Hotspot?",
        errors.join("; ")
    ))
}

/// The tunnel came up on `r`: use it first next time.
pub(crate) fn tunnel_up_on(r: &Route) {
    if saved_route().as_deref() != Some(r.name().as_str()) {
        save_route(r);
    }
    *CURRENT.lock().unwrap() = Some(r.name());
}

/// The route the open tunnel uses (for status).
pub(crate) static CURRENT: std::sync::Mutex<Option<String>> = std::sync::Mutex::new(None);

pub(crate) async fn connect_on(r: &Route, port: u16) -> Result<TcpStream, String> {
    connect(r, port).await.map_err(|e| format!("{} port {port}: {e}", r.name()))
}

fn lo0_index() -> u32 {
    #[cfg(unix)]
    unsafe {
        return libc::if_nametoindex(b"lo0\0".as_ptr() as *const libc::c_char);
    }
    #[allow(unreachable_code)]
    0
}

/// Darwin's IPV6_BOUND_IF (netinet6/in6.h); not in every libc release.
#[cfg(any(target_os = "ios", target_os = "macos"))]
const IPV6_BOUND_IF: libc::c_int = 125;

fn bind_lo0(sock: &socket2::Socket) -> std::io::Result<()> {
    #[cfg(any(target_os = "ios", target_os = "macos"))]
    {
        use std::os::fd::AsRawFd;
        let idx: libc::c_int = lo0_index() as libc::c_int;
        let r = unsafe {
            libc::setsockopt(
                sock.as_raw_fd(),
                libc::IPPROTO_IPV6,
                IPV6_BOUND_IF,
                &idx as *const _ as *const libc::c_void,
                std::mem::size_of::<libc::c_int>() as libc::socklen_t,
            )
        };
        if r != 0 {
            return Err(std::io::Error::last_os_error());
        }
        Ok(())
    }
    #[cfg(not(any(target_os = "ios", target_os = "macos")))]
    {
        let _ = sock;
        Err(std::io::Error::new(std::io::ErrorKind::Unsupported, "IPV6_BOUND_IF is Darwin only"))
    }
}

/// Connect on a route (blocking, in spawn_blocking), handed to tokio.
async fn connect(route: &Route, port: u16) -> Result<TcpStream, String> {
    let route = route.clone();
    let r = tokio::task::spawn_blocking(move || -> Result<std::net::TcpStream, String> {
        use socket2::{Domain, Protocol, SockAddr, Socket, Type};
        let (sock, addr) = match &route {
            Route::Vpn => {
                let s = Socket::new(Domain::IPV4, Type::STREAM, Some(Protocol::TCP)).map_err(|e| format!("socket: {e}"))?;
                (s, SockAddr::from(SocketAddr::new(IpAddr::V4(Ipv4Addr::new(10, 7, 0, 1)), port)))
            }
            Route::Ff00 => {
                let s = Socket::new(Domain::IPV6, Type::STREAM, Some(Protocol::TCP)).map_err(|e| format!("socket: {e}"))?;
                bind_lo0(&s).map_err(|e| format!("IPV6_BOUND_IF lo0: {e}"))?;
                let ip: Ipv6Addr = "fe80:ff00::1".parse().unwrap();
                (s, SockAddr::from(SocketAddrV6::new(ip, port, 0, lo0_index())))
            }
            Route::Own { ip, .. } => {
                let s = Socket::new(Domain::IPV6, Type::STREAM, Some(Protocol::TCP)).map_err(|e| format!("socket: {e}"))?;
                s.set_only_v6(false).map_err(|e| format!("IPV6_V6ONLY off: {e}"))?;
                bind_lo0(&s).map_err(|e| format!("IPV6_BOUND_IF lo0: {e}"))?;
                (s, SockAddr::from(SocketAddrV6::new(ip.to_ipv6_mapped(), port, 0, 0)))
            }
            Route::Own6 { ip, .. } => {
                let s = Socket::new(Domain::IPV6, Type::STREAM, Some(Protocol::TCP)).map_err(|e| format!("socket: {e}"))?;
                bind_lo0(&s).map_err(|e| format!("IPV6_BOUND_IF lo0: {e}"))?;
                (s, SockAddr::from(SocketAddrV6::new(*ip, port, 0, 0)))
            }
        };
        #[cfg(any(target_os = "ios", target_os = "macos"))]
        let _ = sock.set_nosigpipe(true);
        sock.connect_timeout(&addr, STEP_TIMEOUT).map_err(|e| e.to_string())?;
        let s: std::net::TcpStream = sock.into();
        s.set_nonblocking(true).map_err(|e| e.to_string())?;
        Ok(s)
    })
    .await
    .map_err(|e| format!("join: {e}"))??;
    TcpStream::from_std(r).map_err(|e| e.to_string())
}

/// lockdownd's unauthenticated QueryType; "com.apple.mobile.lockdown" means it answered.
async fn query_type(mut s: TcpStream) -> Result<String, String> {
    let mut d = plist::Dictionary::new();
    d.insert("Label".into(), plist::Value::String("MuseGadget".into()));
    d.insert("Request".into(), plist::Value::String("QueryType".into()));
    let mut body = Vec::new();
    plist::Value::Dictionary(d).to_writer_xml(&mut body).map_err(|e| e.to_string())?;
    let mut msg = (body.len() as u32).to_be_bytes().to_vec();
    msg.extend_from_slice(&body);
    let work = async {
        s.write_all(&msg).await.map_err(|e| format!("send: {e}"))?;
        let mut len = [0u8; 4];
        s.read_exact(&mut len).await.map_err(|e| format!("read: {e}"))?;
        let n = u32::from_be_bytes(len) as usize;
        if n > 1 << 20 {
            return Err(format!("odd reply length {n}"));
        }
        let mut buf = vec![0u8; n];
        s.read_exact(&mut buf).await.map_err(|e| format!("read: {e}"))?;
        let v: plist::Value = plist::from_bytes(&buf).map_err(|e| format!("plist: {e}"))?;
        Ok(v.as_dictionary()
            .and_then(|d| d.get("Type"))
            .and_then(|t| t.as_string())
            .unwrap_or("(no Type)")
            .to_string())
    };
    tokio::time::timeout(STEP_TIMEOUT, work).await.map_err(|_| "no answer (timeout)".to_string())?
}

/// Pair-verify on this route, then the whole tunnel on the same route.
async fn remote_pairing(route: &Route, s: TcpStream, out: &mut Value) -> Result<(), String> {
    let path = dir()?.join(PAIRING_FILE);
    let mut file = RpPairingFile::read_from_file(&path).await.map_err(|_| "not paired yet".to_string())?;
    let mut rpc = RemotePairingClient::new(RpPairingSocket::new(s), HOST_NAME);
    tokio::time::timeout(STEP_TIMEOUT * 2, rpc.connect(&mut file, || async { String::new() }))
        .await
        .map_err(|_| "pair-verify timed out".to_string())?
        .map_err(|e| format!("pair-verify: {e:?}"))?;
    out["pair_verify"] = json!(true);
    let port = tokio::time::timeout(STEP_TIMEOUT, rpc.create_tcp_listener())
        .await
        .map_err(|_| "tunnel listener timed out".to_string())?
        .map_err(|e| format!("tunnel listener: {e:?}"))?;
    out["tunnel_port"] = json!(port);
    let raw = connect(route, port).await.map_err(|e| format!("tunnel port {port}: {e}"))?;
    let tunnel = tokio::time::timeout(STEP_TIMEOUT * 2, connect_tls_psk_tunnel_native(raw, rpc.encryption_key()))
        .await
        .map_err(|_| "TLS-PSK timed out".to_string())?
        .map_err(|e| format!("TLS-PSK: {e:?}"))?;
    let client_ip: IpAddr = tunnel.info.client_address.parse().map_err(|e| format!("client ip: {e}"))?;
    let server_ip: IpAddr = tunnel.info.server_address.parse().map_err(|e| format!("server ip: {e}"))?;
    let rsd_port = tunnel.info.server_rsd_port;
    let mut adapter = idevice::tcp::adapter::Adapter::new(Box::new(tunnel.into_inner()), client_ip, server_ip).to_async_handle();
    let rsd = tokio::time::timeout(STEP_TIMEOUT, adapter.connect(rsd_port))
        .await
        .map_err(|_| "RSD connect timed out".to_string())?
        .map_err(|e| format!("RSD connect: {e:?}"))?;
    let hs = tokio::time::timeout(STEP_TIMEOUT, RsdHandshake::new(rsd))
        .await
        .map_err(|_| "RSD handshake timed out".to_string())?
        .map_err(|e| format!("RSD handshake: {e:?}"))?;
    out["tunnel"] = json!(true);
    out["rsd_services"] = json!(hs.services.len());
    Ok(())
}

async fn probe_one(route: &Route, port: u16, rp: bool) -> Value {
    let started = Instant::now();
    let mut v = json!({"route": route.name(), "target": route.target(), "port": port});
    match connect(route, port).await {
        Err(e) => {
            v["connect"] = json!(false);
            v["error"] = json!(e);
        }
        Ok(s) => {
            v["connect"] = json!(true);
            if rp {
                if let Err(e) = remote_pairing(route, s, &mut v).await {
                    v["error"] = json!(e);
                }
            } else {
                match query_type(s).await {
                    Ok(t) => v["query_type"] = json!(t),
                    Err(e) => v["error"] = json!(e),
                }
            }
        }
    }
    v["ms"] = json!(started.elapsed().as_millis() as u64);
    v
}

/// Try every route on lockdownd and RemotePairing; JSON with one row each and
/// a verdict: the routes that gave a whole tunnel without the VPN.
#[no_mangle]
pub extern "C" fn mg_probe_direct() -> *mut std::ffi::c_char {
    guarded(async {
        let routes = all_routes();
        let rp = rp_port();
        let mut rows = Vec::new();
        for r in &routes {
            rows.push(probe_one(r, LOCKDOWN_PORT, false).await);
            rows.push(probe_one(r, rp, true).await);
        }
        let direct = |key: &str| -> Vec<String> {
            rows.iter()
                .filter(|x| x["route"] != "vpn" && x[key].as_bool() == Some(true))
                .map(|x| x["route"].as_str().unwrap_or("").to_string())
                .collect()
        };
        let lockdown_direct: Vec<String> = rows
            .iter()
            .filter(|x| x["route"] != "vpn" && x["query_type"].is_string())
            .map(|x| x["route"].as_str().unwrap_or("").to_string())
            .collect();
        let tunnel_direct = direct("tunnel");
        // Best: a VPN-free route with a whole tunnel (ff00 before own:*, the
        // order routes are listed in), else the vpn when it gave one. Saved, so
        // the next tunnel tries it first; the others stay as fallbacks.
        let vpn_tunnel = rows.iter().any(|x| x["route"] == "vpn" && x["tunnel"].as_bool() == Some(true));
        let best = tunnel_direct.first().cloned().or(if vpn_tunnel { Some("vpn".to_string()) } else { None });
        if let Some(b) = &best {
            if let Some(r) = routes.iter().find(|r| &r.name() == b) {
                save_route(r);
            }
        }
        let verdict = if !tunnel_direct.is_empty() {
            format!("tunnel without VPN works via {}", tunnel_direct.join(", "))
        } else if !lockdown_direct.is_empty() {
            format!("lockdownd reachable without VPN via {}, RemotePairing tunnel not", lockdown_direct.join(", "))
        } else {
            "no VPN-free route".to_string()
        };
        Ok(json!({
            "rp_port": rp,
            "interfaces": own_ipv4().iter().map(|(n, a)| format!("{n} {a}")).chain(own_ipv6().iter().map(|(n, a)| format!("{n} {a}"))).collect::<Vec<_>>(),
            "results": rows,
            "lockdown_direct": lockdown_direct,
            "tunnel_direct": tunnel_direct,
            "verdict": verdict,
            "best_route": best,
            "saved_route": saved_route(),
        }))
    })
}

const LOCKDOWN_PAIR_FILE: &str = "lockdown_pair.plist";

/// Experimental (branch feat/direct-connect): ask lockdownd itself to pair
/// over a VPN-free route (own:<if> first, then ff00). Normally its "Trust this
/// computer" dialog only shows for USB hosts; this finds out what iOS says.
/// On success the classic pair record is saved as lockdown_pair.plist.
#[no_mangle]
pub extern "C" fn mg_lockdown_pair() -> *mut std::ffi::c_char {
    guarded(async {
        let mut routes: Vec<Route> = all_routes().into_iter().filter(|r| matches!(r, Route::Own { .. } | Route::Own6 { .. })).collect();
        routes.push(Route::Ff00);
        let mut tries = Vec::new();
        for r in routes {
            let s = match connect(&r, LOCKDOWN_PORT).await {
                Ok(s) => s,
                Err(e) => {
                    tries.push(json!({"route": r.name(), "connect": false, "error": e}));
                    continue;
                }
            };
            let dev = idevice::Idevice::new(Box::new(s), "MuseGadget");
            let mut ld = idevice::lockdown::LockdownClient::new(dev);
            let host_id = uuid::Uuid::new_v4().to_string().to_uppercase();
            let buid = uuid::Uuid::new_v4().to_string().to_uppercase();
            // Up to a minute: lockdownd answers "dialog pending" while it waits for 信任.
            match tokio::time::timeout(Duration::from_secs(60), ld.pair(host_id, buid, Some(HOST_NAME))).await {
                Err(_) => tries.push(json!({"route": r.name(), "connect": true, "error": "no answer in 60 s (dialog never answered?)"})),
                Ok(Err(e)) => tries.push(json!({"route": r.name(), "connect": true, "error": format!("{e:?}")})),
                Ok(Ok(p)) => {
                    let bytes = p.serialize().map_err(|e| format!("serialize: {e:?}"))?;
                    let path = dir()?.join(LOCKDOWN_PAIR_FILE);
                    std::fs::write(&path, bytes).map_err(|e| e.to_string())?;
                    tries.push(json!({"route": r.name(), "connect": true, "paired": true}));
                    return Ok(json!({"paired": true, "route": r.name(), "tries": tries}));
                }
            }
        }
        Ok(json!({"paired": false, "tries": tries}))
    })
}
