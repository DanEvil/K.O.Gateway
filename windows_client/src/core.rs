use crate::util::{self, HiddenWindow, Mode};
use std::fs::OpenOptions;
use std::process::{Child, Command, Stdio};

pub struct Core {
    child: Option<Child>,
}

impl Core {
    pub fn new() -> Self {
        Self { child: None }
    }

    pub fn running(&mut self) -> bool {
        if let Some(child) = self.child.as_mut() {
            match child.try_wait() {
                Ok(None) => true,
                _ => {
                    self.child = None;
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
        if mode == Mode::Tun && !util::is_elevated() {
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
            .stdout(Stdio::from(log.try_clone().map_err(|e| e.to_string())?))
            .stderr(Stdio::from(log));
        command.creation_no_window();
        let child = command.spawn().map_err(|e| format!("Ядро не запустилось: {e}"))?;
        self.child = Some(child);
        if mode == Mode::SystemProxy {
            crate::proxy::enable();
        }
        Ok(())
    }

    pub fn stop(&mut self) {
        self.stop_child();
        crate::proxy::disable();
    }

    fn stop_child(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl Drop for Core {
    fn drop(&mut self) {
        self.stop_child();
    }
}
