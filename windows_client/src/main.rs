mod core;
mod net;
mod profile;
mod proxy;
mod util;

use eframe::egui;
use qrcode::{Color, QrCode};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::time::{Duration, Instant};
use util::{Mode, Settings};

// Красно-чёрная палитра: чёрные поверхности с тёплым красным подтоном,
// красный акцент на заголовке, главной кнопке, выборе и активных виджетах.
const ACCENT: egui::Color32 = egui::Color32::from_rgb(229, 30, 48);
const ACCENT_DEEP: egui::Color32 = egui::Color32::from_rgb(122, 14, 25);
const ACCENT_SOFT: egui::Color32 = egui::Color32::from_rgb(255, 107, 120);
const SURFACE: egui::Color32 = egui::Color32::from_rgb(23, 13, 15);
const SURFACE_HI: egui::Color32 = egui::Color32::from_rgb(38, 19, 22);
const BG: egui::Color32 = egui::Color32::from_rgb(11, 7, 8);
const LINE: egui::Color32 = egui::Color32::from_rgb(84, 26, 33);
const TEXT: egui::Color32 = egui::Color32::from_rgb(244, 238, 239);
const OK: egui::Color32 = egui::Color32::from_rgb(88, 201, 132);
const WARN: egui::Color32 = egui::Color32::from_rgb(232, 176, 84);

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
}

impl App {
    fn new(_cc: &eframe::CreationContext<'_>) -> Self {
        apply_theme(&_cc.egui_ctx);
        let mut settings = util::load_settings();
        // Сайт отдаёт подписку схемой kogateway://addsub?url=… — профиль
        // создаётся сразу, без копирования ключа руками.
        if let Some(link) = util::link_from_args() {
            settings.sub_url = link;
            util::save_settings(&settings);
        }
        util::register_uri_scheme();
        let (tx, rx) = channel();
        let elevated_tx = tx.clone();
        std::thread::spawn(move || {
            let _ = elevated_tx.send(Msg::Elevated(util::is_elevated()));
        });
        let autostart = util::autostart_enabled();
        Self {
            link_input: settings.sub_url.clone(),
            settings,
            status: Status::Off,
            note: "Вставьте ссылку подписки или подключите по QR".to_string(),
            core: core::Core::new(),
            raw: None,
            tx,
            rx,
            elevated: false,
            autostart,
            pair: None,
            pair_api: util::DEFAULT_API.to_string(),
            pair_note: String::new(),
            show_pair: false,
            polling: false,
            last_poll: Instant::now(),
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
                match net::download_core(move |step| {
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
            let _ = tx.send(Msg::Fetched(Ok(raw.unwrap_or_default())));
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

    fn drain(&mut self, ctx: &egui::Context) {
        while let Ok(msg) = self.rx.try_recv() {
            match msg {
                Msg::Progress(text) => self.note = text,
                Msg::Fetched(Ok(raw)) => {
                    self.raw = Some(raw.clone());
                    let prepared = profile::prepare(&raw, self.settings.mode).and_then(|p| profile::write(&p));
                    match prepared.and_then(|()| self.core.start(self.settings.mode)) {
                        Ok(()) => {
                            self.status = Status::On;
                            self.note = if self.settings.mode == Mode::Tun {
                                "Подключено (TUN)".to_string()
                            } else {
                                "Подключено через системный прокси".to_string()
                            };
                        }
                        Err(err) => self.status = Status::Failed(err),
                    }
                }
                Msg::Fetched(Err(err)) => self.status = Status::Failed(err),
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
                let link = self.link_input.trim().to_string();
                self.settings.sub_url = link;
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
            Action::Relaunch => util::relaunch_elevated(),
        }
    }
}

impl eframe::App for App {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.drain(ctx);
        self.poll_pair();
        if matches!(self.status, Status::On) && !self.core.running() {
            self.status = Status::Failed("Ядро остановилось — откройте лог".to_string());
        }

        let mut action: Option<Action> = None;

        egui::CentralPanel::default().show(ctx, |ui| {
            // Красная шапка: тёмно-красная плашка на всю ширину.
            let band = egui::Rect::from_min_size(
                ui.cursor().min,
                egui::vec2(ui.available_width(), 52.0),
            );
            ui.painter().rect_filled(band, 0.0, ACCENT_DEEP);
            ui.painter()
                .rect_filled(egui::Rect::from_min_size(band.min, egui::vec2(band.width(), 2.0)), 0.0, ACCENT);
            ui.add_space(8.0);
            ui.horizontal(|ui| {
                ui.add_space(6.0);
                ui.label(egui::RichText::new("K.O. GATEWAY").color(egui::Color32::WHITE).size(21.0).strong());
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let (text, color) = match &self.status {
                        Status::Off => ("отключено", WARN),
                        Status::Busy => ("подключение…", WARN),
                        Status::On => ("подключено", OK),
                        Status::Failed(_) => ("ошибка", ACCENT_SOFT),
                    };
                    ui.colored_label(color, egui::RichText::new(text).strong());
                    ui.add_space(6.0);
                });
            });
            ui.add_space(16.0);

            let on = matches!(self.status, Status::On);
            let busy = matches!(self.status, Status::Busy);
            let label = if on { "Отключить" } else { "Подключить" };
            let button = egui::Button::new(egui::RichText::new(label).size(20.0).strong().color(egui::Color32::WHITE))
                .fill(if on { egui::Color32::from_rgb(42, 18, 24) } else { ACCENT })
                .stroke(egui::Stroke::new(1.5_f32, ACCENT))
                .min_size(egui::vec2(ui.available_width(), 54.0));
            if ui.add_enabled(!busy, button).clicked() {
                action = Some(if on { Action::Disconnect } else { Action::Connect });
            }

            ui.add_space(10.0);
            let mut mode = self.settings.mode;
            ui.radio_value(&mut mode, Mode::SystemProxy, "Системный прокси (без администратора)");
            ui.radio_value(&mut mode, Mode::Tun, "TUN — весь трафик (нужен администратор)");
            if mode != self.settings.mode {
                self.settings.mode = mode;
                self.persist();
                if on {
                    action = Some(Action::Refresh);
                }
            }
            if self.settings.mode == Mode::Tun && !self.elevated {
                ui.horizontal(|ui| {
                    ui.colored_label(WARN, "Нет прав администратора.");
                    if ui.button("Перезапустить от админа").clicked() {
                        action = Some(Action::Relaunch);
                    }
                });
            }

            ui.add_space(4.0);
            ui.separator();
            ui.add_space(4.0);
            ui.label(egui::RichText::new("Ссылка подписки").color(ACCENT_SOFT).strong());
            ui.add(
                egui::TextEdit::singleline(&mut self.link_input)
                    .hint_text("https://sub.ko-gateway.ru/s/…")
                    .desired_width(f32::INFINITY),
            );
            ui.horizontal(|ui| {
                if ui.button("Сохранить").clicked() {
                    action = Some(Action::SaveLink);
                }
                if ui.button("Обновить подписку").clicked() {
                    action = Some(Action::Refresh);
                }
            });

            ui.add_space(8.0);
            let pair_button = egui::Button::new(
                egui::RichText::new("Подключить по QR с телефона")
                    .color(egui::Color32::WHITE)
                    .strong(),
            )
            .fill(SURFACE_HI)
            .stroke(egui::Stroke::new(1.5_f32, ACCENT));
            if ui
                .add_sized([ui.available_width(), 44.0], pair_button)
                .clicked()
            {
                action = Some(Action::StartPair);
            }

            ui.add_space(8.0);
            ui.separator();
            ui.add_space(4.0);
            ui.label(egui::RichText::new(&self.note).color(TEXT));
            ui.horizontal(|ui| {
                if ui.link("Лог").clicked() {
                    action = Some(Action::OpenLog);
                }
                if ui.link("Папка").clicked() {
                    action = Some(Action::OpenDir);
                }
                if ui.checkbox(&mut self.autostart, "Автозапуск").changed() {
                    util::set_autostart(self.autostart);
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let core = if util::core_path().exists() { "ядро готово" } else { "ядро не скачано" };
                    ui.weak(core);
                });
            });
        });

        if self.show_pair {
            let mut open = true;
            egui::Window::new("Подключение телевизора и ПК")
                .open(&mut open)
                .collapsible(false)
                .resizable(false)
                .anchor(egui::Align2::CENTER_CENTER, egui::vec2(0.0, 0.0))
                .show(ctx, |ui| {
                    ui.label("Откройте K.O. Gateway на телефоне → «QR-код».");
                    ui.add_space(6.0);
                    match &self.pair {
                        Some(session) => qr(ui, &session.pair_url, 260.0),
                        None => {
                            ui.allocate_space(egui::vec2(260.0, 260.0));
                            ui.centered_and_justified(|ui| ui.spinner());
                        }
                    }
                    ui.add_space(6.0);
                    ui.label(&self.pair_note);
                    ui.horizontal(|ui| {
                        if ui.button("Новый код").clicked() {
                            action = Some(Action::StartPair);
                        }
                        if ui.button("Закрыть").clicked() {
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
    }
}

fn apply_theme(ctx: &egui::Context) {
    let mut visuals = egui::Visuals::dark();
    visuals.panel_fill = BG;
    visuals.window_fill = SURFACE;
    visuals.extreme_bg_color = egui::Color32::from_rgb(6, 4, 5);
    visuals.faint_bg_color = SURFACE_HI;
    visuals.override_text_color = Some(TEXT);
    visuals.hyperlink_color = ACCENT_SOFT;
    visuals.selection.bg_fill = ACCENT;
    visuals.selection.stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);
    visuals.window_stroke = egui::Stroke::new(1.0_f32, LINE);
    visuals.window_corner_radius = egui::CornerRadius::same(8);

    visuals.widgets.noninteractive.bg_fill = SURFACE;
    visuals.widgets.noninteractive.weak_bg_fill = SURFACE;
    visuals.widgets.noninteractive.bg_stroke = egui::Stroke::new(1.0_f32, LINE);
    visuals.widgets.noninteractive.fg_stroke = egui::Stroke::new(1.0_f32, TEXT);

    visuals.widgets.inactive.weak_bg_fill = SURFACE_HI;
    visuals.widgets.inactive.bg_fill = SURFACE_HI;
    visuals.widgets.inactive.bg_stroke = egui::Stroke::new(1.0_f32, LINE);
    visuals.widgets.inactive.fg_stroke = egui::Stroke::new(1.0_f32, TEXT);

    visuals.widgets.hovered.weak_bg_fill = egui::Color32::from_rgb(64, 20, 26);
    visuals.widgets.hovered.bg_fill = egui::Color32::from_rgb(74, 22, 29);
    visuals.widgets.hovered.bg_stroke = egui::Stroke::new(1.0_f32, ACCENT);
    visuals.widgets.hovered.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);

    visuals.widgets.active.weak_bg_fill = ACCENT_DEEP;
    visuals.widgets.active.bg_fill = ACCENT;
    visuals.widgets.active.bg_stroke = egui::Stroke::new(1.0_f32, ACCENT_SOFT);
    visuals.widgets.active.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);

    visuals.widgets.open.weak_bg_fill = ACCENT_DEEP;
    visuals.widgets.open.bg_fill = SURFACE_HI;
    visuals.widgets.open.bg_stroke = egui::Stroke::new(1.0_f32, ACCENT);
    visuals.widgets.open.fg_stroke = egui::Stroke::new(1.0_f32, egui::Color32::WHITE);

    ctx.set_visuals(visuals);

    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = egui::vec2(8.0, 8.0);
    style.spacing.button_padding = egui::vec2(12.0, 7.0);
    style.visuals.widgets.inactive.corner_radius = egui::CornerRadius::same(6);
    style.visuals.widgets.hovered.corner_radius = egui::CornerRadius::same(6);
    style.visuals.widgets.active.corner_radius = egui::CornerRadius::same(6);
    ctx.set_style(style);
}

fn qr(ui: &mut egui::Ui, text: &str, side: f32) {
    let Ok(code) = QrCode::new(text.as_bytes()) else {
        ui.colored_label(ACCENT, "QR не построен");
        return;
    };
    let colors = code.to_colors();
    let width = code.width();
    let (rect, _) = ui.allocate_exact_size(egui::vec2(side, side), egui::Sense::hover());
    let painter = ui.painter();
    painter.rect_filled(rect, 6.0, egui::Color32::WHITE);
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
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([440.0, 640.0])
            .with_min_inner_size([400.0, 560.0])
            .with_title("K.O. Gateway"),
        ..Default::default()
    };
    eframe::run_native(
        "K.O. Gateway",
        options,
        Box::new(|cc| Ok(Box::new(App::new(cc)))),
    )
}
