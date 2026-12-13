use crate::util::{self, Mode, PROXY_ADDR};
use serde_json::{json, Value};

/// The server profile already carries tun + mixed inbound; keep only what the chosen mode can run.
pub fn prepare(raw: &str, mode: Mode) -> Result<Value, String> {
    let mut profile: Value =
        serde_json::from_str(raw).map_err(|e| format!("Подписка не разобрана: {e}"))?;
    if !profile.is_object() {
        return Err("Подписка не является профилем sing-box".to_string());
    }

    let port: u16 = PROXY_ADDR
        .rsplit(':')
        .next()
        .and_then(|p| p.parse().ok())
        .unwrap_or(2080);
    let mixed = json!({
        "type": "mixed",
        "tag": "mixed-in",
        "listen": "127.0.0.1",
        "listen_port": port,
        "set_system_proxy": true
    });

    let inbounds = profile
        .as_object_mut()
        .unwrap()
        .entry("inbounds")
        .or_insert_with(|| Value::Array(Vec::new()));
    if let Some(list) = inbounds.as_array_mut() {
        match mode {
            Mode::SystemProxy => {
                list.retain(|item| item.get("type").and_then(Value::as_str) != Some("tun"))
            }
            Mode::Tun => {
                if !list
                    .iter()
                    .any(|item| item.get("type").and_then(Value::as_str) == Some("tun"))
                {
                    list.insert(
                        0,
                        json!({
                            "type": "tun",
                            "tag": "tun-in",
                            "address": ["172.19.0.1/30"],
                            "mtu": 1320,
                            "auto_route": true,
                            "strict_route": true,
                            "stack": "mixed"
                        }),
                    );
                }
            }
        }
        if !list
            .iter()
            .any(|item| item.get("type").and_then(Value::as_str) == Some("mixed"))
        {
            list.push(mixed);
        }
    }

    let cache = util::app_dir().join("cache.db");
    profile["experimental"] = json!({
        "cache_file": { "enabled": true, "path": cache.to_string_lossy() }
    });
    profile["log"] = json!({ "level": "warn", "timestamp": true });
    Ok(profile)
}

pub fn write(profile: &Value) -> Result<(), String> {
    let text = serde_json::to_string_pretty(profile).map_err(|e| e.to_string())?;
    std::fs::write(util::config_path(), text).map_err(|e| format!("Конфиг не записан: {e}"))
}
