use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

pub const APP_NAME: &str = "KOGateway";
pub const USER_AGENT: &str = "KOGateway/0.2 (Windows)";
pub const DEFAULT_API: &str = "https://sub.ko-gateway.ru";
pub const PROXY_ADDR: &str = "127.0.0.1:2080";

#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
pub enum Mode {
    /// Mixed inbound + Windows system proxy: no administrator rights needed.
    #[default]
    SystemProxy,
    /// TUN adapter: whole machine, needs an elevated process.
    Tun,
}

#[derive(Clone, Serialize, Deserialize, Default)]
pub struct Settings {
    pub sub_url: String,
    pub mode: Mode,
    pub core_version: String,
}

pub fn app_dir() -> PathBuf {
    let base = std::env::var("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|_| std::env::temp_dir());
    let dir = base.join(APP_NAME);
    let _ = std::fs::create_dir_all(&dir);
    dir
}

pub fn core_dir() -> PathBuf {
    let dir = app_dir().join("core");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

pub fn core_path() -> PathBuf {
    core_dir().join("sing-box.exe")
}

pub fn settings_path() -> PathBuf {
    app_dir().join("settings.json")
}

pub fn config_path() -> PathBuf {
    app_dir().join("config.json")
}

pub fn log_path() -> PathBuf {
    app_dir().join("core.log")
}

pub fn load_settings() -> Settings {
    std::fs::read_to_string(settings_path())
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or_default()
}

pub fn save_settings(settings: &Settings) {
    if let Ok(text) = serde_json::to_string_pretty(settings) {
        let _ = std::fs::write(settings_path(), text);
    }
}

/// The part of a subscription link that names the subscription: `https://host/s/<token>`.
pub fn subscription_token(link: &str) -> Option<String> {
    let url = link.trim();
    let marker = "/s/";
    let start = url.find(marker)? + marker.len();
    let rest = &url[start..];
    let end = rest
        .find(|c: char| c == '?' || c == '#' || c == '/')
        .unwrap_or(rest.len());
    let token = &rest[..end];
    if token.len() >= 8 {
        Some(token.to_string())
    } else {
        None
    }
}

/// Windows address of the subscription, whatever platform the pasted link asked for.
pub fn windows_subscription(sub_url: &str) -> String {
    let base = sub_url
        .split('?')
        .next()
        .unwrap_or(sub_url)
        .trim_end_matches('/');
    format!("{base}?platform=windows")
}

/// Base API host of a subscription link, e.g. `https://sub.ko-gateway.ru`.
pub fn api_base(sub_url: &str) -> String {
    if let Some(scheme_end) = sub_url.find("://") {
        let rest = &sub_url[scheme_end + 3..];
        let host_end = rest.find('/').unwrap_or(rest.len());
        let host = &rest[..host_end];
        if !host.is_empty() {
            return format!("{}://{}", &sub_url[..scheme_end], host);
        }
    }
    DEFAULT_API.to_string()
}

pub fn autostart_enabled() -> bool {
    let key = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
    std::process::Command::new("reg")
        .args(["query", key, "/v", APP_NAME])
        .creation_no_window()
        .output()
        .map(|out| out.status.success())
        .unwrap_or(false)
}

pub fn set_autostart(enabled: bool) {
    let key = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
    if enabled {
        if let Ok(exe) = std::env::current_exe() {
            let _ = std::process::Command::new("reg")
                .args([
                    "add",
                    key,
                    "/v",
                    APP_NAME,
                    "/t",
                    "REG_SZ",
                    "/d",
                    &format!("\"{}\"", exe.display()),
                    "/f",
                ])
                .creation_no_window()
                .output();
        }
    } else {
        let _ = std::process::Command::new("reg")
            .args(["delete", key, "/v", APP_NAME, "/f"])
            .creation_no_window()
            .output();
    }
}

/// Схема `kogateway://` — сайт отдаёт ссылку прямо в профиль приложения.
///
/// `kogateway://addsub?url=<percent-encoded https://…/s/TOKEN>`
/// Регистрируется в HKCU: без прав администратора и без установщика.
pub fn register_uri_scheme() {
    let Ok(exe) = std::env::current_exe() else {
        return;
    };
    let key = r"HKCU\Software\Classes\kogateway";
    let open = format!(r"{key}\shell\open\command");
    let command = format!("\"{}\" \"%1\"", exe.display());
    let reg = |args: &[&str]| {
        let _ = std::process::Command::new("reg")
            .args(args)
            .creation_no_window()
            .output();
    };
    reg(&["add", key, "/ve", "/t", "REG_SZ", "/d", "URL:K.O. Gateway", "/f"]);
    // Пустое значение URL Protocol — стандартный маркер обработчика схемы.
    reg(&["add", key, "/v", "URL Protocol", "/t", "REG_SZ", "/d", "", "/f"]);
    reg(&["add", &open, "/ve", "/t", "REG_SZ", "/d", command.as_str(), "/f"]);
}

/// Ссылка подписки из командной строки: `kogateway://addsub?url=https%3A%2F%2F…`
pub fn link_from_args() -> Option<String> {
    for arg in std::env::args().skip(1) {
        let lower = arg.to_ascii_lowercase();
        if !lower.starts_with("kogateway://") {
            continue;
        }
        let Some((_, query)) = arg.split_once('?') else {
            continue;
        };
        for pair in query.split('&') {
            let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
            if name.eq_ignore_ascii_case("url") || name.eq_ignore_ascii_case("sub") {
                let link = percent_decode(value);
                if link.starts_with("http://") || link.starts_with("https://") {
                    return Some(link);
                }
            }
        }
    }
    None
}

fn percent_decode(value: &str) -> String {
    let bytes = value.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).ok();
            if let Some(byte) = hex.and_then(|h| u8::from_str_radix(h, 16).ok()) {
                out.push(byte);
                i += 3;
                continue;
            }
        }
        out.push(if bytes[i] == b'+' { b' ' } else { bytes[i] });
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

pub fn is_elevated() -> bool {    let script = "([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent())\
                  .IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)";
    std::process::Command::new("powershell")
        .args(["-NoProfile", "-NonInteractive", "-Command", script])
        .creation_no_window()
        .output()
        .map(|out| String::from_utf8_lossy(&out.stdout).trim().eq_ignore_ascii_case("true"))
        .unwrap_or(false)
}

pub trait HiddenWindow {
    fn creation_no_window(&mut self) -> &mut Self;
}

impl HiddenWindow for std::process::Command {
    fn creation_no_window(&mut self) -> &mut Self {
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            self.creation_flags(0x0800_0000);
        }
        self
    }
}

pub fn open_path(path: &Path) {
    let _ = std::process::Command::new("explorer").arg(path).spawn();
}

/// UAC prompt for the same executable; TUN needs the elevated token.
pub fn relaunch_elevated() {
    if let Ok(exe) = std::env::current_exe() {
        let script = format!("Start-Process -FilePath '{}' -Verb RunAs", exe.display());
        let _ = std::process::Command::new("powershell")
            .args(["-NoProfile", "-NonInteractive", "-Command", &script])
            .creation_no_window()
            .spawn();
    }
}
