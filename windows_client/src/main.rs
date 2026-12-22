#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

mod core;
mod net;
mod profile;
mod proxy;
mod util;

use eframe::egui;
use qrcode::{Color, QrCode};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;
use std::time::{Duration, Instant};
use util::{Mode, Settings};

// Палитра сайта: тёмный синий фон, карточки со светлой обводкой,
// красная кнопка действия, зелёный «подключено», красный «ошибка».
const BG: egui::Color32 = egui::Color32::from_rgb(9, 13, 22);
const BG_SOFT: egui::Color32 = egui::Color32::from_rgb(13, 18, 32);
const CARD: egui::Color32 = egui::Color32::from_rgb(19, 26, 42);
const CARD_2: egui::Color32 = egui::Color32::from_rgb(24, 33, 54);
const ROW_ON: egui::Color32 = egui::Color32::from_rgb(32, 18, 26);
const BORDER: egui::Color32 = egui::Color32::from_rgb(35, 42, 57);
const BORDER_2: egui::Color32 = egui::Color32::from_rgb(52, 60, 78);
const TEXT: egui::Color32 = egui::Color32::from_rgb(245, 245, 247);
const TEXT_2: egui::Color32 = egui::Color32::from_rgb(207, 207, 214);
const HINT: egui::Color32 = egui::Color32::from_rgb(139, 139, 149);
const BTN: egui::Color32 = egui::Color32::from_rgb(224, 30, 43);
const BTN_HI: egui::Color32 = egui::Color32::from_rgb(255, 53, 66);
const BTN_LO: egui::Color32 = egui::Color32::from_rgb(179, 18, 29);
const LINK: egui::Color32 = egui::Color32::from_rgb(255, 77, 90);
const OK: egui::Color32 = egui::Color32::from_rgb(61, 220, 151);
const ERR: egui::Color32 = egui::Color32::from_rgb(255, 85, 99);
const WARN: egui::Color32 = egui::Color32::from_rgb(240, 180, 41);

enum Status {
    Off,
    Busy,
    On,
    Failed(String),
}

enum Msg {
    Progress(String),
    Fetched(Result<String, String>),
    PairStarted(Result<net::PairSession, String>),
    PairPolled(Result<net::PairState, String>),
    Elevated(bool),
    Update(Option<net::UpdateInfo>),
}

enum Action {
    Connect,
    Disconnect,
    Refresh,
    SaveLink,
    StartPair,
    CancelPair,
    OpenLog,
    OpenDir,
    Relaunch,
    Mode(Mode),
    OpenUpdate(String),
}

struct App {
    settings: Settings,
    link_input: String,
    status: Status,
    note: String,
    core: core::Core,
    raw: Option<String>,
    tx: Sender<Msg>,
    rx: Receiver<Msg>,
    elevated: bool,
    autostart: bool,
    pair: Option<net::PairSession>,
    pair_api: String,
    pair_note: String,
    show_pair: bool,
    polling: bool,
    last_poll: Instant,
    restart_at: Option<Instant>,
    pending_connect: bool,
    update: Option<net::UpdateInfo>,
}

impl App {
    fn new(cc: &eframe::CreationContext<'_>) -> Self {
        install_fonts(&cc.egui_ctx);
        apply_theme(&cc.egui_ctx);
        core::kill_stale_core();
        // Прошлая сессия могла закрыться аварийно: системный прокси помнит
        // мёртвый порт, пока приложение не подключится заново.
        proxy::disable();

        let mut settings = util::load_settings();
        // Сайт отдаёт подписку схемой kogateway://addsub?url=… — профиль
        // создаётся сразу, без копирования ключа руками.
        let from_link = util::link_from_args();
        if let Some(link) = from_link.clone() {
            settings.sub_url = link;
            util::save_settings(&settings);
        }
        util::register_uri_scheme();

        let (tx, rx) = channel();
        let elevated_tx = tx.clone();
        std::thread::spawn(move || {
            let _ = elevated_tx.send(Msg::Elevated(util::is_elevated()));
        });
        // Проверка обновления идёт в фоне: окно открывается сразу, сеть
        // может думать сколько угодно — плашка появится, когда ответит.
        let update_tx = tx.clone();
        std::thread::spawn(move || {
            let found = net::check_update(util::DEFAULT_API);
            let _ = update_tx.send(Msg::Update(found));
        });
        let autostart = util::autostart_enabled();
        // Перезапуск от админа продолжает работу: ссылка есть — сразу подключаемся.
        let elevated_restart = std::env::args().any(|arg| arg == "--elevated");
        let pending_connect =
            (from_link.is_some() || elevated_restart) && !settings.sub_url.trim().is_empty();
        Self {
            link_input: settings.sub_url.clone(),
            settings,
            status: Status::Off,
            note: "Вставьте ссылку подписки или подключите по QR".to_string(),
            core: core::Core::new(),
            raw: None,
            tx,
            rx,
            // Перезапуск через UAC помечен аргументом: до ответа PowerShell
            // окно уже знает, что работает с правами.
            elevated: elevated_restart,
            autostart,
            pair: None,
            pair_api: util::DEFAULT_API.to_string(),
            pair_note: String::new(),
            show_pair: false,
            polling: false,
            last_poll: Instant::now(),
            restart_at: None,
            pending_connect,
            update: None,
        }
    }

    fn api(&self) -> String {
        if self.settings.sub_url.trim().is_empty() {
            util::DEFAULT_API.to_string()
        } else {
            util::api_base(&self.settings.sub_url)
        }
    }

    fn persist(&self) {
        util::save_settings(&self.settings);
    }

    fn connect(&mut self) {
        if self.settings.sub_url.trim().is_empty() {
            self.status = Status::Failed("Сначала укажите ссылку подписки".to_string());
            return;
        }
        // TUN без прав администратора не поднимется: сразу просим UAC,
        // подключение продолжит новая копия с аргументом --elevated.
        if self.settings.mode.needs_admin() && !self.elevated {
            self.status = Status::Off;
            self.note = "Открываю запрос прав администратора…".to_string();
            self.restart_at = Some(Instant::now());
            util::relaunch_elevated();
            return;
        }
        self.status = Status::Busy;
        self.note = "Готовлю подключение…".to_string();
        let tx = self.tx.clone();
        let sub = self.settings.sub_url.clone();
        let cached = self.raw.clone();
        std::thread::spawn(move || {
            let mut raw = cached;
            if raw.is_none() {
                let _ = tx.send(Msg::Progress("Загружаю подписку…".to_string()));
                match net::fetch_subscription(&sub) {
                    Ok(body) => raw = Some(body),
                    Err(err) => {
                        let _ = tx.send(Msg::Fetched(Err(err)));
                        return;
                    }
                }
            }
            if !util::core_path().exists() {
                let progress_tx = tx.clone();
                let api = util::api_base(&sub);
                match net::download_core(&api, move |step| {
                    let _ = progress_tx.send(Msg::Progress(step.to_string()));
                }) {
                    Ok(version) => {
                        let _ = tx.send(Msg::Progress(format!("Ядро sing-box {version}")));
                    }
                    Err(err) => {
                        let _ = tx.send(Msg::Fetched(Err(err)));
                        return;
                    }
                }
            }
            let _ = tx.send(Msg::Fetched(Ok({
                if let Some(body) = raw.as_deref() {
                    // Пока поток свободен, кладём наборы правил на диск:
                    // ядро стартует без сетевых запросов.
                    profile::prefetch_rule_sets(body);
                }
                raw.unwrap_or_default()
            })));
        });
    }

    fn start_pairing(&mut self) {
        self.show_pair = true;
        self.pair = None;
        self.polling = false;
        self.pair_note = "Создаю код…".to_string();
        let api = self.api();
        self.pair_api = api.clone();
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            let _ = tx.send(Msg::PairStarted(net::pair_start(&api)));
        });
    }

    fn poll_pair(&mut self) {
        if !self.show_pair || self.polling {
            return;
        }
        let Some(session) = self.pair.clone() else {
            return;
        };
        if self.last_poll.elapsed() < Duration::from_secs(2) {
            return;
        }
        self.polling = true;
        self.last_poll = Instant::now();
        let tx = self.tx.clone();
        let api = self.pair_api.clone();
        std::thread::spawn(move || {
            let result = net::pair_status(&api, &session.id, &session.secret);
            let _ = tx.send(Msg::PairPolled(result));
        });
    }

    /// Переключение режима: TUN требует админа — приложение перезапускается,
    /// новая копия гасит это окно, на экране остаётся одна панель.
    fn choose_mode(&mut self, mode: Mode) {
        if mode == self.settings.mode {
            return;
        }
        self.settings.mode = mode;
        self.persist();
        self.raw = None;
        if mode.needs_admin() && !self.elevated {
            self.note = "Открываю запрос прав администратора…".to_string();
            self.restart_at = Some(Instant::now());
            util::relaunch_elevated();
            return;
        }
        if matches!(self.status, Status::On) {
            self.connect();
        }
    }

    fn drain(&mut self, ctx: &egui::Context) {
        while let Ok(msg) = self.rx.try_recv() {
            match msg {
                Msg::Progress(text) => self.note = text,
                Msg::Fetched(Ok(raw)) => {
                    self.raw = Some(raw.clone());
                    let prepared =
                        profile::prepare(&raw, self.settings.mode).and_then(|p| profile::write(&p));
                    match prepared.and_then(|()| self.core.start(self.settings.mode)) {
                        Ok(()) => {
                            self.status = Status::On;
                            self.note = if self.settings.mode.needs_admin() {
                                "Подключено: TUN, весь трафик ПК".to_string()
                            } else {
                                format!("Подключено через системный прокси {}", util::PROXY_ADDR)
                            };
                            self.restart_at = None;
                        }
                        Err(err) => {
                            self.note = err.clone();
                            self.status = Status::Failed(err);
                        }
                    }
                }
                Msg::Fetched(Err(err)) => {
                    self.note = err.clone();
                    self.status = Status::Failed(err);
                }
                Msg::PairStarted(Ok(session)) => {
                    self.pair = Some(session);
                    self.pair_note = "Сканируйте код на телефоне".to_string();
                    self.last_poll = Instant::now() - Duration::from_secs(5);
                }
                Msg::PairStarted(Err(err)) => {
                    self.pair_note = err;
                    self.show_pair = true;
                }
                Msg::PairPolled(Ok(net::PairState::Pending)) => self.polling = false,
                Msg::PairPolled(Ok(net::PairState::Ready { windows, .. })) => {
                    self.polling = false;
                    self.show_pair = false;
                    self.pair = None;
                    self.settings.sub_url = windows.clone();
                    self.link_input = windows;
                    self.raw = None;
                    self.persist();
                    self.connect();
                }
                Msg::PairPolled(Ok(net::PairState::Expired)) => {
                    self.polling = false;
                    self.pair = None;
                    self.pair_note = "Код истёк — создайте новый".to_string();
                }
                Msg::PairPolled(Err(err)) => {
                    self.polling = false;
                    if !err.is_empty() {
                        self.pair_note = err;
                    }
                }
                Msg::Elevated(value) => self.elevated = value,
                Msg::Update(found) => self.update = found,
            }
            ctx.request_repaint();
        }
    }

    fn handle(&mut self, action: Action) {
        match action {
            Action::Connect => self.connect(),
            Action::Disconnect => {
                self.core.stop();
                self.status = Status::Off;
                self.note = "Отключено".to_string();
            }
            Action::Refresh => {
                self.raw = None;
                self.connect();
            }
            Action::SaveLink => {
                self.settings.sub_url = self.link_input.trim().to_string();
                self.raw = None;
                self.persist();
                self.note = "Ссылка сохранена".to_string();
            }
            Action::StartPair => self.start_pairing(),
            Action::CancelPair => {
                self.show_pair = false;
                self.pair = None;
                self.polling = false;
            }
            Action::OpenLog => util::open_path(&util::log_path()),
            Action::OpenDir => util::open_path(&util::app_dir()),
            Action::Relaunch => {
                self.restart_at = Some(Instant::now());
                self.note = "Открываю запрос прав администратора…".to_string();
                util::relaunch_elevated();
            }
            Action::Mode(mode) => self.choose_mode(mode),
            Action::OpenUpdate(url) => {
                util::open_path(std::path::Path::new(&url));
                self.update = None;
            }
        }
    }

    fn status_face(&self) -> (&'static str, &'static str, egui::Color32) {
        match &self.status {
            Status::Off => ("Подключение выключено", "Трафик идёт напрямую", HINT),
            Status::Busy => ("Подключаюсь…", "Загружаю профиль и запускаю ядро", WARN),
            Status::On => ("Защищённое подключение", "Туннель K.O. Gateway активен", OK),
            Status::Failed(_) => (
                "Не удалось подключиться",
                "Проверьте подписку и журнал",
                ERR,
            ),
        }
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.drain(ctx);
        self.poll_pair();

        if self.pending_connect {
            self.pending_connect = false;
            self.connect();
        }
        if matches!(self.status, Status::On) && !self.core.running() {
            self.note = util::last_log_line()
                .unwrap_or_else(|| "Ядро остановилось — откройте журнал".to_string());
            self.status = Status::Failed("Ядро остановилось — откройте журнал".to_string());
        }
        if let Some(at) = self.restart_at {
            if at.elapsed() > Duration::from_secs(30) {
                self.restart_at = None;
                if self.settings.mode.needs_admin() && !self.elevated {
                    self.settings.mode = Mode::SystemProxy;
                    self.persist();
                }
                self.note = "Права администратора не выданы — режим остался прежним".to_string();
            }
        }

        let mut action: Option<Action> = None;

        egui::CentralPanel::default()
            .frame(egui::Frame::NONE.fill(BG))
            .show(ctx, |ui| {
                header(ui, &self.status);
                egui::ScrollArea::vertical()
                    .auto_shrink([false, false])
                    .show(ui, |ui| {
                        egui::Frame::NONE
                            .inner_margin(egui::Margin {
                                left: 14,
                                right: 14,
                                top: 14,
                                bottom: 14,
                            })
                            .show(ui, |ui| {
                                if let Some(info) = self.update.clone() {
                                    if update_banner(ui, &info.version) {
                                        action = Some(Action::OpenUpdate(info.url));
                                    }
                                    ui.add_space(6.0);
                                }
                                let body_action = self.body(ui);
                                if action.is_none() {
                                    action = body_action;
                                }
                                ui.add_space(4.0);
                                ui.vertical_centered(|ui| {
                                    ui.label(
                                        egui::RichText::new(format!(
                                            "K.O. Gateway {} · Windows",
                                            util::APP_VERSION
                                        ))
                                        .size(10.5)
                                        .color(HINT),
                                    );
                                });
                            });
                    });
            });

        if self.show_pair {
            let mut open = true;
            egui::Window::new("Подключение телефона и ТВ")
                .open(&mut open)
                .collapsible(false)
                .resizable(false)
                .anchor(egui::Align2::CENTER_CENTER, egui::vec2(0.0, 0.0))
                .show(ctx, |ui| {
                    ui.label(
                        egui::RichText::new("Откройте K.O. Gateway на телефоне → «QR-код».")
                            .color(TEXT_2),
                    );
                    ui.add_space(8.0);
                    match &self.pair {
                        Some(session) => qr(ui, &session.pair_url, 250.0),
                        None => {
                            ui.allocate_space(egui::vec2(250.0, 250.0));
                            ui.centered_and_justified(|ui| ui.spinner());
                        }
                    }
                    ui.add_space(8.0);
                    ui.label(egui::RichText::new(&self.pair_note).color(HINT));
                    ui.add_space(6.0);
                    ui.horizontal(|ui| {
                        if ghost(ui, "Новый код").clicked() {
                            action = Some(Action::StartPair);
                        }
                        if ghost(ui, "Закрыть").clicked() {
                            action = Some(Action::CancelPair);
                        }
                    });
                });
            if !open {
                action = Some(Action::CancelPair);
            }
        }

        if let Some(action) = action {
            self.handle(action);
            ctx.request_repaint();
        }
        ctx.request_repaint_after(Duration::from_millis(500));
    }
}

impl App {
    fn body(&mut self, ui: &mut egui::Ui) -> Option<Action> {
        let mut action: Option<Action> = None;

        // ── Состояние ────────────────────────────────────────────────
        card(ui, |ui| {
            section(ui, "СОСТОЯНИЕ");
            let (title, subtitle, color) = self.status_face();
            ui.label(font(title, 19.0, color));
            ui.add_space(2.0);
            ui.label(egui::RichText::new(subtitle).size(12.0).color(HINT));
            ui.add_space(14.0);

            let on = matches!(self.status, Status::On);
            let busy = matches!(self.status, Status::Busy);
            let label = if on {
                "Отключить"
            } else if busy {
                "Подключение…"
            } else {
                "Подключить"
            };
            let fill = if on {
                CARD_2
            } else if busy {
                BTN_LO
            } else {
                BTN
            };
            let stroke = if on {
                egui::Stroke::new(1.2_f32, BTN)
            } else {
                egui::Stroke::new(1.2_f32, BTN_HI)
            };
            let button = egui::Button::new(font(label, 16.0, egui::Color32::WHITE))
                .fill(fill)
                .stroke(stroke)
                .corner_radius(14);
            if ui
                .add_sized([ui.available_width(), 50.0], button)
                .on_hover_text(if on {
                    "Остановить туннель"
                } else {
                    "Подключиться"
                })
                .clicked()
                && !busy
            {
                action = Some(if on {
                    Action::Disconnect
                } else {
                    Action::Connect
                });
            }
            if let Status::Failed(err) = &self.status {
                ui.add_space(8.0);
                ui.label(egui::RichText::new(err).size(11.5).color(ERR));
            }
        });

        ui.add_space(10.0);

        // ── Режим ────────────────────────────────────────────────────
        card(ui, |ui| {
            section(ui, "РЕЖИМ РАБОТЫ");
            if mode_row(
                ui,
                "mode_proxy",
                self.settings.mode == Mode::SystemProxy,
                Mode::SystemProxy,
            ) {
                action = Some(Action::Mode(Mode::SystemProxy));
            }
            ui.add_space(8.0);
            if mode_row(ui, "mode_tun", self.settings.mode == Mode::Tun, Mode::Tun) {
                action = Some(Action::Mode(Mode::Tun));
            }
            if self.settings.mode.needs_admin() && !self.elevated {
                ui.add_space(10.0);
                ui.horizontal_wrapped(|ui| {
                    ui.label(
                        egui::RichText::new("Нужны права администратора.")
                            .size(11.5)
                            .color(WARN),
                    );
                    if ghost(ui, "Перезапустить").clicked() {
                        action = Some(Action::Relaunch);
                    }
                });
            }
        });

        ui.add_space(10.0);

        // ── Подписка ─────────────────────────────────────────────────
        card(ui, |ui| {
            section(ui, "ССЫЛКА ПОДПИСКИ");
            ui.add(
                egui::TextEdit::singleline(&mut self.link_input)
                    .hint_text("https://sub.ko-gateway.ru/s/…")
                    .desired_width(f32::INFINITY)
                    .margin(egui::Margin::symmetric(12, 10))
                    .background_color(egui::Color32::from_rgb(10, 14, 24))
                    .text_color(TEXT)
                    .font(egui::FontId::proportional(12.5)),
            );
            ui.add_space(10.0);
            ui.horizontal(|ui| {
                if ghost(ui, "Сохранить").clicked() {
                    action = Some(Action::SaveLink);
                }
                if ghost(ui, "Обновить").clicked() {
                    action = Some(Action::Refresh);
                }
            });
        });

        ui.add_space(10.0);

        // ── QR ───────────────────────────────────────────────────────
        card(ui, |ui| {
            section(ui, "ПОДКЛЮЧЕНИЕ С ТЕЛЕФОНА");
            ui.label(
                egui::RichText::new(
                    "Откройте кабинет на телефоне, нажмите «QR-код» и покажите его этому окну — ссылка придёт сама.",
                )
                .size(12.0)
                .color(TEXT_2),
            );
            ui.add_space(12.0);
            if ghost(ui, "Показать QR-код").clicked() {
                action = Some(Action::StartPair);
            }
        });

        ui.add_space(10.0);

        // ── Служебное ────────────────────────────────────────────────
        card(ui, |ui| {
            let mut changed = false;
            ui.horizontal(|ui| {
                if ui
                    .link(egui::RichText::new("Журнал").size(12.0).color(LINK))
                    .clicked()
                {
                    action = Some(Action::OpenLog);
                }
                if ui
                    .link(egui::RichText::new("Папка").size(12.0).color(LINK))
                    .clicked()
                {
                    action = Some(Action::OpenDir);
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let (text, color) = if util::core_path().exists() {
                        ("ядро готово", OK)
                    } else {
                        ("ядро не скачано", HINT)
                    };
                    ui.label(egui::RichText::new(text).size(11.0).color(color));
                });
            });
            ui.add_space(8.0);
            if ui
                .checkbox(&mut self.autostart, "Запускать вместе с Windows")
                .changed()
            {
                changed = true;
            }
            if changed {
                util::set_autostart(self.autostart);
            }
            ui.add_space(6.0);
            ui.label(egui::RichText::new(&self.note).size(11.0).color(HINT));
        });

        action
    }
}

fn card<R>(ui: &mut egui::Ui, add: impl FnOnce(&mut egui::Ui) -> R) -> R {
    let frame = egui::Frame::NONE
        .fill(CARD)
        .stroke(egui::Stroke::new(1.0_f32, BORDER))
        .corner_radius(18)
        .inner_margin(egui::Margin::symmetric(16, 14));
    frame.show(ui, add).inner
}

fn section(ui: &mut egui::Ui, text: &str) {
    ui.label(egui::RichText::new(text).size(10.0).color(HINT));
    ui.add_space(6.0);
}

/// Плашка «вышла новая версия»: одна строка с кнопкой, пока обновление не
/// нажали. Возвращает true, когда пользователь просит открыть страницу загрузки.
fn update_banner(ui: &mut egui::Ui, version: &str) -> bool {
    let frame = egui::Frame::NONE
        .fill(CARD_2)
        .stroke(egui::Stroke::new(1.0_f32, WARN))
        .corner_radius(14)
        .inner_margin(egui::Margin::symmetric(14, 10));
    let mut clicked = false;
    frame.show(ui, |ui| {
        ui.horizontal(|ui| {
            ui.label(
                egui::RichText::new(format!("Вышла версия {version}"))
                    .size(12.5)
                    .color(TEXT),
            );
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui
                    .add(
                        egui::Button::new(
                            egui::RichText::new("Скачать").size(12.5).color(TEXT),
                        )
                        .fill(BTN)
                        .corner_radius(10),
                    )
                    .clicked()
                {
                    clicked = true;
                }
            });
        });
    });
    clicked
}

fn mode_row(ui: &mut egui::Ui, id: &str, selected: bool, mode: Mode) -> bool {
    let frame = egui::Frame::NONE
        .fill(if selected { ROW_ON } else { CARD_2 })
        .stroke(egui::Stroke::new(
            1.0_f32,
            if selected { BTN } else { BORDER },
        ))
        .corner_radius(14)
        .inner_margin(egui::Margin::symmetric(14, 12));
    let inner = frame.show(ui, |ui| {
        ui.horizontal(|ui| {
            let (rect, _) = ui.allocate_exact_size(egui::vec2(18.0, 18.0), egui::Sense::hover());
            let center = rect.center();
            ui.painter().circle_stroke(
                center,
                8.0,
                egui::Stroke::new(1.6_f32, if selected { BTN_HI } else { HINT }),
            );
            if selected {
                ui.painter().circle_filled(center, 4.4, BTN_HI);
            }
            ui.add_space(6.0);
            ui.vertical(|ui| {
                ui.label(font(
                    mode.title(),
                    14.0,
                    if selected { TEXT } else { TEXT_2 },
                ));
                ui.add_space(2.0);
                ui.label(egui::RichText::new(mode.hint()).size(11.0).color(HINT));
            });
        });
    });
    let response = ui.interact(inner.response.rect, egui::Id::new(id), egui::Sense::click());
    if response.hovered() {
        ui.ctx().set_cursor_icon(egui::CursorIcon::PointingHand);
    }
    response.clicked()
}

fn ghost(ui: &mut egui::Ui, text: &str) -> egui::Response {
    let button = egui::Button::new(egui::RichText::new(text).size(12.5).color(TEXT))
        .fill(CARD_2)
        .stroke(egui::Stroke::new(1.0_f32, BORDER_2))
        .corner_radius(10)
        .min_size(egui::vec2(0.0, 32.0));
    ui.add(button)
}

fn font(text: &str, size: f32, color: egui::Color32) -> egui::RichText {
    egui::RichText::new(text)
        .size(size)
        .color(color)
        .font(egui::FontId::new(
            size,
            egui::FontFamily::Name(Arc::from(SEMIBOLD)),
        ))
}

const SEMIBOLD: &str = "semibold";

fn header(ui: &mut egui::Ui, status: &Status) {
    let width = ui.available_width();
    let (rect, _) = ui.allocate_exact_size(egui::vec2(width, 60.0), egui::Sense::hover());
    let painter = ui.painter_at(rect);
    painter.rect_filled(rect, 0.0, BG_SOFT);
    painter.rect_filled(
        egui::Rect::from_min_size(
            rect.left_bottom() - egui::vec2(0.0, 1.0),
            egui::vec2(width, 1.0),
        ),
        0.0,
        BORDER,
    );

    // Знак: красный квадрат с «K» — тот же, что в шапке сайта.
    let logo = egui::Rect::from_min_size(
        rect.min + egui::vec2(16.0, (60.0 - 30.0) / 2.0),
        egui::vec2(30.0, 30.0),
    );
    painter.rect_filled(logo, 9.0, BTN);
    painter.text(
        logo.center(),
        egui::Align2::CENTER_CENTER,
        "K",
        egui::FontId::new(17.0, egui::FontFamily::Name(Arc::from(SEMIBOLD))),
        egui::Color32::WHITE,
    );

    painter.text(
        egui::pos2(logo.max.x + 10.0, rect.center().y - 8.0),
        egui::Align2::LEFT_CENTER,
        "K.O. GATEWAY",
        egui::FontId::new(14.5, egui::FontFamily::Name(Arc::from(SEMIBOLD))),
        TEXT,
    );
    painter.text(
        egui::pos2(logo.max.x + 10.0, rect.center().y + 9.0),
        egui::Align2::LEFT_CENTER,
        "VPN для Windows",
        egui::FontId::proportional(10.5),
        HINT,
    );

    let (label, color) = match status {
        Status::Off => ("выключено", HINT),
        Status::Busy => ("подключение", WARN),
        Status::On => ("подключено", OK),
        Status::Failed(_) => ("ошибка", ERR),
    };
    let galley = painter.layout_no_wrap(
        label.to_owned(),
        egui::FontId::new(11.0, egui::FontFamily::Name(Arc::from(SEMIBOLD))),
        color,
    );
    let pad = egui::vec2(10.0, 5.0);
    let pill = egui::Rect::from_min_size(
        egui::pos2(
            rect.max.x - 16.0 - galley.size().x - pad.x * 2.0,
            rect.center().y - galley.size().y / 2.0 - pad.y,
        ),
        galley.size() + pad * 2.0,
    );
    painter.rect_filled(
        pill,
        10.0,
        egui::Color32::from_rgba_unmultiplied(color.r(), color.g(), color.b(), 26),
    );
    painter.rect_stroke(
        pill,
        10.0,
        egui::Stroke::new(
            1.0_f32,
            egui::Color32::from_rgba_unmultiplied(color.r(), color.g(), color.b(), 70),
        ),
        egui::StrokeKind::Inside,
    );
    painter.galley(
        egui::pos2(
            pill.center().x - galley.size().x / 2.0,
            pill.center().y - galley.size().y / 2.0,
        ),
        galley,
        color,
    );
}

fn install_fonts(ctx: &egui::Context) {
    let mut fonts = egui::FontDefinitions::default();
    let regular = r"C:\Windows\Fonts\segoeui.ttf";
    let semibold = r"C:\Windows\Fonts\seguisb.ttf";
    if let Ok(bytes) = std::fs::read(regular) {
        fonts.font_data.insert(
            "segui".to_owned(),
            Arc::new(egui::FontData::from_owned(bytes)),
        );
        fonts
            .families
            .entry(egui::FontFamily::Proportional)
            .or_default()
            .insert(0, "segui".to_owned());
    }
    if let Ok(bytes) = std::fs::read(semibold) {
        fonts.font_data.insert(
            SEMIBOLD.to_owned(),
            Arc::new(egui::FontData::from_owned(bytes)),
        );
        fonts.families.insert(
            egui::FontFamily::Name(Arc::from(SEMIBOLD)),
            vec![SEMIBOLD.to_owned()],
        );
    } else {
        // Без Segoe UI SemiBold акцентные строки берут первый шрифт пропорционального
        // семейства: несвязанное семейство egui не рисует.
        let fallback = fonts
            .families
            .get(&egui::FontFamily::Proportional)
            .and_then(|list| list.first().cloned());
        if let Some(name) = fallback {
            fonts
                .families
                .insert(egui::FontFamily::Name(Arc::from(SEMIBOLD)), vec![name]);
        }
    }
    ctx.set_fonts(fonts);
}

fn apply_theme(ctx: &egui::Context) {
    let mut visuals = egui::Visuals::dark();
    visuals.panel_fill = BG;
    visuals.window_fill = CARD;
    visuals.extreme_bg_color = egui::Color32::from_rgb(10, 14, 24);
    visuals.faint_bg_color = CARD_2;
    visuals.override_text_color = Some(TEXT);
    visuals.hyperlink_color = LINK;
    visuals.selection.bg_fill = BTN;
    visuals.selection.stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);
    visuals.window_stroke = egui::Stroke::new(1.0_f32, BORDER);
    visuals.window_corner_radius = egui::CornerRadius::same(16);

    visuals.widgets.noninteractive.bg_fill = CARD;
    visuals.widgets.noninteractive.weak_bg_fill = CARD;
    visuals.widgets.noninteractive.bg_stroke = egui::Stroke::new(1.0_f32, BORDER);
    visuals.widgets.noninteractive.fg_stroke = egui::Stroke::new(1.0_f32, TEXT_2);

    visuals.widgets.inactive.weak_bg_fill = CARD_2;
    visuals.widgets.inactive.bg_fill = CARD_2;
    visuals.widgets.inactive.bg_stroke = egui::Stroke::new(1.0_f32, BORDER);
    visuals.widgets.inactive.fg_stroke = egui::Stroke::new(1.0_f32, TEXT);

    visuals.widgets.hovered.weak_bg_fill = egui::Color32::from_rgb(46, 24, 32);
    visuals.widgets.hovered.bg_fill = egui::Color32::from_rgb(52, 26, 34);
    visuals.widgets.hovered.bg_stroke = egui::Stroke::new(1.0_f32, BTN);
    visuals.widgets.hovered.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);

    visuals.widgets.active.weak_bg_fill = BTN_LO;
    visuals.widgets.active.bg_fill = BTN;
    visuals.widgets.active.bg_stroke = egui::Stroke::new(1.0_f32, BTN_HI);
    visuals.widgets.active.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);

    visuals.widgets.open.weak_bg_fill = BTN_LO;
    visuals.widgets.open.bg_fill = CARD_2;
    visuals.widgets.open.bg_stroke = egui::Stroke::new(1.0_f32, BTN);
    visuals.widgets.open.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);

    ctx.set_visuals(visuals);

    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = egui::vec2(8.0, 8.0);
    style.spacing.button_padding = egui::vec2(12.0, 7.0);
    style.spacing.interact_size = egui::vec2(32.0, 28.0);
    style.visuals.widgets.inactive.corner_radius = egui::CornerRadius::same(10);
    style.visuals.widgets.hovered.corner_radius = egui::CornerRadius::same(10);
    style.visuals.widgets.active.corner_radius = egui::CornerRadius::same(10);
    style.visuals.widgets.noninteractive.corner_radius = egui::CornerRadius::same(10);
    ctx.set_style(style);
}

fn qr(ui: &mut egui::Ui, text: &str, side: f32) {
    let Ok(code) = QrCode::new(text.as_bytes()) else {
        ui.colored_label(ERR, "QR не построен");
        return;
    };
    let colors = code.to_colors();
    let width = code.width();
    let (rect, _) = ui.allocate_exact_size(egui::vec2(side, side), egui::Sense::hover());
    let painter = ui.painter();
    painter.rect_filled(rect, 10.0, egui::Color32::WHITE);
    let cell = side / width as f32;
    for y in 0..width {
        for x in 0..width {
            if colors[y * width + x] == Color::Dark {
                let min = egui::pos2(rect.min.x + x as f32 * cell, rect.min.y + y as f32 * cell);
                painter.rect_filled(
                    egui::Rect::from_min_size(min, egui::vec2(cell, cell)),
                    0.0,
                    egui::Color32::BLACK,
                );
            }
        }
    }
}

fn main() -> eframe::Result {
    util::install_panic_hook();
    // Одна панель на пользователя: новая копия гасит прежнее окно.
    util::close_running_instances();
    // DPI и группа панели задач — до создания окна.
    util::init_process();

    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([460.0, 700.0])
            .with_min_inner_size([400.0, 560.0])
            .with_title(util::APP_TITLE),
        ..Default::default()
    };
    let result = eframe::run_native(
        util::APP_TITLE,
        options,
        Box::new(|cc| Ok(Box::new(App::new(cc)))),
    );
    if let Err(err) = &result {
        util::message_box(&format!("K.O. Gateway не запустился: {err}"));
    }
    result
}
