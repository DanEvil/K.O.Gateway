/* K.O. Gateway — SPA: облегчённый Mini App внутри Telegram + полноценный веб-кабинет на сайте */
(function () {
  'use strict';

  const app = document.getElementById('app');
  const toastEl = document.getElementById('toast');

  let tg = window.Telegram && window.Telegram.WebApp;
  if (tg) { tg.ready(); tg.expand(); }

  let wsToken = sessionStorage.getItem('ksid') || '';
  let authed = !!wsToken;
  let tgToken = sessionStorage.getItem('wdtt_token') || '';
  let me = null;
  let plansData = null;
  let view = 'home';

  /* ---------- утилиты ---------- */
  function toast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => toastEl.classList.remove('show'), 2500);
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtDate(ts) {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });
  }

  function fmtBytes(n) {
    if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(1) + ' ГБ';
    if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + ' МБ';
    if (n >= 1024) return (n / 1024).toFixed(1) + ' КБ';
    return n + ' Б';
  }

  function daysLeft(exp) {
    const d = Math.ceil((exp - Date.now() / 1000) / 86400);
    if (d <= 0) return 'истекла';
    if (d === 1) return '1 день';
    if (d < 5) return d + ' дня';
    return d + ' дней';
  }

  function copy(text) {
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => toast('Скопировано ✅'));
    else toast(text);
    if (tg) tg.HapticFeedback.notificationOccurred('success');
  }

  /* ---------- определение платформы ---------- */
  function isTelegramWebApp() {
    return !!(tg && tg.initData);
  }

  function tgPlatform() {
    try { return (tg && tg.platform) || ''; } catch (_) { return ''; }
  }

  function isIOS() {
    return tgPlatform() === 'ios';
  }

  function isWindowsClient() {
    const ua = (typeof navigator !== 'undefined' && navigator.userAgent) || '';
    return /Windows NT|Win64|WOW64/i.test(ua);
  }

  /* Платформа по Telegram + User-Agent: кабинет открывают и на телефоне,
     и в Telegram Desktop на ПК, и в обычном браузере. */
  function detectPlatform() {
    const ua = (typeof navigator !== 'undefined' && navigator.userAgent) || '';
    const plat = tgPlatform();
    const touch = typeof navigator !== 'undefined' && (navigator.maxTouchPoints || 0) > 1;
    // iPadOS в режиме «как на компьютере» шлёт Macintosh без Mobile:
    // отличаем его по тач-поинтам, иначе кабинет предложит macOS без Happ.
    const ipadDesktop = /Macintosh|Mac OS X/i.test(ua) && touch;
    if (plat === 'ios' || ipadDesktop || /iPhone|iPad|iPod/i.test(ua)) return 'ios';
    if (plat === 'android' || /Android/i.test(ua)) return 'android';
    if (plat === 'tdesktop' || plat === 'macos' || plat === 'web' || plat === 'webk') {
      return isWindowsClient() ? 'windows' : 'other';
    }
    if (/Windows NT|Win64|WOW64/i.test(ua)) return 'windows';
    if (/Macintosh|Mac OS X/i.test(ua)) return 'macos';
    return 'other';
  }

  /* ---------- API ---------- */
  async function api(path, opts = {}) {
    const headers = { 'Content-Type': 'application/json' };
    if (wsToken) headers['Authorization'] = 'Bearer ' + wsToken;
    const r = await fetch(path, { ...opts, headers: { ...headers, ...(opts.headers || {}) } });
    // 401 на самих формах входа — это неверный пароль, а не истёкшая сессия:
    // показываем текст сервера, иначе пользователь видит «session expired».
    const isAuthCall = path.startsWith('/api/v1/auth/');
    if (r.status === 401 && !isAuthCall) {
      authed = false;
      wsToken = '';
      sessionStorage.removeItem('ksid');
      go('login');
      throw new Error('session expired');
    }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status));
    return data;
  }

  async function apiTg(path, opts = {}) {
    const headers = { 'Content-Type': 'application/json' };
    if (tgToken) headers['Authorization'] = 'Bearer ' + tgToken;
    const r = await fetch(path, { ...opts, headers: { ...headers, ...(opts.headers || {}) } });
    if (r.status === 401) {
      tgToken = '';
      sessionStorage.removeItem('wdtt_token');
      throw new Error('tg session expired');
    }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status));
    return data;
  }

  /* ---------- навигация ---------- */
  function go(viewName, data) {
    view = viewName;
    render();
  }

  function scrollTop() {
    if (app) app.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function headHtml(title, sub) {
    const brand = window.__brand || 'K.O. Gateway';
    const first = (brand.trim().split(/\s+/)[0] || brand);
    const mark = /[.·:—-]/.test(first) ? first.slice(0, 4).toUpperCase() : brand.split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase();
    return `<div class="header"><div class="brand-mark">${esc(mark)}</div><div><div>${esc(title)}</div><small>${esc(sub || brand)}</small></div></div>`;
  }

  function skeletonHtml() {
    return `<div class="view-enter">${headHtml('Загрузка…', '')}
      <div class="card"><div class="skeleton sk-title"></div><div class="skeleton sk-line"></div><div class="skeleton sk-line" style="width:70%"></div></div>
      <div class="card"><div class="skeleton sk-line"></div><div class="skeleton sk-line" style="width:60%"></div></div></div>`;
  }

  /* ---------- вход / регистрация ---------- */
  function authFormsHtml() {
    return `
        <div id="login-form" style="display:none">
          <form id="form-login">
            <label>Email</label>
            <input type="email" id="le-mail" placeholder="you@example.com" autocomplete="username" required>
            <label>Пароль</label>
            <input type="password" id="le-pass" placeholder="Минимум 6 символов" autocomplete="current-password" required>
            <button class="btn" type="submit">Войти</button>
            <p class="note">Ещё нет аккаунта? <a class="link" onclick="showRegisterForm()">Зарегистрироваться</a></p>
            <div class="err" id="le-err"></div>
          </form>
        </div>
        <div id="register-form" style="display:none">
          <form id="form-register">
            <label>Email</label>
            <input type="email" id="re-email" placeholder="you@example.com" autocomplete="username" required>
            <label>Пароль</label>
            <input type="password" id="re-pass" placeholder="Минимум 6 символов" autocomplete="new-password" required>
            <label>Повтор пароля</label>
            <input type="password" id="re-pass2" placeholder="Ещё раз пароль" autocomplete="new-password" required>
            <label>Промокод / Реферальный код</label>
            <input type="text" id="re-ref" placeholder="по желанию">
            <button class="btn" type="submit">Создать аккаунт</button>
            <p class="note">Уже есть аккаунт? <a class="link" onclick="showLoginForm()">Войти</a></p>
            <div class="err" id="re-err"></div>
          </form>
        </div>`;
  }

  function loginHtml() {
    return headHtml('K.O. Gateway', 'Быстрый VPN на WDTT и CDN XHTTP') +
      `<div class="card guest-hero" style="max-width:460px;margin:0 auto">
        <div class="hero-title">Личный кабинет</div>
        <p class="hero-sub">Войдите в аккаунт или создайте новый — подписка, ключи и оплата в одном месте.</p>
        <div class="auth-choice" id="auth-choice">
          <button class="btn" onclick="showLoginForm()">Войти</button>
          <button class="btn secondary" onclick="showRegisterForm()">Зарегистрироваться</button>
        </div>
        ${authFormsHtml()}
      </div>` +
      `<div class="card" style="max-width:460px;margin:14px auto 0">
        <h3>📲 Приложение</h3>
        <div class="app-grid">
          <a class="app-card" href="/download/apk" download>
            <span class="app-ico">🤖</span><span>Android</span><span class="app-sub">K.O. Gateway (.apk, ARM64)</span>
          </a>
          <a class="app-card" href="/download/tv" download>
            <span class="app-ico">📺</span><span>Android TV</span><span class="app-sub">K.O. Gateway (.apk, 32-бит)</span>
          </a>
          <a class="app-card" href="/download/windows/exe" download>
            <span class="app-ico">🪟</span><span>Windows</span><span class="app-sub">K.O. Gateway (.exe)</span>
          </a>
          <a class="app-card" href="/download" target="_blank" rel="noopener">
            <span class="app-ico">📲</span><span>iPhone / iPad</span><span class="app-sub">Инструкции и клиенты</span>
          </a>
        </div>
        <p class="note">Скачать приложение для Android, Android TV и Windows можно без регистрации. Аккаунт нужен для подписки и ключей подключения.</p>
      </div>` +
      `<div class="card" style="max-width:460px;margin:14px auto 2rem">
        <h3>💳 Тарифы</h3>
        <div id="guest-plans"><p class="note">Загружаем тарифы…</p></div>
      </div>`;
  }

  function showLoginForm() {
    const choice = document.getElementById('auth-choice');
    if (choice) choice.style.display = 'none';
    document.getElementById('login-form').style.display = 'block';
    document.getElementById('register-form').style.display = 'none';
  }

  function showRegisterForm() {
    const choice = document.getElementById('auth-choice');
    if (choice) choice.style.display = 'none';
    document.getElementById('login-form').style.display = 'none';
    document.getElementById('register-form').style.display = 'block';
  }

  async function handleLogin(e) {
    e.preventDefault();
    const email = document.getElementById('le-mail').value.trim().toLowerCase();
    const pass = document.getElementById('le-pass').value;
    const err = document.getElementById('le-err');
    try {
      const data = await api('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ email, password: pass }) });
      authed = true;
      if (data.token) {
        wsToken = data.token;
        sessionStorage.setItem('ksid', wsToken);
      }
      await loadMe();
      go('home');
    } catch (errObj) {
      err.textContent = errObj.message || 'Ошибка входа';
    }
  }

  async function handleRegister(e) {
    e.preventDefault();
    const email = document.getElementById('re-email').value.trim().toLowerCase();
    const pass = document.getElementById('re-pass').value;
    const pass2 = document.getElementById('re-pass2').value;
    const ref = document.getElementById('re-ref').value.trim();
    const err = document.getElementById('re-err');
    if (pass !== pass2) { err.textContent = 'Пароли не совпадают'; return; }
    try {
      await api('/api/v1/auth/register', { method: 'POST', body: JSON.stringify({ email, password: pass, ref_code: ref || undefined }) });
      toast('Аккаунт создан! Теперь войдите.');
      showLoginForm();
    } catch (errObj) {
      err.textContent = errObj.message || 'Ошибка регистрации';
    }
  }

  async function authLogout() {
    try { await api('/api/v1/auth/logout', { method: 'POST' }); } catch (_) {}
    authed = false;
    wsToken = '';
    sessionStorage.removeItem('ksid');
    me = null;
    go('login');
  }

  async function loadMe() {
    if (!authed) return;
    try {
      const auth = await api('/api/v1/auth/me');
      let status = await api('/api/v1/status').catch(() => null);
      if (!status) {
        await new Promise((resolve) => setTimeout(resolve, 400));
        status = await api('/api/v1/status').catch(() => null);
      }
      const [ref, deep] = await Promise.all([
        api('/api/v1/referrals').catch(() => null),
        api('/api/v1/deeplinks').catch(() => null),
      ]);
      const fallbackStatus = status || (me && (me.active !== undefined || me.expires_at) ? me : {});
      me = mergeMe(auth, fallbackStatus);
      if (ref && ref.link) me.ref_link = ref.link;
      if (deep) me.deeplinks = deep;
    } catch (e) {
      me = null;
    }
  }

  function mergeMe(auth, status) {
    const merged = { ...(status || {}), ...(auth || {}) };
    const links = {};
    if (merged.connect_url) links.unified = merged.connect_url;
    if (merged.sub_url) links.subscription = merged.sub_url;
    merged.links = links;
    merged.has_subscription = !!(merged.expires_at > 0);
    merged.active = !!merged.active;
    merged.bot_url = merged.bot_username ? 'https://t.me/' + merged.bot_username : '';
    return merged;
  }

  async function loadPlans() {
    if (!authed) return;
    try {
      const data = await fetch('/api/plans').then((r) => r.json());
      plansData = data;
    } catch (_) {
      plansData = null;
    }
    renderPlans();
  }

  async function loadGuestPlans() {
    const el = document.getElementById('guest-plans');
    if (!el) return;
    try {
      const data = await api('/api/plans');
      const plans = (data && data.plans) || [];
      el.innerHTML = plans.length ? plans.map((p) => `
        <div class="plan-row">
          <div class="plan-info">
            <div class="plan-name">${esc(planLabel(p))}</div>
            <div class="plan-desc">${p.days} дней · до ${p.max_devices} устройств</div>
          </div>
          <div class="plan-price">${Math.round(p.price)}&nbsp;₽</div>
          <button class="btn sm" onclick="showLoginForm();window.scrollTo({top:0,behavior:'smooth'})">Выбрать</button>
        </div>`).join('') : '<p class="note">Тарифы временно недоступны.</p>';
    } catch (_) {
      el.innerHTML = '<p class="note">Тарифы временно недоступны — попробуйте позже.</p>';
    }
  }

  function planLabel(p) {
    const names = {
      month: '1 месяц', quarter: '3 месяца', half_year: '6 месяцев', year: '12 месяцев', trial: 'Пробный',
    };
    return names[p.id] || p.name || p.id;
  }

  function renderPlans() {
    const el = document.getElementById('plans-grid');
    if (!el) return;
    if (!plansData || !Array.isArray(plansData.plans)) {
      el.innerHTML = '<p class="note">Не удалось загрузить тарифы. Откройте бота — там продление в один тап.</p>';
      return;
    }
    el.innerHTML = plansData.plans.map((p) => `
      <div class="plan-row">
        <div class="plan-info">
          <div class="plan-name">${esc(planLabel(p))}</div>
          <div class="plan-desc">${p.days} дней · до ${p.max_devices} устройств</div>
        </div>
        <div class="plan-price">${Math.round(p.price)}&nbsp;₽</div>
        <a class="btn sm renew" href="/buy/${encodeURIComponent(p.id)}">Продлить</a>
      </div>`).join('');
  }

  /* ---------- Mini App (Telegram) экран ---------- */
  function miniappHtml() {
    const isSubActive = me && me.has_subscription && me.active;
    const days = me && me.expires_at ? daysLeft(me.expires_at) : '—';
    const planName = me && me.plan ? planLabel(me.plan) : 'Нет активной подписки';

    return headHtml('K.O. Gateway', 'Ваш личный кабинет на сайте') +
      `<div class="card miniapp-card">
        <div class="miniapp-header">
          <div class="miniapp-title">🌐 Личный кабинет на сайте</div>
          <div class="miniapp-sub">Все функции сервиса — скачивание приложений, оплата, продление и получение ключей — теперь доступны в веб-кабинете.</div>
        </div>

        <div class="sub-status">
          <div class="sub-label">Ваша подписка</div>
          <div class="sub-value">${esc(planName)}</div>
          <div class="sub-days">Осталось: <b>${days}</b></div>
          <div class="sub-active ${isSubActive ? 'ok' : 'err'}">${isSubActive ? '● Активна' : '● Не активна'}</div>
        </div>

        <div class="miniapp-note">
          <p>Для доступа к полному функционалу (скачивание клиентов, оплата тарифов, ключи белых списков, настройка устройств) откройте личный кабинет на нашем сайте.</p>
        </div>

        <button class="btn btn-main" onclick="openCabinet()">🌐 Перейти в личный кабинет на сайте</button>
        <div id="cabinet-open"></div>

        <div class="miniapp-fallback">
          <button class="btn secondary" onclick="copySiteLink()">📋 Скопировать ссылку на сайт</button>
          <p class="note">Если кнопка не работает — скопируйте ссылку и откройте её в обычном браузере.</p>
        </div>
      </div>`;
  }

  function cabinetLinkHtml(url) {
    return `
      <a class="btn" href="${esc(url)}" target="_blank" rel="noopener">Открыть сайт в браузере</a>
      <div class="link-box"><span class="link-text">${esc(url)}</span><span class="copy" data-copy="${esc(url)}">копировать</span></div>
      <p class="note">Ссылка одноразовая, живёт 5 минут. Если браузер не открылся — скопируйте её в адресную строку.</p>
    `;
  }

  async function openCabinet() {
    try {
      const data = await apiTg('/api/v1/miniapp/handoff', { method: 'POST', body: JSON.stringify({ initData: tg.initData }) });
      const url = data && data.bridge_url;
      if (!url) {
        toast('Не удалось получить ссылку на кабинет');
        return;
      }
      // Ссылку показываем всегда: в Telegram Desktop tg.openLink часто
      // молчит, и без видимой ссылки открыть сайт нечем.
      const host = document.getElementById('cabinet-open');
      if (host) host.innerHTML = cabinetLinkHtml(url);

      const plat = tgPlatform();
      const desktop = plat === 'tdesktop' || plat === 'macos' || plat === 'web' || plat === 'webk';
      if (desktop) {
        try { window.open(url, '_blank'); } catch (_) {}
        toast('Ссылка готова — нажмите «Открыть сайт в браузере»');
        return;
      }
      if (tg && typeof tg.openLink === 'function') {
        tg.openLink(url);
        return;
      }
      window.location.href = url;
    } catch (e) {
      toast(e.message || 'Ошибка открытия кабинета');
    }
  }

  async function copySiteLink() {
    copy(window.location.origin);
  }

  /* ---------- веб-кабинет ---------- */
  function cabinetHtml() {
    if (!me) return skeletonHtml();

    const isSubActive = me.has_subscription && me.active;
    const days = me.expires_at ? daysLeft(me.expires_at) : '—';
    const planName = me.plan ? planLabel(me.plan) : 'Нет активной подписки';
    const hasEmail = me.email && me.email.includes('@');

    const emailBanner = !hasEmail ? `
      <div class="card email-banner">
        <h3>📧 Задайте Email и пароль</h3>
        <p>Вы вошли через Telegram. Чтобы заходить на сайт напрямую (без Telegram), укажите Email и придумайте пароль:</p>
        <form id="form-set-creds" class="form-row">
          <input type="email" id="sc-email" placeholder="Ваш email" required>
          <input type="password" id="sc-pass" placeholder="Пароль (мин. 6 символов)" required>
          <button class="btn" type="submit">Сохранить</button>
        </form>
        <div class="err" id="sc-err"></div>
      </div>
    ` : '';

    const apps = me.apps || {};
    const apkUrl = apps.android || '/download/apk';
    const winUrl = apps.windows || '/download/windows/exe';
    const iosVkTurnUrl = apps.ios_vkturn || '';

    const appsHtml = `
      <div class="card">
        <h3>📱 Скачать клиенты</h3>
        <div class="app-grid">
          <a class="app-card" href="${esc(iosVkTurnUrl || '/download')}" ${iosVkTurnUrl ? 'target="_blank" rel="noopener"' : ''}>
            <span class="app-ico">📲</span><span>iPhone / iPad</span><span class="app-sub">WDTT</span>
          </a>
          <a class="app-card" href="${esc(apkUrl)}" download>
            <span class="app-ico">🤖</span><span>Android</span><span class="app-sub">K.O. Gateway (.apk)</span>
          </a>
          <a class="app-card" href="/download/tv" download>
            <span class="app-ico">📺</span><span>Android TV</span><span class="app-sub">K.O. Gateway (.apk, 32-бит)</span>
          </a>
          <a class="app-card" href="${esc(winUrl)}" download>
            <span class="app-ico">🪟</span><span>Windows</span><span class="app-sub">K.O. Gateway (.exe)</span>
          </a>
        </div>
        <p class="note">iPhone: клиент WDTT, сервер добавляется кнопкой «Подключить на iPhone». Android: скачайте APK и разрешите установку из этого источника. Android TV: 32-битная сборка ставится на любую приставку, вход — по QR с телефона. Windows: установщик ставит приложение и ярлык в меню «Пуск». Везде до подключения обязателен вход в VK.</p>
      </div>
    `;

    // Лимит устройств: человек должен видеть, сколько уже занято, а не
    // ловить тихий блок при подключении четвёртого.
    const devUsed = Number(me.devices_online || 0);
    const devLimit = Number(me.max_devices || 0);
    let devicesHtml = '';
    if (devLimit > 0 && isSubActive && !me.unlimited_devices) {
      const over = devUsed > devLimit;
      const full = devUsed >= devLimit;
      const soon = !full && devUsed === devLimit - 1;
      const cls = over || full ? 'devices-card full' : (soon ? 'devices-card soon' : 'devices-card');
      const note = over
        ? `Занято больше устройств, чем разрешено (${devUsed} из ${devLimit}). Новые подключения не откроются, пока не отключите лишние.`
        : full
          ? `Все ${devLimit} слота заняты. Чтобы подключить ещё одно устройство, отключите лишние.`
          : soon
            ? `${devUsed} из ${devLimit}. Остался один свободный слот.`
            : `${devUsed} из ${devLimit}. Свободно ${devLimit - devUsed}.`;
      devicesHtml = `
        <div class="${cls}">
          <h3>📱 Устройства</h3>
          <div class="devices-count"><b>${devUsed}</b> из ${devLimit}</div>
          <p class="note">${note}</p>
          ${over || full ? `
            <button class="btn" id="devices-reset" type="button">Отключить лишние</button>
            <p class="note">Подписка на этом устройстве перевыпустится: остальные устройства нужно будет подключить заново по свежей ссылке.</p>
          ` : ''}
        </div>
      `;
    }

    const connectUrl = me.links && me.links.unified;

    // Кабинет открывают с разных устройств — кнопка одна, но своя для каждого.
    // Отдельной вкладки подключения нет: ссылка сразу открывает приложение,
    // которое добавляет подписку в профиль само.
    const plat = detectPlatform();
    const deep = me.deeplinks || {};
    let connectBtn = '';
    let connectNote = '';
    if (plat === 'android') {
      const href = deep.android || deep.sub_url || connectUrl;
      const happHref = deep.happ || '';
      connectBtn = `
        <a class="btn" href="${esc(href)}">Подключить на Android (K.O. Gateway)</a>
        ${happHref ? `<a class="btn secondary" href="${esc(happHref)}">⚡ Добавить подписку в Happ</a>` : ''}`;
      connectNote = 'Подписка добавится в K.O. Gateway автоматически. Если приложение ещё не установлено — сначала скачайте APK ниже. Happ добавляет подписку по отдельной ссылке.';
    } else if (plat === 'ios') {
      const iosHref = deep.ios || '';
      const happHref = deep.happ || '';
      const subHref = deep.sub_url || '';
      if (iosHref) {
        connectBtn = `
          ${happHref ? `<a class="btn secondary" href="${esc(happHref)}">⚡ Добавить подписку в Happ</a>` : ''}
          <a class="btn${happHref ? ' secondary' : ''}" href="${esc(iosHref)}">Подключить на iPhone (WDTT)</a>`;
        connectNote = 'WDTT — основной клиент для iPhone. Если он не открылся — нажмите кнопку ещё раз после установки. Happ добавляет подписку по отдельной ссылке.';
      } else {
        connectBtn = `
          ${happHref ? `<a class="btn" href="${esc(happHref)}">⚡ Добавить подписку в Happ</a>` : ''}
          <button class="btn${happHref ? ' secondary' : ''}" id="ios-retry" type="button">Обновить ключ для WDTT</button>
          ${subHref ? `<div class="link-box"><span class="link-text">${esc(subHref)}</span><span class="copy" data-copy="${esc(subHref)}">копировать</span></div>` : ''}`;
        connectNote = 'Ключ для WDTT ещё готовится. Нажмите «Обновить ключ» через несколько секунд. Можно скопировать ссылку подписки и вставить её в приложение вручную.';
      }
    } else if (plat === 'windows') {
      const href = deep.windows || '';
      const happHref = deep.happ || '';
      connectBtn = `
            ${href ? `<a class="btn" href="${esc(href)}">Подключить на Windows (K.O. Gateway)</a>` : ''}
            ${happHref ? `<a class="btn ${href ? 'secondary' : ''}" href="${esc(happHref)}">⚡ Добавить подписку в Happ</a>` : ''}
            <a class="btn ${(href || happHref) ? 'secondary' : ''}" href="${esc(winUrl)}" download>🪟 Скачать установщик (.exe)</a>`;
      connectNote = 'Подписка добавится в K.O. Gateway автоматически. Если клиент ещё не установлен — сначала скачайте установщик, поставьте приложение, потом нажмите «Подключить». Happ добавляет подписку по отдельной ссылке.';
    } else if (plat === 'macos') {
      // macOS: основная кнопка — страница подключения; Happ доступен ниже.
      connectBtn = `<a class="btn" href="${esc(connectUrl)}">Открыть страницу подключения</a>`;
      connectNote = 'Отдельного клиента для macOS нет — подключитесь с iPhone (WDTT) или с Windows-клиента.';
    } else {
      connectBtn = `<a class="btn" href="${esc(connectUrl)}">Открыть страницу подключения</a>`;
      connectNote = 'Android — K.O. Gateway, iPhone — WDTT, Windows — K.O. Gateway (.exe). Страница подключения сама подберёт клиент.';
    }

    const connectHtml = `
      <div class="card">
        <h3>⚡ Подключение в 1 клик</h3>
        ${(isSubActive && connectUrl) ? `
          <p>Один тап: откроем клиент и добавим туда вашу подписку.</p>
          ${connectBtn}
          <p class="note">${connectNote}</p>
        ` : '<p class="note">Подписка не активна — продлите тариф, чтобы подключиться в один клик.</p>'}
      </div>
    `;

    const plansHtml = `
      <div class="card">
        <h3>💳 Тарифы и продление</h3>
        <div class="plans-grid" id="plans-grid">Загрузка...</div>
        <p class="note">Оплата: ЮKassa (карта/СБП) и крипто-шлюз (CryptoBot / Heleket). После оплаты доступ выдаётся автоматически.</p>
      </div>
    `;

    const whiteListHtml = (me.call_bridges && Object.keys(me.call_bridges).length) ? `
      <div class="card">
        <h3>🛡 Белые списки (обход DPI)</h3>
        <div class="wl-grid">
          ${Object.entries(me.call_bridges).map(([provider, link]) => {
            const label = provider === 'wbstream' ? 'WB Stream' : provider === 'telemost' ? 'Телемост' : 'VK Call';
            const icon = provider === 'wbstream' ? '📊' : provider === 'telemost' ? '📞' : '💬';
            return `<div class="wl-item"><span class="wl-name">${icon} ${label}</span><span class="wl-link"><span class="link-text">${esc(link)}</span><span class="copy" data-copy="${esc(link)}">копировать</span></span></div>`;
          }).join('')}
        </div>
      </div>
    ` : '';

    const refLink = me.ref_link || '';
    const botUrl = me.bot_url || '';
    const referralHtml = `
      <div class="card">
        <h3>👥 Реферальная программа</h3>
        <p>Пригласите друга — получите бонусные дни. Делитесь сайтом или ботом в Telegram.</p>
        ${refLink ? `
          <div class="link-box"><span class="link-text">${esc(refLink)}</span><span class="copy" data-copy="${esc(refLink)}">копировать</span></div>
          <button class="btn" data-share="${esc(refLink)}">Поделиться сайтом</button>
        ` : ''}
        ${botUrl ? `
          <p class="note" style="margin-top:12px">Ссылка на бота в Telegram:</p>
          <div class="link-box"><span class="link-text">${esc(botUrl)}</span><span class="copy" data-copy="${esc(botUrl)}">копировать</span></div>
        ` : ''}
      </div>`;

    return headHtml('Личный кабинет', 'Управление подпиской') +
      emailBanner +
      `<div class="card hero-card">
        <div class="hero-title">${esc(planName)}${me.is_vip ? ' <span class="badge vip">VIP</span>' : ''}</div>
        <div class="hero-sub">Активна до ${fmtDate(me.expires_at)} · ${days}</div>
        <span class="badge ${isSubActive ? 'ok' : 'err'}">${isSubActive ? '● Активна' : '● Не активна'}</span>
      </div>` +
      appsHtml + devicesHtml + connectHtml + plansHtml + whiteListHtml + referralHtml +
      `<button class="btn secondary" onclick="authLogout()">Выйти</button>`;
  }

  /* ---------- рендер ---------- */
  async function render() {
    if (!me && authed) await loadMe();
    if (me) me = mergeMe(me, me); // идемпотентно: пересобрать links/bot_url после set-credentials

    let html = '';
    if (isTelegramWebApp()) {
      html = miniappHtml();
    } else if (!authed) {
      html = loginHtml();
    } else {
      html = cabinetHtml();
    }
    if (app) app.innerHTML = html;
    if (authed) loadPlans();
    if (!authed && !isTelegramWebApp()) loadGuestPlans();

    // привязка обработчиков после рендера
    document.getElementById('form-login')?.addEventListener('submit', handleLogin);
    document.getElementById('form-register')?.addEventListener('submit', handleRegister);
    document.getElementById('form-set-creds')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const email = document.getElementById('sc-email').value.trim().toLowerCase();
      const pass = document.getElementById('sc-pass').value;
      const err = document.getElementById('sc-err');
      try {
        await api('/api/v1/auth/set-credentials', { method: 'POST', body: JSON.stringify({ email, password: pass }) });
        toast('Email и пароль сохранены');
        await loadMe();
        render();
      } catch (errObj) {
        err.textContent = errObj.message || 'Ошибка';
      }
    });
  }

  /* ---------- инициализация ---------- */
  async function init() {
    // Если в Telegram WebApp — получаем сессию через initData
    if (isTelegramWebApp()) {
      try {
        const data = await apiTg('/api/auth', { method: 'POST', body: JSON.stringify({ initData: tg.initData }) });
        tgToken = data.token;
        sessionStorage.setItem('wdtt_token', tgToken);
        const status = await apiTg('/api/v1/status').catch(() => null);
        me = mergeMe(data.user, status);
      } catch (e) {
        // Если initData не валиден, всё равно показываем Mini App экран (без данных подписки)
        me = null;
      }
      render();
      return;
    }

    // В обычном браузере — проверяем сессию (HttpOnly cookie или Bearer из sessionStorage)
    try {
      await api('/api/v1/auth/me');
      authed = true;
      await loadMe();
    } catch (e) {
      authed = false;
      wsToken = '';
      sessionStorage.removeItem('ksid');
      me = null;
    }
    render();
  }

  // Глобальные функции для onclick в HTML
  window.go = go;
  window.authLogout = authLogout;
  window.openCabinet = openCabinet;
  window.copySiteLink = copySiteLink;
  window.showLoginForm = showLoginForm;
  window.showRegisterForm = showRegisterForm;

  document.addEventListener('click', (e) => {
    const el = e.target.closest('.copy[data-copy]');
    if (el) copy(el.getAttribute('data-copy') || '');
  });

  document.addEventListener('click', async (e) => {
    const el = e.target.closest('[data-share]');
    if (!el) return;
    const url = el.getAttribute('data-share') || '';
    if (!url) return;
    if (navigator.share) {
      try {
        await navigator.share({ title: 'K.O. Gateway', text: 'Быстрый VPN на WDTT', url });
        return;
      } catch (_) {}
    }
    copy(url);
    toast('Ссылка скопирована — отправьте её другу');
  });

  document.addEventListener('click', async (e) => {
    const el = e.target.closest('#ios-retry');
    if (!el) return;
    el.disabled = true;
    el.textContent = 'Готовим ключ...';
    await loadMe();
    render();
  });

  document.addEventListener('click', async (e) => {
    const el = e.target.closest('#devices-reset');
    if (!el) return;
    if (!confirm('Отключить все устройства и выпустить новую ссылку подписки?')) return;
    el.disabled = true;
    try {
      await api('/api/v1/devices/reset', { method: 'POST' });
      toast('Устройства отключены — подключите их заново по свежей ссылке');
      await loadMe();
      render();
    } catch (_) {
      toast('Не удалось отключить устройства, попробуйте ещё раз');
      el.disabled = false;
    }
  });

  let refreshing = false;
  async function refreshCabinet() {
    if (!authed || isTelegramWebApp() || refreshing) return;
    refreshing = true;
    try {
      await loadMe();
      if (me) render();
    } catch (_) {
      // тихо: следующее событие фокуса повторит попытку
    } finally {
      refreshing = false;
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshCabinet();
  });
  window.addEventListener('focus', refreshCabinet);
  window.addEventListener('pageshow', (e) => {
    if (e.persisted) refreshCabinet();
  });

  document.addEventListener('DOMContentLoaded', init);
})();