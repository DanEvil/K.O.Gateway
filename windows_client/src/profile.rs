use crate::util::{self, Mode, PROXY_ADDR};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::time::Duration;

/// Набор правил меняется редко; раз в трое суток обновляем копию.
const RULESET_TTL: Duration = Duration::from_secs(3 * 24 * 60 * 60);

fn ruleset_dir() -> PathBuf {
    let dir = util::app_dir().join("rulesets");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

fn ruleset_file(tag: &str) -> PathBuf {
    let safe: String = tag
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect();
    ruleset_dir().join(format!("{safe}.srs"))
}

fn ruleset_fresh(path: &Path) -> bool {
    std::fs::metadata(path)
        .ok()
        .filter(|meta| meta.len() > 0)
        .and_then(|meta| meta.modified().ok())
        .and_then(|time| time.elapsed().ok())
        .map(|age| age < RULESET_TTL)
        .unwrap_or(false)
}

/// Скачивает наборы правил заранее, в фоновом потоке: ядру не придётся
/// тянуть их через ещё не поднятый outbound (иначе старт падает за 5 секунд).
pub fn prefetch_rule_sets(raw: &str) {
    let Ok(profile) = serde_json::from_str::<Value>(raw) else {
        return;
    };
    let Some(list) = profile
        .get("route")
        .and_then(|route| route.get("rule_set"))
        .and_then(Value::as_array)
    else {
        return;
    };
    for item in list {
        let Some(url) = item.get("url").and_then(Value::as_str) else {
            continue;
        };
        let tag = item.get("tag").and_then(Value::as_str).unwrap_or("ruleset");
        let path = ruleset_file(tag);
        if ruleset_fresh(&path) {
            continue;
        }
        if let Ok(bytes) = crate::net::fetch_bytes(url) {
            if !bytes.is_empty() {
                let _ = std::fs::write(&path, bytes);
            }
        }
    }
}

fn localize_rule_sets(profile: &mut Value) {
    let Some(list) = profile
        .get_mut("route")
        .and_then(|route| route.get_mut("rule_set"))
        .and_then(Value::as_array_mut)
    else {
        return;
    };
    for item in list.iter_mut() {
        let Some(entry) = item.as_object_mut() else {
            continue;
        };
        // Поле download_detour в sing-box 1.14 удалено; правила берём с диска,
        // поэтому загрузка через неготовый outbound больше не нужна.
        entry.remove("download_detour");
        if entry.get("type").and_then(Value::as_str) != Some("remote") {
            continue;
        }
        let Some(tag) = entry.get("tag").and_then(Value::as_str) else {
            continue;
        };
        let path = ruleset_file(tag);
        if std::fs::metadata(&path)
            .map(|meta| meta.len() > 0)
            .unwrap_or(false)
        {
            entry.remove("url");
            entry.insert("type".to_string(), json!("local"));
            entry.insert("path".to_string(), json!(path.to_string_lossy()));
        }
    }
}

/// Мультиплексирование sing-box 1.14 (sp.mux.sing-box.arpa) не понимает
/// Xray на сервере: соединение висит и TLS до цели не доходит. Каждое
/// соединение идёт напрямую, как в мобильном клиенте.
fn strip_multiplex(profile: &mut Value) {
    let Some(outbounds) = profile.get_mut("outbounds").and_then(Value::as_array_mut) else {
        return;
    };
    for item in outbounds.iter_mut() {
        if let Some(entry) = item.as_object_mut() {
            entry.remove("multiplex");
        }
    }
}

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
    localize_rule_sets(&mut profile);
    strip_multiplex(&mut profile);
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
