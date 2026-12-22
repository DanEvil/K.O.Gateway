use crate::util::{self, HiddenWindow, USER_AGENT};
use serde::Deserialize;
use serde_json::Value;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Duration;

/// Зеркало архива ядра на своём домене: GitHub в РФ часто отдаёт таймаут.
const CORE_MIRROR_PATH: &str = "/download/windows/core";
const CORE_MIRROR_NAME: &str = "sing-box-windows-amd64.zip";

fn agent() -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(15))
        .timeout_read(Duration::from_secs(60))
        .user_agent(USER_AGENT)
        .build()
}

#[derive(Clone, Debug)]
pub struct PairSession {
    pub id: String,
    pub secret: String,
    pub pair_url: String,
    pub expires_in: u64,
}

/// Свежий установщик, который нашёл сервер.
#[derive(Clone, Debug)]
pub struct UpdateInfo {
    pub version: String,
    pub url: String,
}

#[derive(Deserialize)]
struct WindowsVersionAnswer {
    #[serde(default)]
    latest_version: String,
    #[serde(default)]
    update_available: bool,
    #[serde(default)]
    download_url: String,
}

/// Спросить у сайта, не вышла ли сборка новее этой.
///
/// Ошибки сети не всплывают в интерфейс: приложение работает и без проверки,
/// поэтому недоступный манифест — это «обновлений нет», а не красная плашка.
pub fn check_update(api: &str) -> Option<UpdateInfo> {
    let url = format!(
        "{}/api/v1/windows/version?build={}",
        api.trim_end_matches('/'),
        util::APP_BUILD
    );
    let body = agent().get(&url).call().ok()?.into_string().ok()?;
    let answer: WindowsVersionAnswer = serde_json::from_str(&body).ok()?;
    if !answer.update_available || answer.download_url.trim().is_empty() {
        return None;
    }
    Some(UpdateInfo {
        version: answer.latest_version,
        url: answer.download_url,
    })
}

#[derive(Clone, Debug)]
pub enum PairState {
    Pending,
    Ready { windows: String, android: String },
    Expired,
}

pub fn pair_start(api: &str) -> Result<PairSession, String> {
    let body = agent()
        .post(&format!("{}/api/v1/pair/start", api.trim_end_matches('/')))
        .set("Content-Type", "application/json")
        .send_string("{}")
        .map_err(http_error)?
        .into_string()
        .map_err(|e| e.to_string())?;
    let json: Value = serde_json::from_str(&body).map_err(|e| e.to_string())?;
    Ok(PairSession {
        id: field(&json, "id")?,
        secret: field(&json, "secret")?,
        pair_url: field(&json, "pair_url")?,
        expires_in: json
            .get("expires_in")
            .and_then(Value::as_u64)
            .unwrap_or(600),
    })
}

pub fn pair_status(api: &str, id: &str, secret: &str) -> Result<PairState, String> {
    let url = format!(
        "{}/api/v1/pair/status?id={}&secret={}",
        api.trim_end_matches('/'),
        urlencode(id),
        urlencode(secret)
    );
    let body = agent()
        .get(&url)
        .call()
        .map_err(http_error)?
        .into_string()
        .map_err(|e| e.to_string())?;
    let json: Value = serde_json::from_str(&body).map_err(|e| e.to_string())?;
    match json.get("status").and_then(Value::as_str).unwrap_or("") {
        "ready" => {
            let urls = json.get("urls").cloned().unwrap_or(Value::Null);
            Ok(PairState::Ready {
                windows: urls
                    .get("windows")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
                android: urls
                    .get("android")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
            })
        }
        "expired" => Ok(PairState::Expired),
        _ => Ok(PairState::Pending),
    }
}

/// The panel serves a full sing-box profile for `?platform=windows`; anything else is an error page.
pub fn fetch_subscription(sub_url: &str) -> Result<String, String> {
    let url = util::windows_subscription(sub_url);
    let response = agent()
        .get(&url)
        .set("Accept", "application/json")
        .call()
        .map_err(|e| format!("Подписка не загружена: {}", http_error(e)))?;
    let body = response
        .into_string()
        .map_err(|e| format!("Подписка не загружена: {e}"))?;
    if !body.trim_start().starts_with('{') {
        let hint = body
            .lines()
            .next()
            .unwrap_or("")
            .chars()
            .take(160)
            .collect::<String>();
        return Err(format!("Ответ не похож на подписку: {hint}"));
    }
    let _: Value =
        serde_json::from_str(&body).map_err(|e| format!("Подписка не разобрана: {e}"))?;
    Ok(body)
}

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    assets: Vec<Asset>,
}

#[derive(Deserialize)]
struct Asset {
    name: String,
    browser_download_url: String,
}

/// Скачивает sing-box и кладёт `sing-box.exe` (+ `wintun.dll`, если есть) в каталог ядра.
///
/// Сначала пробуем зеркало на своём сервере (тот же домен, что и подписка):
/// GitHub из РФ может отваливаться по таймауту, а зеркало доступно там, где
/// уже работает подписка. GitHub остаётся запасным источником.
pub fn download_core(api: &str, progress: impl Fn(&str)) -> Result<String, String> {
    let mirror_url = format!("{}{}", api.trim_end_matches('/'), CORE_MIRROR_PATH);
    progress("Скачиваю ядро с сервера K.O. Gateway…");
    let mirror_err = match fetch_core_archive(&mirror_url, CORE_MIRROR_NAME, "mirror", &progress) {
        Ok(()) => return Ok("с сервера K.O. Gateway".to_string()),
        Err(err) => err,
    };

    progress("Пробую скачать ядро с GitHub…");
    match download_core_from_github(&progress) {
        Ok(tag) => Ok(tag),
        Err(github_err) => Err(format!(
            "Ядро sing-box не скачано.\nСервер: {mirror_err}\nGitHub: {github_err}"
        )),
    }
}

fn download_core_from_github(progress: &impl Fn(&str)) -> Result<String, String> {
    progress("Ищу свежий sing-box на GitHub…");
    let release_url = "https://api.github.com/repos/SagerNet/sing-box/releases/latest";
    let response = agent()
        .get(release_url)
        .set("Accept", "application/vnd.github+json")
        .call()
        .map_err(|e| format!("GitHub недоступен: {}", http_error(e)))?;
    let body = response
        .into_string()
        .map_err(|e| format!("Ответ GitHub не получен: {e}"))?;
    let release: Release =
        serde_json::from_str(&body).map_err(|e| format!("Ответ GitHub не разобран: {e}"))?;
    let asset = release
        .assets
        .iter()
        .find(|a| a.name.contains("windows-amd64") && a.name.ends_with(".zip"))
        .ok_or_else(|| "В релизе GitHub нет сборки windows-amd64".to_string())?;

    progress("Скачиваю sing-box с GitHub…");
    fetch_core_archive(
        &asset.browser_download_url,
        &asset.name,
        &release.tag_name,
        progress,
    )?;
    Ok(release.tag_name)
}

fn fetch_core_archive(
    url: &str,
    zip_name: &str,
    label: &str,
    progress: &impl Fn(&str),
) -> Result<(), String> {
    let downloads = util::app_dir().join("downloads");
    std::fs::create_dir_all(&downloads)
        .map_err(|e| format!("Папка загрузок недоступна: {e}"))?;
    let zip_path = downloads.join(zip_name);
    let part_path = downloads.join(format!("{zip_name}.part"));

    let response = agent()
        .get(url)
        .call()
        .map_err(|e| format!("архив не отдан: {}", http_error(e)))?;
    let mut reader = response.into_reader();
    let mut file = std::fs::File::create(&part_path)
        .map_err(|e| format!("файл не создан: {e}"))?;
    if let Err(e) = std::io::copy(&mut reader, &mut file) {
        drop(file);
        let _ = std::fs::remove_file(&part_path);
        return Err(format!("загрузка прервана: {e}"));
    }
    drop(file);
    if let Err(e) = std::fs::rename(&part_path, &zip_path) {
        let _ = std::fs::remove_file(&part_path);
        return Err(format!("архив не сохранён: {e}"));
    }

    let unpack = downloads.join(format!("unpack-{label}"));
    let _ = std::fs::remove_dir_all(&unpack);
    progress("Распаковываю…");
    let result = unpack_and_install(&zip_path, &unpack);
    let _ = std::fs::remove_file(&zip_path);
    let _ = std::fs::remove_dir_all(&unpack);
    result
}

fn unpack_and_install(zip_path: &Path, unpack: &Path) -> Result<(), String> {
    std::fs::create_dir_all(unpack)
        .map_err(|e| format!("папка распаковки недоступна: {e}"))?;
    let zip_arg = zip_path.display().to_string().replace('\'', "''");
    let unpack_arg = unpack.display().to_string().replace('\'', "''");
    let status = std::process::Command::new("powershell")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            &format!(
                "Expand-Archive -LiteralPath '{zip_arg}' -DestinationPath '{unpack_arg}' -Force"
            ),
        ])
        .creation_no_window()
        .status()
        .map_err(|e| format!("PowerShell не запустился: {e}"))?;
    if !status.success() {
        return Err("не удалось распаковать архив".to_string());
    }

    let exe = find_file(unpack, "sing-box.exe")
        .ok_or_else(|| "в архиве нет sing-box.exe".to_string())?;
    let target = util::core_path();
    let tmp = target.with_extension("exe.new");
    std::fs::copy(&exe, &tmp).map_err(|e| format!("ядро не записано: {e}"))?;
    if let Err(e) = std::fs::rename(&tmp, &target) {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("ядро не установлено: {e}"));
    }
    if let Some(wintun) = find_file(unpack, "wintun.dll") {
        let _ = std::fs::copy(wintun, util::core_dir().join("wintun.dll"));
    }
    Ok(())
}

/// Готовый набор правил для rule-set: маленький бинарник, кэшируется на диск.
pub fn fetch_bytes(url: &str) -> Result<Vec<u8>, String> {
    let mut reader = agent().get(url).call().map_err(http_error)?.into_reader();
    let mut bytes = Vec::new();
    reader.read_to_end(&mut bytes).map_err(|e| e.to_string())?;
    Ok(bytes)
}

fn find_file(root: &Path, name: &str) -> Option<PathBuf> {
    let entries = std::fs::read_dir(root).ok()?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            if let Some(found) = find_file(&path, name) {
                return Some(found);
            }
        } else if path
            .file_name()
            .map(|n| n.eq_ignore_ascii_case(name))
            .unwrap_or(false)
        {
            return Some(path);
        }
    }
    None
}

fn field(json: &Value, key: &str) -> Result<String, String> {
    json.get(key)
        .and_then(Value::as_str)
        .map(str::to_string)
        .ok_or_else(|| format!("В ответе нет поля {key}"))
}

fn http_error(err: ureq::Error) -> String {
    match err {
        ureq::Error::Status(code, response) => {
            let body = response.into_string().unwrap_or_default();
            let hint = body
                .lines()
                .next()
                .unwrap_or("")
                .chars()
                .take(160)
                .collect::<String>();
            format!("HTTP {code}: {hint}")
        }
        ureq::Error::Transport(t) => format!("Сеть недоступна: {t}"),
    }
}

fn urlencode(value: &str) -> String {
    value
        .bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                (b as char).to_string()
            }
            _ => format!("%{b:02X}"),
        })
        .collect()
}
