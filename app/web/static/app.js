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

  /* ---------- API ---------- */
  async function api(path, opts = {}) {
    const headers = { 'Content-Type': 'application/json' };
    if (wsToken) headers['Authorization'] = 'Bearer ' + wsToken;
    const r = await fetch(path, { ...opts, headers: { ...headers, ...(opts.headers || {}) } });
    if (r.status === 401) {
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
  function loginHtml() {
    return headHtml('Вход в личный кабинет', 'K.O. Gateway') +
      `<div class="card" style="max-width:420px;margin:2rem auto">
        <div class="tabs">
          <button class="tab active" onclick="showLoginForm()">Вход</button>
          <button class="tab" onclick="showRegisterForm()">Регистрация</button>
        </div>
        <div id="login-form">
          <form id="form-login">
            <label>Email</label>
            <input type="email" id="le-mail" placeholder="you@example.com" required>
            <label>Пароль</label>
            <input type="password" id="le-pass" placeholder="Минимум 6 символов" required>
            <button class="btn" type="submit">Войти</button>
            <p class="note">Ещё нет аккаунта? <a class="link" onclick="showRegisterForm()">Зарегистрироваться</a></p>
            <div class="err" id="le-err"></div>
          </form>
        </div>
        <div id="register-form" style="display:none">
          <form id="form-register">
            <label>Email</label>
            <input type="email" id="re-email" placeholder="you@example.com" required>
            <label>Пароль</label>
            <input type="password" id="re-pass" placeholder="Минимум 6 символов" required>
            <label>Повтор пароля</label>
            <input type="password" id="re-pass2" placeholder="Ещё раз пароль" required>
            <label>Промокод / Реферальный код</label>
            <input type="text" id="re-ref" placeholder="по желанию">
            <button class="btn" type="submit">Создать аккаунт</button>
            <p class="note">Уже есть аккаунт? <a class="link" onclick="showLoginForm()">Войти</a></p>
            <div class="err" id="re-err"></div>
          </form>
        </div>
      </div>`;
  }

  function showLoginForm() {
    document.getElementById('login-form').style.display = 'block';
    document.getElementById('register-form').style.display = 'none';
    document.querySelectorAll('.tabs button').forEach((b, i) => b.classList.toggle('active', i === 0));
  }

  function showRegisterForm() {
    document.getElementById('login-form').style.display = 'none';
    document.getElementById('register-form').style.display = 'block';
    document.querySelectorAll('.tabs button').forEach((b, i) => b.classList.toggle('active', i === 1));
  }

  async function handleLogin(e) {
    e.preventDefault();
    const email = document.getElementById('le-mail').value.trim().toLowerCase();
    const pass = document.getElementById('le-pass').value;
    const err = document.getElementById('le-err');
    try {
      const data = await api('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) });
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
      const [auth, status] = await Promise.all([
        api('/api/v1/auth/me'),
        api('/api/v1/status').catch(() => null),
      ]);
      me = mergeMe(auth, status);
    } catch (e) {
      me = null;
    }
  }

  function mergeMe(auth, status) {
    const merged = { ...(status || {}), ...(auth || {}) };
    const links = {};
    if (merged.connect_url) links.unified = merged.connect_url;
    if (merged.sub_url) links.subscription = merged.sub_url;
    if (merged.openflux_uri) links.openflux = merged.openflux_uri;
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
    const botUrl = (me && me.bot_url) || 'https://t.me/';
    el.innerHTML = plansData.plans.map((p) => `
      <div class="plan-row">
        <div class="plan-info">
          <div class="plan-name">${esc(planLabel(p))}</div>
          <div class="plan-desc">${p.days} дней · до ${p.max_devices} устройств</div>
        </div>
        <div class="plan-price">${Math.round(p.price)}&nbsp;₽</div>
        <a class="btn sm" href="${esc(botUrl)}" target="_blank" rel="noopener">Продлить</a>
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

        <div class="miniapp-fallback">
          <button class="btn secondary" onclick="copySiteLink()">📋 Скопировать ссылку на сайт</button>
          <p class="note">Если кнопка не работает — скопируйте ссылку и откройте её в обычном браузере.</p>
        </div>
      </div>`;
  }

  async function openCabinet() {
    try {
      const data = await apiTg('/api/v1/miniapp/handoff', { method: 'POST', body: JSON.stringify({ initData: tg.initData }) });
      if (data.bridge_url) {
        if (tg && tg.openLink) {
          tg.openLink(data.bridge_url);
        } else {
          copy(data.bridge_url);
          toast('Ссылка скопирована — откройте её в браузере');
        }
      } else {
        toast('Не удалось получить ссылку на кабинет');
      }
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
    const winUrl = apps.windows || '/download/windows';
    const happUrl = apps.ios_happ || 'https://apps.apple.com/us/app/happ-proxy-utility/id6504287215';
    const openfluxUrl = apps.ios_openflux || 'https://testflight.apple.com/join/BwnAcdus';
    const iosKoUrl = apps.ios_kogateway || '';

    const appsHtml = `
      <div class="card">
        <h3>📱 Скачать клиенты</h3>
        <div class="app-grid">
          <a class="app-card" href="${esc(apkUrl)}" download>
            <span class="app-ico">🤖</span><span>Android (APK)</span><span class="app-sub">KOGateway + AIVPN</span>
          </a>
          <a class="app-card" href="${esc(happUrl)}" target="_blank" rel="noopener">
            <span class="app-ico">🍎</span><span>iOS — Happ</span><span class="app-sub">App Store</span>
          </a>
          <a class="app-card" href="${esc(openfluxUrl)}" target="_blank" rel="noopener">
            <span class="app-ico">🧪</span><span>iOS — OpenFlux</span><span class="app-sub">TestFlight</span>
          </a>
          ${iosKoUrl ? `
          <a class="app-card" href="${esc(iosKoUrl)}" target="_blank" rel="noopener">
            <span class="app-ico">📲</span><span>iOS — K.O. Gateway</span><span class="app-sub">Сборка по приглашению</span>
          </a>` : ''}
          <a class="app-card" href="${esc(winUrl)}" download>
            <span class="app-ico">🪟</span><span>Windows</span><span class="app-sub">PWDTT / AIVPN (zip)</span>
          </a>
        </div>
        <p class="note">Android: скачайте APK и разрешите установку из этого источника. iPhone: сначала поставьте клиент из App Store, потом подключите ключ.</p>
      </div>
    `;

    const connectUrl = me.links && me.links.unified;
    const connectHtml = (isSubActive && connectUrl) ? `
      <div class="card">
        <h3>⚡ Подключение</h3>
        <p>Один тап: откроем клиент и добавим туда вашу подписку.</p>
        <a class="btn" href="${esc(connectUrl)}" target="_blank" rel="noopener">Открыть приложение и добавить подписку</a>
        <p class="note">Android — K.O. Gateway, iPhone — Happ, Windows — Hiddify. Если приложение не открылось, на странице будут кнопки и ссылка для копирования.</p>
      </div>
    ` : '';

    const plansHtml = `
      <div class="card">
        <h3>💳 Тарифы и продление</h3>
        <div class="plans-grid" id="plans-grid">Загрузка...</div>
        <p class="note">Оплата: ЮKassa (карта/СБП) и крипто-шлюз (CryptoBot / Heleket). После оплаты доступ выдаётся автоматически.</p>
      </div>
    `;

    const keysHtml = `
      <div class="card">
        <h3>🔑 Ключи подключения</h3>
        ${me.links && Object.keys(me.links).length ?
          Object.entries(me.links).map(([k, v]) => {
            const labels = { unified: 'Ссылка подключения', subscription: 'Ссылка подписки', openflux: 'OpenFlux', site: 'Сайт' };
            return `<div class="row-key"><span class="k">${labels[k] || k}</span><span class="v"><span class="link-text">${esc(v)}</span><span class="copy" data-copy="${esc(v)}">копировать</span></span></div>`;
          }).join('') :
          '<p class="note">Ключи появятся после первого запроса подписки.</p>'
        }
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

    return headHtml('Личный кабинет', 'Управление подпиской') +
      emailBanner +
      `<div class="card hero-card">
        <div class="hero-title">${esc(planName)}${me.is_vip ? ' <span class="badge vip">VIP</span>' : ''}</div>
        <div class="hero-sub">Активна до ${fmtDate(me.expires_at)} · ${days}</div>
        <span class="badge ${isSubActive ? 'ok' : 'err'}">${isSubActive ? '● Активна' : '● Не активна'}</span>
      </div>` +
      appsHtml + connectHtml + plansHtml + keysHtml + whiteListHtml +
      `<div class="card">
        <h3>👥 Реферальная программа</h3>
        <p>Пригласите друга — получите бонусные дни.</p>
        <div class="link-box"><span class="link-text">${esc(me.bot_url || '')}</span><span class="copy" data-copy="${esc(me.bot_url || '')}">копировать</span></div>
      </div>
      <button class="btn secondary" onclick="authLogout()">Выйти</button>`;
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

    // привязка обработчиков после рендера
    document.getElementById('form-login')?.addEventListener('submit', handleLogin);
    document.getElementById('form-register')?.addEventListener('submit', handleRegister);
    document.getElementById('form-set-creds')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const email = document.getElementById('sc-email').value.trim().toLowerCase();
      const pass = document.getElementById('sc-pass').value;
      const err = document.getElementById('sc-err');
      try {
        await api('/api/v1/auth/set-credentials', { method: 'POST', body: JSON.stringify({ email, password }) });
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

  document.addEventListener('DOMContentLoaded', init);
})();