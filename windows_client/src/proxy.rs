use crate::util::{HiddenWindow, PROXY_ADDR};

const KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings";

pub fn enable() {
    reg(&[
        "add",
        KEY,
        "/v",
        "ProxyEnable",
        "/t",
        "REG_DWORD",
        "/d",
        "1",
        "/f",
    ]);
    reg(&[
        "add",
        KEY,
        "/v",
        "ProxyServer",
        "/t",
        "REG_SZ",
        "/d",
        PROXY_ADDR,
        "/f",
    ]);
    reg(&[
        "add",
        KEY,
        "/v",
        "ProxyOverride",
        "/t",
        "REG_SZ",
        "/d",
        "<local>",
        "/f",
    ]);
    notify();
}

pub fn disable() {
    reg(&[
        "add",
        KEY,
        "/v",
        "ProxyEnable",
        "/t",
        "REG_DWORD",
        "/d",
        "0",
        "/f",
    ]);
    notify();
}

fn reg(args: &[&str]) {
    let _ = std::process::Command::new("reg")
        .args(args)
        .creation_no_window()
        .output();
}

/// WinINET caches the proxy settings; tell it to re-read them now.
fn notify() {
    let script = r#"
Add-Type -Namespace WinInet -Name Native -MemberDefinition '[DllImport("wininet.dll", SetLastError=true)] public static extern bool InternetSetOption(IntPtr h, int o, IntPtr b, int l);'
[WinInet.Native]::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0) | Out-Null
[WinInet.Native]::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0) | Out-Null
"#;
    let _ = std::process::Command::new("powershell")
        .args(["-NoProfile", "-NonInteractive", "-Command", script])
        .creation_no_window()
        .output();
}
