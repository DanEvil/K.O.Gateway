use crate::util::{self, HiddenWindow, Mode};
use std::fs::OpenOptions;
use std::process::{Child, Command, Stdio};

pub struct Core {
    child: Option<Child>,
    mode: Option<Mode>,
}

impl Core {
    pub fn new() -> Self {
        Self {
            child: None,
            mode: None,
        }
    }

    pub fn running(&mut self) -> bool {
        if let Some(child) = self.child.as_mut() {
            match child.try_wait() {
                Ok(None) => true,
                _ => {
                    self.child = None;
                    let _ = std::fs::remove_file(util::core_pid_path());
                    false
                }
            }
        } else {
            false
        }
    }

    pub fn start(&mut self, mode: Mode) -> Result<(), String> {
        self.stop_child();
        let core = util::core_path();
        if !core.exists() {
            return Err("Ядро sing-box не скачано".to_string());
        }
        if mode.needs_admin() && !util::is_elevated() {
            return Err("TUN-режим требует запуска от имени администратора".to_string());
        }
        let log = OpenOptions::new()
            .create(true)
            .append(true)
            .open(util::log_path())
            .map_err(|e| format!("Лог не открыт: {e}"))?;
        let mut command = Command::new(&core);
        command
            .arg("run")
            .arg("-c")
            .arg(util::config_path())
            .arg("--disable-color")
            .stdin(Stdio::null())
            .stdout(Stdio::from(log.try_clone().map_err(|e| e.to_string())?))
            .stderr(Stdio::from(log));
        // Прокси из окружения (корпоративный, отладчик, другой клиент) не должен
        // перехватывать загрузку rule-set: свой туннель ядро поднимает само.
        for key in [
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
        ] {
            command.env_remove(key);
        }
        command.creation_no_window();
        let child = command
            .spawn()
            .map_err(|e| format!("Ядро не запустилось: {e}"))?;
        let _ = std::fs::write(util::core_pid_path(), child.id().to_string());
        self.child = Some(child);
        self.mode = Some(mode);
        if mode == Mode::SystemProxy {
            crate::proxy::enable();
        }
        Ok(())
    }

    pub fn stop(&mut self) {
        self.stop_child();
        self.mode = None;
        crate::proxy::disable();
    }

    pub fn stop_child(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
        let _ = std::fs::remove_file(util::core_pid_path());
    }
}

impl Drop for Core {
    fn drop(&mut self) {
        // Окно закрыли на подключении: прокси не должен остаться в реестре.
        if self.mode.take() == Some(Mode::SystemProxy) || self.child.is_some() {
            crate::proxy::disable();
        }
        self.stop_child();
    }
}

/// Ядро могло остаться от прошлой сессии: PID пишем при старте и убираем при штатном
/// выходе, поэтому живой PID в файле — это осиротевший sing-box после падения окна.
pub fn kill_stale_core() {
    let Ok(text) = std::fs::read_to_string(util::core_pid_path()) else {
        return;
    };
    let Ok(pid) = text.trim().parse::<u32>() else {
        let _ = std::fs::remove_file(util::core_pid_path());
        return;
    };
    if pid == 0 || !image_matches(pid) {
        let _ = std::fs::remove_file(util::core_pid_path());
        return;
    }
    let _ = Command::new("taskkill")
        .args(["/PID", &pid.to_string(), "/F", "/T"])
        .creation_no_window()
        .output();
    let _ = std::fs::remove_file(util::core_pid_path());
}

/// PID мог достаться другому процессу: гасим только своё ядро.
fn image_matches(pid: u32) -> bool {
    let filter = format!("PID eq {pid}");
    match Command::new("tasklist")
        .args(["/FI", &filter, "/FO", "CSV", "/NH"])
        .creation_no_window()
        .output()
    {
        Ok(out) => {
            let text = String::from_utf8_lossy(&out.stdout).to_ascii_lowercase();
            text.contains("sing-box")
        }
        Err(_) => false,
    }
}
