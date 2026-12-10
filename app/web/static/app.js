/* WDTT Mini App — SPA на Telegram WebApp API */
(function () {
  'use strict';
  // Telegram WebApp SDK может появиться/наполниться с задержкой (особенно при
  // открытии из меню чатов), поэтому tg — переменная, а не константа.
  let tg = window.Telegram && window.Telegram.WebApp;
  if (tg) { tg.ready(); tg.expand(); }

  const app = document.getElementById('app');
  const toastEl = document.getElementById('toast');
  let token = sessionStorage.getItem('wdtt_token') || '';
  let me = null;
  let plansData = null;
  let view = 'home';

  function toast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => toastEl.classList.remove('show'), 2500);
  }

  // Платформа для /api/me: сервер отдаёт ссылку WDTT под неё
  // (iOS -> "VK Turn Proxy" с одним хешем, Android -> полный мультихеш).
  function platformParam() {
    const p = tgPlatform();
    if (p === 'ios') return 'ios';
    if (isWindowsClient()) return 'windows';
    return 'android';
  }

  async function api(path, opts = {}) {
    if (path === '/api/me') path = '/api/me?platform=' + platformParam();
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers['Authorization'] = 'Bearer ' + token;
    const r = await fetch(path, { ...opts, headers: { ...headers, ...(opts.headers || {}) } });
    if (r.status === 401 && path !== '/api/auth') {
      token = '';
      sessionStorage.removeItem('wdtt_token');
      await auth();
      throw new Error('session expired');
    }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status));
    return data;
  }

  // Ждём, пока Telegram инициализирует WebApp и отдаст initData.
  // При открытии из меню чатов (Web App shortcut) данные могут прийти
  // на 0.5–2 секунды позже, чем появится сам SDK.
  function waitForInitData(timeoutMs) {
    return new Promise((resolve) => {
      const started = Date.now();
      (function check() {
        // SDK мог подгрузиться позже — обновляем ссылку и просим Telegram
        // отдать данные о пользователе.
        if (!tg && window.Telegram && window.Telegram.WebApp) {
          tg = window.Telegram.WebApp;
          try { tg.ready(); tg.expand(); } catch (_) { /* ignore */ }
        }
        if (tg && tg.initData) return resolve(tg.initData);
        if (Date.now() - started >= timeoutMs) return resolve('');
        setTimeout(check, 150);
      })();
    });
  }

  async function auth(attempt) {
    attempt = attempt || 0;
    const initData = tg ? tg.initData : '';
    // Внутри Telegram — initData; в обычном браузере (сайт) — сессионная кука /api/auth/site
    const data = initData
      ? await api('/api/auth', { method: 'POST', body: JSON.stringify({ initData }) })
      : await api('/api/auth/site', { method: 'POST', body: '{}' });
    token = data.token;
    sessionStorage.setItem('wdtt_token', token);
    window.__apps = (data.ecosystem && data.ecosystem.apps) || {};
    return data.user;
  }

  // ВАЖНО: все данные, приходящие с сервера, вставляются через esc() —
  // innerHTML используется только для собственной разметки приложения.
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&' + 'amp;')
      .replace(/</g, '&' + 'lt;')
      .replace(/>/g, '&' + 'gt;')
      .replace(/"/g, '&' + 'quot;')
      .replace(/'/g, '&' + '#39;');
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

  function linkBlock(label, url) {
    return `<div class="card"><h3>${esc(label)}</h3>
      <div class="link-box"><span class="link-text">${esc(url)}</span><span class="copy" data-copy="${esc(url)}">копировать</span></div></div>`;
  }
  window.copyLink = copy;

  // Копирование PowerShell-команды: текст берём из code-блока, кнопка
  // подтверждает визуально и тактильно (Telegram haptics).
  window.copyPs = async function (btn) {
    const box = btn && btn.parentElement ? btn.parentElement.querySelector('.ps-cmd') : null;
    const text = box ? box.textContent : '';
    if (!text) return;
    try {
      if (navigator.clipboard) await navigator.clipboard.writeText(text);
      else throw new Error('no clipboard');
      if (tg) tg.HapticFeedback.notificationOccurred('success');
      if (btn) {
        const label = btn.textContent;
        btn.textContent = '✅ Скопировано';
        btn.classList.add('copied');
        setTimeout(() => { btn.textContent = label; btn.classList.remove('copied'); }, 1600);
      }
    } catch (e) {
      toast(text);
    }
  };

  // Данные с сервера НЕ подставляем внутрь inline-JS: кавычка в URL/plan_id
  // ломала JS-строку и давала XSS. Значения лежат в data-атрибутах,
  // а клики обрабатываются делегированием.
  document.addEventListener('click', (e) => {
    const copyEl = e.target.closest('[data-copy]');
    if (copyEl) {
      e.preventDefault();
      copy(copyEl.dataset.copy);
      return;
    }
    const payEl = e.target.closest('[data-pay]');
    if (payEl) {
      e.preventDefault();
      window.pay(payEl.dataset.pay, payEl.dataset.method || 'yookassa', payEl);
      return;
    }
    const devEl = e.target.closest('[data-dev]');
    if (devEl) {
      go('help:' + devEl.dataset.dev);  // открываем «вкладку» инструкции устройства
      return;
    }
    const backEl = e.target.closest('[data-back]');
    if (backEl) {
      go('help');  // возврат к выбору устройства (промах)
      return;
    }
    const admEl = e.target.closest('[data-adm-remove]');
    if (admEl) {
      e.preventDefault();
      window.adminRemoveAdmin(admEl.dataset.admRemove);
      return;
    }
    const invEl = e.target.closest('[data-inv-revoke]');
    if (invEl) {
      e.preventDefault();
      window.adminRevokeInvite(invEl.dataset.invRevoke);
      return;
    }
  });

  // ---------- views ----------

  function siteLinkHtml() {
    const url = window.__siteUrl || '';
    if (!url) return '';
    // Автовход на сайт: initData добавляем в фрагмент (#init=...) — она не уходит
    // в заголовках/логи; сайт валидирует её токеном бота и ставит сессию сам.
    let href = url;
    try {
      if (tg && tg.initData) {
        href = url.replace(/\/+$/, '') + '/tg-login#init=' + encodeURIComponent(tg.initData);
      }
    } catch (e) { /* без initData — обычная ссылка на сайт */ }
    return `<a class="site-link" href="${esc(href)}" target="_blank" rel="noopener">🌐 Наш сайт</a>`;
  }

  // Приложения для подключения — ссылки приходят из /api/auth (ecosystem.apps)
  function appsHtml() {
    const a = window.__apps || {};
    const items = [
      ['🤖', 'Android', 'скачать APK', a.android],
      ['🍎', 'iOS', 'TestFlight', a.ios_testflight],
      ['🪟', 'Windows', 'скачать PWDTT', a.windows],
    ].filter((it) => it[3]);
    if (!items.length) return '';
    return `<div class="card"><h3>📱 Приложения для подключения</h3><div class="apps">` +
      items.map(([ico, name, sub, url]) =>
        `<a class="app-link" href="${esc(url)}" target="_blank" rel="noopener">` +
        `<span class="app-ico">${ico}</span><span>${esc(name)}<br><small>${esc(sub)}</small></span></a>`).join('') +
      `</div></div>`;
  }

  function navHtml() {
    const items = [
      ['home', '🏠', 'Главная'], ['plans', '🛒', 'Тарифы'], ['ref', '🎁', 'Бонусы'],
      ['help', '📖', 'Помощь'],
    ];
    if (me && me.is_admin) items.push(['admin', '🛠', 'Админ']);
    return items.map(([k, ico, label]) =>
      `<button class="${view === k || (k === 'help' && view.startsWith('help:')) ? 'active' : ''}" onclick="go('${k}')"><span class="ico">${ico}</span><span>${label}</span></button>`).join('');
  }

  // Навигация живёт вне #app (отдельный flex-item), поэтому всегда остаётся
  // внизу экрана, а прокручивается только содержимое.
  // innerHTML безопасен: navHtml() собирает только собственную разметку из констант.
  function renderNav() {
    const bar = document.getElementById('navbar');
    if (bar) bar.querySelector('.nav-inner').innerHTML = navHtml();
  }

  function scrollTop() {
    app.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function headHtml(title, sub) {
    const brand = window.__brand || 'K.O. Gateway';
    const first = (brand.trim().split(/\s+/)[0] || brand);
    // «K.O. Gateway» -> «K.O.», «Gateway» -> «GW»
    const mark = /[.·:—-]/.test(first)
      ? first.slice(0, 4).toUpperCase()
      : brand.split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase();
    return `<div class="header"><div class="brand-mark">${esc(mark)}</div>
      <div><div>${esc(title)}</div><small>${esc(sub || brand)}</small></div></div>`;
  }

  function skeletonHtml() {
    return `<div class="view-enter">${headHtml('Загрузка…', '')}
      <div class="card"><div class="skeleton sk-title"></div>
        <div class="skeleton sk-line"></div><div class="skeleton sk-line" style="width:70%"></div>
        <div class="skeleton sk-line" style="width:85%"></div></div>
      <div class="card"><div class="skeleton sk-line"></div><div class="skeleton sk-line" style="width:60%"></div></div></div>`;
  }

  function homeHtml() {
    let statusCard;
    if (me && me.has_subscription && me.active) {
      const t = me.traffic;
      const isTrial = me.is_trial || (me.plan && me.plan.id === 'trial');
      let trafficHtml = '';
      if (t) {
        if (t.unlimited) trafficHtml = `<div class="row"><span class="k">Трафик</span><span class="v">♾ безлимит · ${fmtBytes(t.used_bytes)}</span></div>`;
        else if (isTrial) {
          // пробный период лимитирован (5 ГБ) — показываем прогресс-бар
          const pct = Math.min(100, Math.round(t.used_bytes / t.limit_bytes * 100));
          trafficHtml = `<div class="row"><span class="k">Трафик (пробный)</span><span class="v">${fmtBytes(t.used_bytes)} / ${fmtBytes(t.limit_bytes)}</span></div>
            <div class="bar"><div style="width:${pct}%"></div></div>`;
        } else {
          trafficHtml = `<div class="row"><span class="k">Трафик</span><span class="v">${fmtBytes(t.used_bytes)}</span></div>`;
        }
      }
      statusCard = `<div class="card hero-card">
        <div class="hero-title">${esc(me.plan.name || 'Подписка')}${isTrial ? ' 🎁' : ''} ${me.is_vip ? '<span class="badge vip">VIP</span>' : ''}</div>
        <div class="hero-sub">Активна до ${fmtDate(me.expires_at)} · ${daysLeft(me.expires_at)}</div>
        <div class="bar" style="margin:8px 0"><div style="width:${(() => { const left = Math.max(0, Math.ceil((me.expires_at - Date.now() / 1000) / 86400)); return me.plan.days ? Math.min(100, Math.round(left / me.plan.days * 100)) : 100; })()}%"></div></div>
        <span class="badge ok">● Активна</span>
        ${me.network && me.network.overall ? `<span class="badge ${me.network.overall === 'online' ? 'ok' : me.network.overall === 'down' ? 'err' : ''}">🌐 сеть: ${esc(me.network.overall)}</span>` : ''}
        <div style="margin-top:12px">
          <div class="row"><span class="k">Тариф</span><span class="v">${esc(me.plan.name || '—')}</span></div>
          ${me.plan.max_devices ? `<div class="row"><span class="k">Устройства</span><span class="v">${me.devices_online != null ? me.devices_online + ' подключено · ' : ''}до ${me.max_devices || me.plan.max_devices}</span></div>` : ''}
          ${trafficHtml}
          ${me.site_url ? `<div class="row"><span class="k">Сайт</span><span class="v"><a href="${esc(me.renew_url || me.site_url)}" target="_blank" rel="noopener">продлить подписку ↗</a></span></div>` : ''}
          ${me.miniapp_url || me.bot_url ? `<div class="row"><span class="k">Мини-приложение</span><span class="v"><a href="${esc(me.miniapp_url || me.bot_url)}" target="_blank" rel="noopener">открыть в Telegram ↗</a></span></div>` : ''}
        </div></div>`;
    } else if (me && me.has_subscription) {
      statusCard = `<div class="card">
        <div class="hero-title">Подписка истекла</div>
        <div class="hero-sub" style="color:var(--hint)">Продлите подписку, чтобы вернуть доступ</div>
        <span class="badge err">● Не активна</span>
        <button class="btn" onclick="go('plans')">Продлить 🛒</button>
        ${me.site_url ? `<button class="btn secondary" data-open="${esc(me.renew_url || me.site_url)}">🌐 Продлить на сайте</button>` : ''}</div>`;
    } else {
      statusCard = `<div class="card">
        <div class="hero-title">Нет активной подписки</div>
        <div class="hero-sub" style="color:var(--hint)">Оформите тариф или начните с пробного периода</div>
        ${me && !me.trial_used ? `<button class="btn" onclick="claimTrial(this)">🎁 Пробный период — бесплатно</button>` : ''}
        <button class="btn secondary" onclick="go('plans')">🛒 Выбрать тариф</button></div>`;
    }

    let linksHtml = '';
    if (me && me.links && Object.keys(me.links).length) {
      const labels = { unified: '🔗 Единая ссылка подписки', ios: '🍏 iOS', android: '🤖 Android', windows: '🪟 Windows — PWDTT', universal: '🔗 Универсальная (wdtt://)' };
      const known = ['unified', 'ios', 'android', 'windows', 'universal'];
      linksHtml = `<h3 style="font-size:12px;text-transform:uppercase;letter-spacing:.6px;color:var(--hint);margin:16px 16px 0;font-weight:700">Ссылки подключения</h3>` +
        Object.entries(me.links).filter(([k]) => known.includes(k)).map(([k, v]) => linkBlock(labels[k] || k, v)).join('');
    }
    return headHtml(window.__brand || 'K.O. Gateway', 'Управление подпиской') +
      statusCard + connectCardHtml() + linksHtml + callBridgesHtml() + siteLinkHtml();
  }

  // ---------- Карточка «Прорыв белых списков через звонки» ----------
  function callBridgesHtml() {
    if (!me || !me.call_bridges || !Object.keys(me.call_bridges).length) return '';
    const p = tgPlatform();
    const isIOS = p === 'ios';
    const rows = Object.entries(me.call_bridges).map(([provider, link]) => {
      const label = provider === 'wbstream' ? 'WB Stream' : provider === 'telemost' ? 'Телемост' : 'VK Call';
      const icon = provider === 'wbstream' ? '📊' : provider === 'telemost' ? '📞' : '💬';
      return `<div class="row"><span class="k">${icon} ${label}</span>
        <span class="v"><span class="link-text">${esc(link)}</span><span class="copy" data-copy="${esc(link)}">копировать</span></span></div>`;
    }).join('');
    const ipaLink = me.whitelist_bypass_proxy_ipa || '';
    const apkLink = me.whitelist_bypass_proxy_apk || '';
    const iosSteps = isIOS ? `
      <div class="card" style="margin-top:12px">
        <h3>📱 Инструкция для iOS (3 шага)</h3>
        <ol style="text-align:left;margin:8px 0 0;padding-left:20px">
          <li>Скачайте <a href="${esc(ipaLink)}" target="_blank" rel="noopener">whitelist-bypass-proxy.ipa</a> и установите через AltStore / SideStore.</li>
          <li>Нажмите «Скопировать ссылку на звонок» выше, вставьте её в приложение и нажмите GO.</li>
          <li>В Happ выберите профиль <b>CallBridge_iOS_SOCKS</b> (127.0.0.1:1080) — трафик пойдёт через локальный прокси.</li>
        </ol>
      </div>` : '';
    const androidSteps = !isIOS ? `
      <div class="card" style="margin-top:12px">
        <h3>🤖 Инструкция для Android</h3>
        <ol style="text-align:left;margin:8px 0 0;padding-left:20px">
          <li>Скачайте клиент <a href="${esc(apkLink)}" target="_blank" rel="noopener">whitelist-bypass.apk</a> или используйте существующее приложение.</li>
          <li>Вставьте ссылку на звонок (WB Stream или Телемост) выше и нажмите «Подключить».</li>
        </ol>
      </div>` : '';
    return `<div class="card" style="border-color:var(--accent,#e01e2b)">
      <h3>📞 Прорыв белых списков через звонки (Телемост / WB Stream)</h3>
      <p class="note" style="text-align:left;margin:0 0 8px">
        Трафик идёт через локальный прокси, который поднимает вызов Телемост, WB Stream или VK Call.
        Для оператора это выглядит как обычная видеосвязь — работает даже при жёстких белых списках.
      </p>
      ${rows}
      <button class="btn secondary" style="margin-top:8px" data-copy="${esc(Object.values(me.call_bridges).join('\n'))}">📋 Скопировать все ссылки</button>
      ${iosSteps}${androidSteps}
    </div>`;
  }

  // ---------- Карточка «Обновление приложения» (шаг 4): кнопки под платформу ----------
  function tgPlatform() {
    try { return (tg && tg.platform) || ''; } catch (_) { return ''; }
  }

  function isWindowsClient() {
    const ua = (typeof navigator !== 'undefined' && navigator.userAgent) || '';
    return /Windows NT|Win64|WOW64/i.test(ua);
  }

  function connectCardHtml() {
    if (!me || !me.active || !me.connect_url) return '';
    const p = tgPlatform();
    const isIOS = p === 'ios';
    const isWin = isWindowsClient();
    let btns = '';
    if (isWin) {
      btns += `<button class="btn" data-open="${esc(me.connect_url)}">1. ⚡ Подключить в 1 клик</button>`;
      btns += `<button class="btn secondary" data-open="/static/downloads/Hiddify-Windows-Setup.exe">2. 🪟 Скачать Hiddify для Windows (.exe)</button>`;
      btns += `<button class="btn secondary" data-aivpn>🛡 Резерв AIVPN (маскировка под звонки)</button>`;
      btns += `<details class="win-reserve"><summary>Резервный ключ AIVPN и портативный клиент</summary>
        ${me.aivpn_uri
          ? `<div class="link-box" style="margin-top:10px"><span class="link-text">${esc(me.aivpn_uri)}</span><span class="copy" data-copy="${esc(me.aivpn_uri)}">копировать</span></div>`
          : '<p class="note" style="text-align:left;margin:10px 0 0">Ключ появится после первого запроса подписки на ноде с AIVPN.</p>'}
        <button class="btn secondary" style="margin-top:10px" data-open="/static/downloads/KOGateway-Windows.zip">⬇️ Скачать K.O. Gateway для Windows (.zip)</button>
      </details>`;
      if (me.windows_ps_command) {
        btns += `<details class="win-reserve"><summary>💻 Запуск через PowerShell без установки программ</summary>
          <p class="note" style="text-align:left;margin:10px 0 6px">Откройте PowerShell и вставьте команду: клиент скачается во временную папку, конфиг подтянется сам. Для полного TUN-режима запустите PowerShell от администратора.</p>
          <code class="ps-cmd">${esc(me.windows_ps_command)}</code>
          <button class="btn secondary" style="margin-top:8px" onclick="copyPs(this)">📋 Скопировать команду</button>
        </details>`;
      }
    } else if (isIOS) {
      btns += `<button class="btn" data-open="${esc(me.connect_url)}">1. ⚡ Подключить через Happ (App Store)</button>`;
      btns += `<button class="btn secondary" data-openflux>2. 🛡 Жёсткие белые списки (OpenFlux TestFlight)</button>`;
      btns += `<details class="ios-reserve"><summary>📞 Резерв при тотальной блокировке (Звонки WB Stream / Телемост)</summary>
        <div class="call-bridges-reserve" style="margin-top:8px">
          ${Object.entries(me.call_bridges || {}).map(([provider, link]) => {
            const label = provider === 'wbstream' ? 'WB Stream' : provider === 'telemost' ? 'Телемост' : 'VK Call';
            const icon = provider === 'wbstream' ? '📊' : provider === 'telemost' ? '📞' : '💬';
            return `<div class="row" style="margin:4px 0"><span class="k">${icon} ${label}</span><span class="v"><span class="link-text">${esc(link)}</span><span class="copy" data-copy="${esc(link)}">копировать</span></span></div>`;
          }).join('')}
          <p class="note" style="text-align:left;margin:6px 0 0">3 шага для iOS:</p>
          <ol style="text-align:left;margin:4px 0 0;padding-left:20px">
            <li>Скачайте <a href="${esc(me.whitelist_bypass_proxy_ipa || '')}" target="_blank" rel="noopener">whitelist-bypass-proxy.ipa</a> через AltStore / SideStore.</li>
            <li>Вставьте ссылку на звонок выше и нажмите GO.</li>
            <li>В Happ выберите профиль <b>CallBridge_iOS_SOCKS</b> (127.0.0.1:1080).</li>
          </ol>
        </div>
      </details>`;
    } else {
      btns += `<a class="btn secondary" href="/static/downloads/KOGateway-arm64-v8a.apk" download>1. 📲 Скачать KOGateway (.apk)</a>`;
      btns += `<button class="btn" data-open="${esc(me.connect_url)}">2. ⚡ Подключить в 1 клик</button>`;
      btns += `<details class="win-reserve"><summary>🛡 Резервный режим AIVPN (Маскировка под звонки)</summary>
        ${me.aivpn_uri
          ? `<div class="link-box" style="margin-top:10px"><span class="link-text">${esc(me.aivpn_uri)}</span><span class="copy" data-copy="${esc(me.aivpn_uri)}">копировать</span></div>
             <a class="btn secondary" style="margin-top:10px" href="kogateway://import?url=${encodeURIComponent(me.aivpn_uri)}">⚡ Импортировать AIVPN в K.O. Gateway</a>`
          : '<p class="note" style="text-align:left;margin:10px 0 0">Ключ появится после первого запроса подписки на ноде с AIVPN.</p>'}
      </details>`;
    }
    btns += `<button class="btn secondary" data-copy="${esc(me.sub_url || '')}">📋 Скопировать ссылку подписки</button>`;
    return `<div class="card" style="border-color:var(--accent,#e01e2b)">
      <h3>${isWin ? '🪟 Подключение Windows' : '🔄 Обновите приложение'}</h3>
      <p class="note" style="text-align:left;margin:0 0 6px">${isWin
        ? 'TUN работает с правами администратора, системный прокси — без них. DNS Windows перехватывается в обоих режимах, утечек нет.'
        : 'Все оплаченные дни сохраняются. Подключитесь в новом приложении в 1 клик:'}</p>
      ${btns}</div>`;
  }

  // Модалка OpenFlux (TestFlight + копирование персонального ключа)
  window.openFluxModal = function () {
    const uri = (me && me.openflux_uri) || '';
    const overlay = document.createElement('div');
    overlay.id = 'ofx-modal';
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:50;padding:20px';
    overlay.innerHTML = `<div class="card" style="max-width:400px;width:100%">
      <h3>🛡 OpenFlux (TestFlight)</h3>
      <p class="note" style="text-align:left">Резервный канал при жёстких белых списках — без российского сервера.</p>
      <a class="btn primary" href="https://apps.apple.com/app/testflight/id899247664" target="_blank" rel="noopener">🍎 Установить TestFlight</a>
      <a class="btn secondary" href="https://testflight.apple.com/join/BwnAcdus" target="_blank" rel="noopener">Принять приглашение OpenFlux</a>
      ${uri ? `<div class="link-box" style="margin-top:10px"><span class="link-text">${esc(uri)}</span><span class="copy" data-copy="${esc(uri)}">копировать</span></div>` : '<p class="note" style="text-align:left">Ключ OpenFlux появится после первого запроса подписки.</p>'}
      <button class="btn secondary" id="ofx-close" style="margin-top:12px">Закрыть</button>
    </div>`;
    document.body.appendChild(overlay);
    overlay.querySelector('#ofx-close').onclick = () => overlay.remove();
    overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
  };
  // Модалка WDTT для iOS: ссылка wdtt:// и приложение K.O. Gateway (в разработке/TestFlight).
  window.wdttModal = function () {
    const uri = (me && me.wdtt_uri) || '';
    const apps = window.__apps || {};
    const appUrl = apps.ios_kogateway || apps.ios_app || '';
    const overlay = document.createElement('div');
    overlay.id = 'wdtt-modal';
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:50;padding:20px';
    overlay.innerHTML = `<div class="card" style="max-width:400px;width:100%">
      <h3>🧩 WDTT для iOS</h3>
      <p class="note" style="text-align:left">Собственный протокол K.O. Gateway поверх VK TURN. Работает в приложении K.O. Gateway для iOS: добавьте подписку — WDTT-канал включится автоматически и встанет первым в auto-select.</p>
      ${uri
        ? `<div class="link-box" style="margin-top:10px"><span class="link-text">${esc(uri)}</span><span class="copy" data-copy="${esc(uri)}">копировать</span></div>`
        : '<p class="note" style="text-align:left">Ссылка WDTT появится после первого запроса подписки на ноде с WDTT.</p>'}
      ${appUrl
        ? `<a class="btn secondary" style="margin-top:10px" href="${esc(appUrl)}" target="_blank" rel="noopener">📲 Открыть K.O. Gateway для iOS</a>`
        : '<p class="note" style="text-align:left">Сборка для iOS выдаётся по приглашению — попросите ссылку в поддержке.</p>'}
      <p class="note" style="text-align:left">Happ и OpenFlux WDTT не понимают — это отдельный протокол. Happ остаётся основным, OpenFlux — резервом при жёстких белых списках.</p>
      <button class="btn secondary" id="wdtt-close" style="margin-top:12px">Закрыть</button>
    </div>`;
    document.body.appendChild(overlay);
    overlay.querySelector('#wdtt-close').onclick = () => overlay.remove();
    overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
  };
  // Модалка AIVPN (Android / Windows / Linux). На iOS скрыта — нет в App Store.
  window.aivpnModal = function () {
    const uri = (me && me.aivpn_uri) || '';
    const overlay = document.createElement('div');
    overlay.id = 'aivpn-modal';
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center;z-index:50;padding:20px';
    overlay.innerHTML = `<div class="card" style="max-width:400px;width:100%">
      <h3>🛡 Резерв AIVPN</h3>
      <p class="note" style="text-align:left">Канал маскируется под голосовые звонки — выживает там, где режут обычный трафик.</p>
      ${uri
        ? `<div class="link-box" style="margin-top:10px"><span class="link-text">${esc(uri)}</span><span class="copy" data-copy="${esc(uri)}">копировать</span></div>
           <a class="btn secondary" style="margin-top:10px" href="kogateway://import?url=${encodeURIComponent(uri)}">⚡ Импортировать AIVPN в K.O. Gateway</a>`
        : '<p class="note" style="text-align:left">Ключ появится после первого запроса подписки на ноде с AIVPN.</p>'}
      <button class="btn secondary" id="aivpn-close" style="margin-top:12px">Закрыть</button>
    </div>`;
    document.body.appendChild(overlay);
    overlay.querySelector('#aivpn-close').onclick = () => overlay.remove();
    overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
  };
  document.addEventListener('click', (e) => {
    const aiv = e.target.closest('[data-aivpn]');
    if (aiv) { window.aivpnModal(); return; }
    const ofx = e.target.closest('[data-openflux]');
    if (ofx) { window.openFluxModal(); return; }
    const tgl = e.target.closest('[data-tglink]');
    if (tgl && tg && tg.openTelegramLink) { tg.openTelegramLink(tgl.getAttribute('data-tglink')); return; }
    const op = e.target.closest('[data-open]');
    if (op && tg && tg.openLink) { tg.openLink(op.getAttribute('data-open'), { try_instant_view: false }); }
  });

  function planMeta(p) {
    const parts = [];
    if (p.days) parts.push(`${p.days} дн.`);
    parts.push(p.traffic_gb ? `${p.traffic_gb} ГБ` : 'безлимит');
    if (p.max_devices) parts.push(`до ${p.max_devices} устр.`);
    return parts.join(' · ');
  }

  async function plansHtml() {
    if (!plansData) plansData = await api('/api/plans');
    const planActions = (p) => `
      <div class="actions">
        <button class="btn sm" data-pay="${esc(p.id)}" data-method="yookassa">Оплатить</button>
      </div>`;
    const plans = plansData.plans || [];
    const rows = plans.map((p) => `
      <div class="plan">
        <div><div class="name">${esc(p.name)}</div><div class="desc">${esc(planMeta(p))}</div></div>
        <div class="price">
          <div class="rub">${p.price} ₽</div>
          ${planActions(p)}
        </div>
      </div>`).join('');
    const addons = (plansData.addons || []).map(p => `
      <div class="plan">
        <div><div class="name">➕ ${esc(p.name)}</div><div class="desc">${esc(p.description || `до ${p.max_devices} устройств, срок не меняется`)}</div></div>
        <div class="price">
          <div class="rub">+${p.price} ₽</div>
          ${planActions(p)}
        </div>
      </div>`).join('');
    return headHtml('Тарифы', 'Выберите подходящий план') +
      `<div class="card flush">${rows}</div>` +
      (addons ? `<h3 style="font-size:12px;text-transform:uppercase;letter-spacing:.6px;color:var(--hint);margin:16px 16px 0;font-weight:700">Больше устройств</h3><div class="card flush">${addons}</div>` : '') +
      appsHtml() +
      `<div class="card"><p class="note">Оплата: ЮKassa (карта/СБП). После оплаты доступ выдаётся автоматически. Лимит трафика есть только у пробного периода.</p></div>` +
      '';
  }

  async function refHtml() {
    const r = await api('/api/referrals');
    lastRefLink = r.link;
    return headHtml('Реферальная программа', `+${r.reward_days} дн. за приглашённого`) +
      `<div class="card">
        <h3>Ваша ссылка</h3>
        <div class="link-box"><span class="link-text">${esc(r.link)}</span><span class="copy" data-copy="${esc(r.link)}">копировать</span></div>
        <div class="row"><span class="k">Приглашено</span><span class="v">${r.count}</span></div>
        <div class="row"><span class="k">Партнёрский процент</span><span class="v">${r.percent || 0}%</span></div>
        <div class="row"><span class="k">Уровень</span><span class="v">${r.count >= 10 ? '🥇 Gold' : r.count >= 3 ? '🥈 Silver' : '🥉 Start'}</span></div>
        <button class="btn" style="margin-top:12px" onclick="shareRef()">📤 Отправить приглашение</button>
        <button class="btn secondary" onclick="copyLink(lastRefLink)">📋 Скопировать ссылку</button>
      </div>
      <div class="card"><p class="note">«Отправить» — выбор чатов внутри Telegram. «Скопировать» — ссылка в буфере обмена: вставьте в письмо или другой мессенджер.</p></div>`;
  }

  let lastRefLink = '';
  window.shareRef = function () {
    const tg = window.Telegram && window.Telegram.WebApp;
    const text = 'Присоединяйся к ' + (window.__brand || 'K.O. Gateway') + ' — стабильный доступ без VPN! Моя ссылка: ' + lastRefLink;
    const shareUrl = 'https://t.me/share/url?url=' + encodeURIComponent(lastRefLink) + '&text=' + encodeURIComponent(text);
    if (tg && tg.openTelegramLink) {
      tg.openTelegramLink(shareUrl);  // системный «Поделиться»: выбор пользователей и чатов
      if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred('light');
    } else if (navigator.share) {
      navigator.share({ title: window.__brand || 'K.O. Gateway', text, url: lastRefLink }).catch(() => {});
    } else {
      copy(lastRefLink);
      toast('Ссылка скопирована — отправьте её вручную');
    }
  };

  let instrData = null;
  async function getInstr() {
    if (!instrData) instrData = await api('/api/v1/instructions');
    return instrData;
  }

  function platformLinksHtml(p) {
    let links = '';
    if (p.app_url) {
      links += `<p><a class="btn secondary" href="${esc(p.app_url)}" target="_blank" rel="noopener">${esc(p.app_label || 'Скачать приложение')}</a></p>`;
    }
    (p.links || []).forEach((l) => {
      links += `<p><a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.label)}</a></p>`;
    });
    return links;
  }

  function platformStepsHtml(p) {
    return (p.steps || []).map((s, i) => s.img
      ? `<figure class="instr-step">
          <img src="${esc(s.img)}" alt="${esc(s.caption)}" loading="lazy">
          <figcaption><b>${i + 1}.</b> ${esc(s.caption)}</figcaption>
        </figure>`
      : `<p class="instr-text"><b>${i + 1}.</b> ${esc(s.caption)}</p>`).join('');
  }

  function fallbackPlatforms() {
    const a = window.__apps || {};
    return [
      { key: 'android', title: '🤖 Android', app_url: a.android, app_label: 'Скачать Rawline (APK)' },
      { key: 'ios', title: '🍎 iOS', app_url: a.happ, app_label: 'Happ (App Store)' },
      { key: 'windows', title: '🪟 Windows', app_url: a.windows, app_label: 'Скачать PWDTT (EXE)' },
    ];
  }

  // Экран «Инструкция»: сначала выбор устройства. По тапу на устройство
  // открывается отдельная «вкладка» (view help:<device>) с его инструкцией —
  // оттуда есть кнопка «Назад» на случай промаха.
  async function helpHtml() {
    let data = null;
    try { data = await getInstr(); } catch (e) { /* фолбэк ниже */ }
    const platforms = (data && data.platforms && data.platforms.length) ? data.platforms : fallbackPlatforms();
    const cards = platforms.map((p) => `
      <button class="card dev-card" data-dev="${esc(p.key)}">
        <h3>${esc(p.title)}</h3>
        <span class="note">${esc(p.app_label || 'Пошаговая инструкция')}</span>
        <span class="btn secondary sm" style="margin-top:10px">Открыть инструкцию →</span>
      </button>`).join('');
    return headHtml('Инструкция', 'Выберите ваше устройство') +
      `<div class="card"><p class="note" style="margin:0">Выберите устройство — откроется отдельная вкладка с пошаговой инструкцией для него. Если выбрали не то устройство — нажмите «Назад» и выберите другое.</p></div>` +
      cards +
      `<div class="card"><h3>🛡 Ручной резерв (reserve-manual)</h3>
        <p class="note" style="text-align:left">Если основной канал не работает, откройте приложение → группа <b>reserve-manual</b> → выберите TrustTunnel, S3 Bypass, AmneziaWG, AnyTLS, MRTT/FreeTurn или DNS-туннель (SlipStream/DNSTT). Эти каналы медленнее, но проходят при жёстких белых списках.</p></div>
      <div class="card"><h3>🏦 Банки и маркетплейсы</h3>
        <p class="note" style="text-align:left">Сбербанк, Т-Банк, Озон, Wildberries, Госуслуги и домены <b>.ru/.рф/.su</b> идут напрямую, минуя VPN, и резолвятся через Яндекс DNS <b>77.88.8.8</b>. Свои сайты можно добавить на главной в «Мои сайты без VPN».</p></div>` +
      `<div class="card" id="feedback-card">
        <h3>Оцените приложение</h3>
        <p class="note" style="margin:0 0 10px">Одно нажатие — и мы увидим, где болит. Ниже 4 баллов карточка сразу уходит инженеру.</p>
        <div class="fb-stars" id="fb-stars" role="group" aria-label="Оценка приложения">
          ${[1, 2, 3, 4, 5].map((n) => `<button type="button" data-star="${n}" aria-label="${n} из 5">★</button>`).join('')}
        </div>
        <textarea class="inp" id="fb-comment" rows="2" maxlength="1000" placeholder="Что улучшить? Необязательно"></textarea>
        <button class="btn secondary" id="fb-send" onclick="sendFeedback(this)">Отправить оценку</button>
      </div>`;
  }

  let fbRating = 0;
  window.fbPick = function (n) {
    fbRating = n;
    document.querySelectorAll('#fb-stars button').forEach((b) => {
      b.classList.toggle('on', Number(b.dataset.star) <= n);
    });
  };
  document.addEventListener('click', (e) => {
    const star = e.target.closest('#fb-stars [data-star]');
    if (star) window.fbPick(Number(star.dataset.star));
  });
  window.sendFeedback = async function (btn) {
    if (!fbRating) { toast('Выберите оценку от 1 до 5'); return; }
    const box = document.getElementById('fb-comment');
    const comment = box ? box.value.trim() : '';
    if (btn) btn.disabled = true;
    try {
      await api('/api/v1/feedback', {
        method: 'POST',
        body: JSON.stringify({ rating: fbRating, comment }),
      });
      toast('Спасибо! Оценка отправлена');
      if (box) box.value = '';
      fbRating = 0;
      document.querySelectorAll('#fb-stars button').forEach((b) => b.classList.remove('on'));
    } catch (e) {
      toast(e.message || 'Не удалось отправить');
    } finally {
      if (btn) btn.disabled = false;
    }
  };

  async function helpDeviceHtml(key) {
    let data = null;
    try { data = await getInstr(); } catch (e) { data = null; }
    const p = ((data && data.platforms) || []).find((x) => x.key === key);
    if (!p) return helpHtml();
    return `<button class="btn secondary" data-back>← Назад к выбору устройства</button>` +
      headHtml(p.title, (data && (data.intro_plain || data.intro)) || `Подключение к ${window.__brand || 'K.O. Gateway'}`) +
      `<div class="card"><h3>${esc(p.title)}</h3>
        <p>${p.intro}</p>${platformLinksHtml(p)}${platformStepsHtml(p)}</div>`;
  }

  // ---------- админ-панель (только для ADMIN_IDS) ----------

  let adminPollTimer = null;
  function adminPoll() {
    clearInterval(adminPollTimer);
    adminPollTimer = setInterval(async () => {
      if (view !== 'admin') { clearInterval(adminPollTimer); return; }
      try {
        const d = await api('/api/v1/admin/installs');
        if (!d.install_running) clearInterval(adminPollTimer);
        render();
      } catch (e) { /* молча */ }
    }, 10000);
  }

  async function adminHtml() {
    let d, adm, st;
    try {
      d = await api('/api/v1/admin');
      adm = await api('/api/v1/admin/admins');
      st = await api('/api/v1/admin/settings');
    } catch (e) {
      return headHtml('Админ-панель', '') +
        `<div class="card"><p class="note">${esc(e.message)}</p></div>`;
    }
    const s = d.stats || {};
    const servers = (d.servers || []).map((srv) => `
      <div class="row"><span class="k">#${srv.id} ${esc(srv.name)}</span>
        <span class="v">${esc(srv.base_url)} · 👤 ${srv.active_users}/${d.server_max_users}</span></div>`).join('')
      || '<p class="note">Серверов пока нет — добавьте первый ниже.</p>';
    const ico = (st) => st === 'running' ? '⏳' : (st === 'done' ? '✅' : '⚠️');
    const installs = (d.installs || []).map((i) => `
      <div class="row"><span class="k">${ico(i.status)} #${i.id} ${esc(i.name)} (${esc(i.host)})</span>
        <span class="v">${esc(i.detail || i.status)}</span></div>`).join('')
      || '<p class="note">Установок пока нет.</p>';
    const srcLabel = { env: 'конфиг', manual: 'по ID', invite: 'по ссылке' };
    const myId = me ? (me.id || me.telegram_id || 0) : 0;
    const admins = (adm.admins || []).map((a) => `
      <div class="row"><span class="k">${a.telegram_id} <small>(${esc(srcLabel[a.source] || a.source)})</small></span>
        <span class="v">${(a.source !== 'env' && a.telegram_id !== myId)
          ? `<button class="btn" style="padding:4px 10px;font-size:12px" data-adm-remove="${a.telegram_id}">снять</button>`
          : ''}</span></div>`).join('')
      || '<p class="note">Админов пока нет.</p>';
    const invites = (adm.invites || []).map((i) => `
      <div class="row"><span class="k" style="word-break:break-all;font-size:12px">${esc(i.url)}</span>
        <span class="v">${i.used ? '✅ использовано'
          : `<button class="btn" style="padding:4px 10px;font-size:12px" data-inv-revoke="${esc(i.code)}">отозвать</button>`}</span></div>`).join('')
      || '<p class="note">Ссылок-приглашений нет.</p>';
    return headHtml('Админ-панель', 'Серверы и статистика') +
      `<div class="card"><h3>📊 Статистика</h3>
        <div class="row"><span class="k">Клиентов</span><span class="v">${s.customers ?? 0} (активных ${s.active ?? 0})</span></div>
        <div class="row"><span class="k">Оплачено платежей</span><span class="v">${s.paid ?? 0}</span></div>
        <div class="row"><span class="k">Выручка</span><span class="v">${s.revenue ?? 0} ₽</span></div></div>
       <div class="card"><h3>🖥 Серверы (лимит ${d.server_max_users} на панель)</h3>${servers}
        <p class="note">Новые клиенты распределяются на наименее загруженный сервер.</p></div>
       <div class="card"><h3>➕ Добавить сервер (автоустановка панели по SSH)</h3>
        <input id="srv_name" class="inp" placeholder="Имя сервера (например, de2)" autocomplete="off">
        <input id="srv_host" class="inp" placeholder="IP-адрес сервера" autocomplete="off">
        <input id="srv_port" class="inp" placeholder="Порт SSH" value="22" inputmode="numeric" autocomplete="off">
        <input id="srv_user" class="inp" placeholder="Логин SSH (обычно root)" autocomplete="off">
        <input id="srv_pass" class="inp" type="password" placeholder="Пароль SSH" autocomplete="off">
        <button class="btn" style="margin-top:10px" onclick="adminAddServer(this)">🚀 Установить панель на сервер</button>
        <p class="note" style="margin-top:8px">Установка занимает 2–10 минут: панель скачается, поднимется, сменятся дефолтные логин/пароль, выставится лимит. Логин и пароль панели покажутся в списке установок.</p></div>
       <div class="card"><h3>⚡ Авто-деплой ноды (фон + прогресс)</h3>
        <input id="prov_host" class="inp" placeholder="IP новой ноды" autocomplete="off">
        <input id="prov_name" class="inp" placeholder="Имя ноды (например, de3)" autocomplete="off">
        <input id="prov_domain" class="inp" placeholder="Домен для SNI" value="example.com" autocomplete="off">
        <input id="prov_pass" class="inp" type="password" placeholder="Пароль SSH" autocomplete="off">
        <button class="btn" style="margin-top:10px" onclick="adminProvision(this)">🚀 Запустить деплой</button>
        <div class="prov-box" id="prov_box" hidden>
          <div class="prov-track"><div class="prov-fill" id="prov_fill" style="width:0%"></div></div>
          <p class="note" id="prov_note" style="margin:6px 0 0"></p>
        </div></div>
       <div class="card"><h3>Установки серверов</h3>${installs}</div>
       <div class="card"><h3>📞 VK-звонки (хеши)</h3>
        <p class="note">Новым клиентам сразу выдаётся по 4 VK-вызова (vk_hash) с ротацией VK-аккаунтов; панель ограничивает максимум в 4 на профиль. Кнопка ниже добивает хеши до 4 всем старым активным клиентам (работает фоном, результат — в логе бота).</p>
        <button class="btn" style="margin-top:8px" onclick="adminBackfillVk(this)">🔄 Добить VK-хеши до 4 у всех клиентов</button>
        <p class="note" id="vk_backfill_note" style="margin-top:8px"></p></div>
       <div class="card"><h3>👮 Администраторы</h3>${admins}
        <input id="adm_id" class="inp" placeholder="Telegram ID нового админа" inputmode="numeric" autocomplete="off" style="margin-top:8px">
        <button class="btn" style="margin-top:8px" onclick="adminAddAdmin(this)">➕ Назначить администратора по ID</button>
        <button class="btn" style="margin-top:8px" onclick="adminCreateInvite(this)">🔗 Создать ссылку-приглашение</button>
        <p class="note" style="margin-top:8px">Ссылка вида t.me/бот?start=admin_… — открывший её в боте становится администратором (одноразовая).</p>
        <h4 style="margin-top:10px">Ссылки-приглашения</h4>${invites}</div>
       <div class="card"><h3>⚙️ Настройки</h3>
        <p class="note">🪟 Ссылка на приложение <b>PWDTT</b> (Windows) — попадает в подписку, инструкции и на сайт. Пустое поле — сброс на дефолт.</p>
        <input id="win_url" class="inp" value="${esc(st.app_windows_url || '')}" placeholder="https://…/pwdtt-client-windows-amd64.exe" autocomplete="off" style="margin-top:8px">
        <button class="btn" style="margin-top:8px" onclick="adminSaveWindows(this)">💾 Сохранить ссылку PWDTT</button></div>`;
  }

  let provTimer = null;
  window.adminProvision = async function (btn) {
    const host = (document.getElementById('prov_host').value || '').trim();
    const name = (document.getElementById('prov_name').value || '').trim();
    const domain = (document.getElementById('prov_domain').value || 'example.com').trim();
    const password = (document.getElementById('prov_pass').value || '').trim();
    if (!host) { toast('Укажите IP ноды'); return; }
    btn.disabled = true;
    try {
      const r = await api('/api/v1/admin/nodes/provision', {
        method: 'POST',
        body: JSON.stringify({
          host, name: name || null, domain, password: password || null,
          async_mode: true,
        }),
      });
      const box = document.getElementById('prov_box');
      if (box) box.hidden = false;
      toast('Деплой запущен');
      pollProvision(r.task_id);
    } catch (e) { toast(e.message); btn.disabled = false; }
  };

  function pollProvision(taskId) {
    clearInterval(provTimer);
    const tick = async () => {
      try {
        const s = await api('/api/v1/admin/nodes/provision-status/' + encodeURIComponent(taskId));
        const fill = document.getElementById('prov_fill');
        const note = document.getElementById('prov_note');
        if (fill) fill.style.width = (s.percent || 0) + '%';
        if (note) note.textContent = (s.stage || '') + ' · ' + (s.percent || 0) + '%';
        if (s.status === 'done' || s.status === 'failed') {
          clearInterval(provTimer);
          toast(s.status === 'done' ? '✅ Нода развёрнута' : '⚠️ Деплой не удался');
          render();
        }
      } catch (e) {
        clearInterval(provTimer);
        toast(e.message);
      }
    };
    tick();
    provTimer = setInterval(tick, 3000);
  }

  window.adminAddServer = async function (btn) {
    btn.disabled = true; btn.textContent = '⏳ Запускаем…';
    const body = {
      name: document.getElementById('srv_name').value.trim(),
      host: document.getElementById('srv_host').value.trim(),
      ssh_port: parseInt(document.getElementById('srv_port').value, 10) || 22,
      ssh_user: document.getElementById('srv_user').value.trim(),
      ssh_password: document.getElementById('srv_pass').value,
    };
    try {
      await api('/api/v1/admin/servers', { method: 'POST', body: JSON.stringify(body) });
      toast('🚀 Установка запущена (2–10 минут)');
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred('success');
      render();
    } catch (e) {
      toast(e.message);
      btn.disabled = false; btn.textContent = '🚀 Установить панель на сервер';
    }
  };

  window.adminAddAdmin = async function (btn) {
    btn.disabled = true;
    const id = parseInt((document.getElementById('adm_id').value || '').trim(), 10);
    try {
      if (!Number.isInteger(id) || id <= 0) throw new Error('Укажите положительный Telegram ID');
      await api('/api/v1/admin/admins', { method: 'POST', body: JSON.stringify({ telegram_id: id }) });
      toast('👮 Администратор назначен');
      render();
    } catch (e) {
      toast(e.message);
      btn.disabled = false;
    }
  };

  window.adminCreateInvite = async function (btn) {
    btn.disabled = true;
    try {
      const r = await api('/api/v1/admin/invites', { method: 'POST', body: '{}' });
      copy(r.url);
      toast('🔗 Ссылка-приглашение создана и скопирована');
      render();
    } catch (e) {
      toast(e.message);
      btn.disabled = false;
    }
  };

  window.adminRemoveAdmin = async function (id) {
    try {
      await api('/api/v1/admin/admins/remove', { method: 'POST', body: JSON.stringify({ telegram_id: parseInt(id, 10) }) });
      toast('Администратор снят');
      render();
    } catch (e) { toast(e.message); }
  };

  window.adminRevokeInvite = async function (code) {
    try {
      await api('/api/v1/admin/invites/revoke', { method: 'POST', body: JSON.stringify({ code: String(code) }) });
      toast('Приглашение отозвано');
      render();
    } catch (e) { toast(e.message); }
  };

  window.adminSaveWindows = async function (btn) {
    btn.disabled = true;
    const url = (document.getElementById('win_url').value || '').trim();
    try {
      const r = await api('/api/v1/admin/settings', { method: 'POST', body: JSON.stringify({ app_windows_url: url }) });
      toast(r.reset ? '↩️ Сброшено на ссылку по умолчанию' : '💾 Ссылка PWDTT сохранена');
      render();
    } catch (e) {
      toast(e.message);
      btn.disabled = false;
    }
  };

  window.adminBackfillVk = async function (btn) {
    btn.disabled = true; btn.textContent = '⏳ Запущено…';
    const note = document.getElementById('vk_backfill_note');
    try {
      const r = await api('/api/v1/admin/backfill-vk', { method: 'POST', body: '{}' });
      if (note) note.textContent = '✅ Задача запущена: всем активным клиентам добьются хеши до ' + (r.target || 4) + '. Результат — в логе бота.';
      toast('🔄 Бэкфилл VK-хешей запущен');
    } catch (e) {
      btn.disabled = false; btn.textContent = '🔄 Добить VK-хеши до 4 у всех клиентов';
      if (note) note.textContent = '⚠️ ' + e.message;
      toast(e.message);
    }
  };

  // Автообновление подписки каждые 30 минут: подтягиваем свежие ссылки
  // (/api/me -> links) и молча перерисовываем главный экран, если ссылка изменилась.
  const SUB_REFRESH_MS = 30 * 60 * 1000;
  let subRefreshTimer = null;
  function startSubAutoRefresh() {
    if (subRefreshTimer) return;
    subRefreshTimer = setInterval(async () => {
      try {
        const fresh = await api('/api/me');
        const oldLinks = JSON.stringify(me && me.links || {});
        const newLinks = JSON.stringify(fresh && fresh.links || {});
        me = fresh;
        if (newLinks !== oldLinks) {
          toast('🔗 Ссылка подключения обновлена');
          if (view === 'home') render();
        }
      } catch (_) { /* тихо игнорируем — следующая попытка через 30 мин */ }
    }, SUB_REFRESH_MS);
    // пока приложение открыто в фоне, setInterval может троттлиться — будим и на возврат в таб
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && subRefreshTimer) { /* один ручной тик при возврате */ }
    });
  }

  async function render() {
    app.classList.remove('view-enter');
    try {
      let html;
      if (view === 'home') html = homeHtml() + controlsHtml();
      else if (view === 'plans') html = await plansHtml() + plansCtorHtml();
      else if (view === 'ref') html = await refHtml() + await familyHtml();
      else if (view === 'help') html = await helpHtml();
      else if (view.startsWith('help:')) html = await helpDeviceHtml(view.slice(5));
      else if (view === 'admin') { html = await adminHtml() + await adminExtrasHtml(); adminPoll(); }
      app.innerHTML = `<div class="view-enter">${html}</div>`;
      if (view === 'plans' && window.loadAutoRenew) window.loadAutoRenew();
      renderNav();
    } catch (e) {
      app.innerHTML = `<div class="view-enter"><div class="card">
        <div class="hero-title">Что-то пошло не так</div>
        <div class="hero-sub" style="color:var(--hint)">${esc(e.message)}</div>
        <button class="btn" onclick="render()">🔄 Повторить</button></div></div>`;
      renderNav();
    }
  }

  window.go = function (v) {
    if (v === view) { scrollTop(); return; }
    view = v;
    if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred('light');
    scrollTop();
    render();
  };

  window.claimTrial = async function (btn) {
    btn.disabled = true; btn.textContent = '⏳ Активируем…';
    try {
      const r = await api('/api/trial', { method: 'POST', body: '{}' });
      toast('🎁 Пробный период активирован!');
      me = await api('/api/me');
      render();
    } catch (e) {
      toast(e.message);
      btn.disabled = false; btn.textContent = '🎁 Пробный период';
    }
  };

  window.pay = async function (planId, method, btn) {
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = '⏳';
    try {
      const r = await api('/api/pay/' + method, { method: 'POST', body: JSON.stringify({ plan_id: planId }) });
      if (tg) tg.openLink(r.url);
      else window.open(r.url, '_blank');
      toast('Завершите оплату и вернитесь в приложение');
      // после возврата из оплаты — проверим статус
      if (method === 'yookassa') pollPayment();
    } catch (e) {
      toast(e.message);
      btn.disabled = false; btn.textContent = orig;
    }
  };

  async function pollPayment() {
    for (let i = 0; i < 20; i++) {
      await new Promise(r => setTimeout(r, 3000));
      try {
        await api('/api/check_payment', { method: 'POST', body: '{}' });
        me = await api('/api/me');
        if (me.has_subscription && me.active) {
          toast('✅ Оплата прошла! Подписка активна');
          view = 'home';
          render();
          return;
        }
      } catch (e) { /* retry */ }
    }
  }

  // ---------- boot ----------
  (async function boot() {
    // Скелетоны на время загрузки данных
    app.innerHTML = skeletonHtml();
    renderNav();
    // Ждём initData: при открытии из меню чатов Telegram отдаёт его
    // с небольшой задержкой — авторизация должна пройти автоматически.
    const initData = await waitForInitData(4000);
    if (!initData && !tg) {
      // Обычный браузер (сайт K.O. Gateway): авторизация по сессионной куке сайта.
      try {
        await auth();
        me = await api('/api/me');
        render();
        return;
      } catch (e) {
        // Нет сессии — экран входа на сайт (Telegram / Email OTP).
        const bot = window.__botUrl || 'https://t.me/KO_Gateway_bot';
        app.innerHTML = `<div class="view-enter"><div class="card">
          <div class="hero-title">Вход</div>
          <div class="hero-sub" style="color:var(--hint)">Войдите, чтобы увидеть подписку, ссылки для подключения и настройки.</div>
          <p style="margin-top:1.2rem"><a class="btn" href="/login/telegram">🔐 Войти через Telegram</a></p>
          <div class="card" style="background:transparent;border-color:var(--border);padding:12px;margin-top:12px">
            <h3 style="margin-bottom:8px">✉️ Вход по email</h3>
            <input id="otp_email" class="inp" type="email" placeholder="you@example.com" autocomplete="email">
            <button class="btn secondary" style="margin-top:8px" onclick="requestOtp(this)">Получить код</button>
            <div id="otp_step" style="display:none;margin-top:10px">
              <input id="otp_code" class="inp" inputmode="numeric" maxlength="6" placeholder="6-значный код">
              <button class="btn" style="margin-top:8px" onclick="verifyOtp(this)">Подтвердить и войти</button>
            </div>
          </div>
          <p><a class="btn secondary" href="${esc(bot)}" target="_blank" rel="noopener">Открыть бота в Telegram</a></p>
          <button class="btn secondary" onclick="location.reload()">🔄 Повторить</button></div></div>`;
        renderNav();
        return;
      }
    }
    if (!initData) {
      const bot = window.__botUrl || 'https://t.me/KO_Gateway_bot';
      const site = window.__siteUrl || '';
      app.innerHTML = `<div class="view-enter"><div class="card">
        <div class="hero-title">Откройте приложение в Telegram</div>
        <div class="hero-sub" style="color:var(--hint)">Это приложение работает только внутри Telegram:
          нажмите кнопку «Открыть приложение» в боте или в меню чатов — здесь появятся подписка,
          ссылки для подключения и настройки.</div>
        <p style="margin-top:1.2rem"><a class="btn" href="${esc(bot)}" target="_blank" rel="noopener">Открыть бота в Telegram</a></p>
        ${site ? `<p><a class="btn secondary" href="${esc(site)}" target="_blank" rel="noopener">🌐 Сайт K.O. Gateway</a></p>` : ''}
        <button class="btn secondary" onclick="location.reload()">🔄 Повторить</button></div></div>`;
      renderNav();
      return;
    }
    try {
      await auth();
      me = await api('/api/me');
      render();
      startSubAutoRefresh();
    } catch (e) {
      // Временная ошибка (сеть/5xx) — пробуем ещё пару раз автоматически.
      const transient = /HTTP 5|network|timeout|Failed to fetch/i.test(String(e && e.message));
      if (transient) {
        for (let i = 0; i < 2; i++) {
          await new Promise((r) => setTimeout(r, 800 * (i + 1)));
          try {
            await auth();
            me = await api('/api/me');
            render();
            return;
          } catch (_) { /* повторяем */ }
        }
      }
      const bot = window.__botUrl || 'https://t.me/KO_Gateway_bot';
      app.innerHTML = `<div class="view-enter"><div class="card">
        <div class="hero-title">Не удалось авторизоваться</div>
        <div class="hero-sub" style="color:var(--hint)">${esc(e.message)}</div>
        <p class="note">Откройте приложение через кнопку в боте или через меню чатов.</p>
        <p><a class="btn" href="${esc(bot)}" target="_blank" rel="noopener">Открыть бота в Telegram</a></p>
        <button class="btn secondary" onclick="location.reload()">🔄 Повторить</button></div></div>`;
      renderNav();
    }
  })();

  // ================= Stage 4: управление, семья, конструктор, админка =================
  window.render = render;

  window.requestOtp = async function (btn) {
    const input = document.getElementById('otp_email');
    const email = input ? input.value.trim() : '';
    if (!email) { toast('Введите email'); return; }
    btn.disabled = true;
    try {
      const r = await fetch('/api/v1/auth/email/otp/send', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status));
      const step = document.getElementById('otp_step');
      if (step) step.style.display = 'block';
      if (data.debug_code) {
        const code = document.getElementById('otp_code');
        if (code) code.value = data.debug_code;
        toast('SMTP не настроен, код подставлен автоматически');
      } else {
        toast('Код отправлен на ' + email);
      }
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };

  window.verifyOtp = async function (btn) {
    const email = (document.getElementById('otp_email') || {}).value || '';
    const code = (document.getElementById('otp_code') || {}).value || '';
    if (!code.trim()) { toast('Введите код'); return; }
    btn.disabled = true;
    try {
      const r = await fetch('/api/v1/auth/email/otp/verify', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), code: code.trim() }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status));
      token = data.token || '';
      if (token) sessionStorage.setItem('wdtt_token', token);
      me = await api('/api/me');
      view = 'home';
      render();
      toast('Вход выполнен');
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };

  function controlsHtml() {
    if (!me) return '';
    const paused = !!me.is_paused;
    return `<div class="card"><h3>⚙ Управление доступом</h3>
      <div class="ctrl-grid">
        <button class="btn secondary" onclick="ctl('${paused ? 'resume' : 'pause'}')">${paused ? '▶️ Продолжить' : '❄️ Пауза'}</button>
        <button class="btn secondary" onclick="ctl('promise')">⏳ Обещанный платёж</button>
        <button class="btn secondary" onclick="ctl('repair')">🛠 Починить связь</button>
        <button class="btn secondary" onclick="ctl('devices/reset')">🔄 Сбросить устройства</button>
      </div>
      <div class="toggle-row"><div>🪫 Экономный режим<br><small class="note">меньше фоновых обновлений</small></div>
        <label class="switch"><input type="checkbox" ${me.low_data_mode ? 'checked' : ''} onchange="setLowData(this.checked)"><span></span></label></div>
      <div class="toggle-row"><div>🧠 Режим эксперта<br><small class="note">сырые параметры и диагностика</small></div>
        <label class="switch"><input type="checkbox" ${me.expert_mode ? 'checked' : ''} onchange="setExpertMode(this.checked)"><span></span></label></div>
      <div class="ctrl-grid">
        <button class="btn secondary" onclick="editDomains()">🌐 Сайты без VPN</button>
        <button class="btn secondary" onclick="linkEmail()">✉️ Email (+2 дня)</button>
      </div>
      <button class="btn secondary" style="margin-top:8px" onclick="enablePush(this)">🔔 Включить экстренные уведомления<br><small class="note">доставка ключей при блокировках</small></button>
      <button class="btn secondary" style="margin-top:8px;color:#ff6b6b" onclick="deleteAccount()">🗑 Удалить аккаунт</button>
      <a class="btn secondary" style="margin-top:8px" href="/sos?token=${encodeURIComponent(me.sub_token || '')}">🆘 Аварийная оплата</a>
    </div>`;
  }

  window.ctl = async function (kind) {
    try {
      const r = await api('/api/v1/' + kind, { method: 'POST', body: '{}' });
      if (r && r.sub_token && me) { me.sub_token = r.sub_token; }
      toast(r && r.message ? r.message : 'Готово');
      if (window.haptic) window.haptic('success');
    } catch (e) { toast(e.message); if (window.haptic) window.haptic('error'); }
    try { me = await api('/api/me'); render(); } catch (_) { render(); }
  };

  window.setLowData = async function (enabled) {
    try {
      await api('/api/v1/settings/low-data', { method: 'POST', body: JSON.stringify({ enabled }) });
      if (me) me.low_data_mode = enabled;
      toast(enabled ? 'Экономный режим включён' : 'Экономный режим выключен');
    } catch (e) { toast(e.message); }
  };

  window.setExpertMode = async function (enabled) {
    try {
      await api('/api/v1/settings/expert', { method: 'POST', body: JSON.stringify({ enabled }) });
      if (me) me.expert_mode = enabled;
      toast(enabled ? 'Режим эксперта включён' : 'Режим эксперта выключен');
    } catch (e) { toast(e.message); }
  };

  function urlBase64ToUint8Array(value) {
    const padding = '='.repeat((4 - (value.length % 4)) % 4);
    const base64 = (value + padding).replace(/-/g, '+').replace(/_/g, '/');
    const raw = atob(base64);
    const output = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) output[i] = raw.charCodeAt(i);
    return output;
  }

  function isIosSafari() {
    const ua = navigator.userAgent || '';
    const ios = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    if (!ios) return false;
    const standalone = window.navigator.standalone === true ||
      (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
    return { ios: true, standalone: !!standalone };
  }

  window.enablePush = async function (btn) {
    const ios = isIosSafari();
    if (ios && !ios.standalone) {
      // На iOS push работает только из установленного на «Домой» PWA.
      toast('На iPhone: «Поделиться» → «На экран Домой», затем откройте приложение с иконки');
      return;
    }
    if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
      toast(ios ? 'Откройте приложение с иконки на экране «Домой»' : 'Браузер не поддерживает Web Push');
      return;
    }
    btn.disabled = true;
    try {
      const cfg = await api('/api/v1/push/vapid-public-key');
      if (!cfg.enabled || !cfg.public_key) throw new Error('Экстренные уведомления не настроены на сервере');
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') throw new Error('Разрешение на уведомления не выдано');
      let registration = await navigator.serviceWorker.register('/static/sw.js').catch(() => null);
      if (!registration) registration = await navigator.serviceWorker.ready;
      let subscription = await registration.pushManager.getSubscription();
      if (!subscription) {
        subscription = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(cfg.public_key),
        });
      }
      const raw = subscription.toJSON();
      await api('/api/v1/push/subscribe', {
        method: 'POST',
        body: JSON.stringify({
          endpoint: raw.endpoint,
          p256dh: raw.keys.p256dh,
          auth: raw.keys.auth,
        }),
      });
      btn.textContent = '🔔 Экстренные уведомления включены';
      toast('Экстренные уведомления включены');
    } catch (e) {
      btn.disabled = false;
      toast(e.message);
    }
  };

  window.editDomains = async function () {
    const current = (me && me.custom_direct_domains) || [];
    const raw = prompt('Домены без VPN (через запятую, до 20):', current.join(', '));
    if (raw === null) return;
    const domains = raw.split(',').map((x) => x.trim()).filter(Boolean);
    try {
      const r = await api('/api/v1/settings/custom-direct', { method: 'POST', body: JSON.stringify({ domains }) });
      if (me) me.custom_direct_domains = r.domains;
      toast('Сохранено: ' + r.domains.length + ' доменов');
    } catch (e) { toast(e.message); }
  };

  window.linkEmail = async function () {
    const email = prompt('Введите email для входа и уведомлений:');
    if (!email) return;
    try {
      const r = await api('/api/v1/email/link', { method: 'POST', body: JSON.stringify({ email }) });
      toast(r.bonus_days ? 'Email привязан, +' + r.bonus_days + ' дня' : 'Email привязан');
      me = await api('/api/me'); render();
    } catch (e) { toast(e.message); }
  };

  window.deleteAccount = async function () {
    if (!confirm('Удалить аккаунт и все семейные ссылки? Платежи останутся в бухгалтерии.')) return;
    if (!confirm('Точно удалить? Восстановить доступ можно только новой оплатой.')) return;
    try {
      await api('/api/v1/account', { method: 'DELETE' });
      sessionStorage.removeItem('wdtt_token');
      toast('Аккаунт удалён');
      setTimeout(() => location.reload(), 700);
    } catch (e) { toast(e.message); }
  };

  // ---------- Бонусы и семья ----------
  async function familyHtml() {
    let data;
    try { data = await api('/api/v1/family'); } catch (_) { return ''; }
    const links = data.links || [];
    const rows = links.map((l) => `<div class="row"><span class="k">👨‍👩‍👧 ${esc(l.label || 'Семейная ссылка')}</span>
      <span class="v"><button class="btn secondary sm" data-copy="${esc(l.url || '')}">копировать</button>
      <button class="btn secondary sm" onclick="familyDelete(${l.id})">удалить</button></span></div>`).join('')
      || '<p class="note">Семейных ссылок пока нет.</p>';
    return `<div class="card"><h3>👨‍👩‍👧 Семья — ${links.length} из ${data.limit}</h3>
      ${rows}
      <input id="fam_label" class="inp" placeholder="Подпись (например, «Мама iPhone»)" autocomplete="off" style="margin-top:10px">
      <button class="btn" style="margin-top:8px" onclick="familyCreate(this)">➕ Создать семейную ссылку</button>
      <p class="note">Каждая ссылка — отдельное устройство в рамках лимита тарифа.</p></div>`;
  }

  window.familyCreate = async function (btn) {
    btn.disabled = true;
    try {
      const label = (document.getElementById('fam_label') || {}).value || '';
      await api('/api/v1/family', { method: 'POST', body: JSON.stringify({ label }) });
      toast('Ссылка создана');
      render();
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };

  window.familyDelete = async function (id) {
    if (!confirm('Удалить семейную ссылку?')) return;
    try { await api('/api/v1/family/' + id, { method: 'DELETE' }); render(); }
    catch (e) { toast(e.message); }
  };

  // ---------- Конструктор тарифа ----------
  function plansCtorHtml() {
    return `<div class="card"><h3>🧩 Свой тариф</h3>
      <div class="row"><span class="k">Срок</span><span class="v"><b id="ctor_months">1</b> мес.</span></div>
      <input type="range" id="ctor_m" min="1" max="12" value="1" style="width:100%" oninput="document.getElementById('ctor_months').textContent=this.value">
      <div class="row"><span class="k">Устройства</span><span class="v"><b id="ctor_devices">1</b></span></div>
      <input type="range" id="ctor_d" min="1" max="10" value="1" style="width:100%" oninput="document.getElementById('ctor_devices').textContent=this.value">
      <input id="ctor_promo" class="inp" placeholder="Промокод (если есть)" autocomplete="off" style="margin-top:8px">
      <select id="ctor_method" class="inp" style="margin-top:8px">
        <option value="yookassa">СБП / Карта (ЮKassa)</option>
        <option value="crypto">Крипта (CryptoBot / Heleket)</option>
      </select>
      <div class="toggle-row"><div>Автопродление ЮKassa<br><small class="note">За 24 ч до конца, если карта сохранена</small></div>
        <label class="switch"><input type="checkbox" id="ctor_autorenew" onchange="setAutoRenew(this.checked)"><span></span></label></div>
      <label class="terms-check"><input type="checkbox" id="ctor_terms" ${me && me.agreed_to_terms_at ? 'checked' : ''}>
        <span>Принимаю <a href="/terms" target="_blank" rel="noopener">оферту</a> и <a href="/privacy" target="_blank" rel="noopener">политику конфиденциальности</a></span></label>
      <button class="btn" style="margin-top:10px" onclick="ctorPay(this)">Оформить</button>
      <button class="btn secondary" style="margin-top:8px" onclick="upgradeDevices(this)">⬆️ Только докупить устройства</button>
      <p class="note">Итоговая цена рассчитывается на сервере с учётом промокода.</p></div>`;
  }

  window.upgradeDevices = async function (btn) {
    const devices = Number((document.getElementById('ctor_d') || {}).value || 2);
    btn.disabled = true;
    try {
      await ensureTerms();
      const method = (document.getElementById('ctor_method') || {}).value || 'yookassa';
      const r = await api('/api/v1/subscription/upgrade-devices', {
        method: 'POST',
        body: JSON.stringify({ devices, method }),
      });
      if (r.url) {
        const tg = window.Telegram && window.Telegram.WebApp;
        if (tg && tg.openLink) tg.openLink(r.url); else location.href = r.url;
      } else {
        toast('Счёт на ' + (r.price || '') + ' ₽ создан');
      }
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; }
  };

  async function ensureTerms() {
    const box = document.getElementById('ctor_terms');
    if (box && !box.checked) throw new Error('Подтвердите согласие с офертой');
    if (me && !me.agreed_to_terms_at) {
      try {
        const t = await api('/api/v1/terms/accept', { method: 'POST', body: '{}' });
        me.agreed_to_terms_at = t.agreed_to_terms_at || Math.floor(Date.now() / 1000);
      } catch (_) { /* отметка не должна блокировать оплату */ }
    }
  }

  window.setAutoRenew = async function (enabled) {
    try {
      await api('/api/v1/settings', { method: 'POST', body: JSON.stringify({ auto_renew: enabled, notify_hours: 24 }) });
      toast(enabled ? 'Автопродление включено' : 'Автопродление выключено');
    } catch (e) { toast(e.message); }
  };

  window.loadAutoRenew = async function () {
    try {
      const s = await api('/api/v1/settings');
      const box = document.getElementById('ctor_autorenew');
      if (box) box.checked = !!s.auto_renew;
    } catch (_) { /* не критично */ }
  };

  window.ctorPay = async function (btn) {
    btn.disabled = true; btn.textContent = '⏳ Создаём платёж…';
    try {
      await ensureTerms();
      const body = {
        months: Number(document.getElementById('ctor_m').value),
        devices: Number(document.getElementById('ctor_d').value),
        promo_code: (document.getElementById('ctor_promo').value || '').trim() || null,
        method: document.getElementById('ctor_method').value,
      };
      const r = await api('/api/v1/pay/custom', { method: 'POST', body: JSON.stringify(body) });
      if (r.url) {
        const tg = window.Telegram && window.Telegram.WebApp;
        if (tg && tg.openLink) tg.openLink(r.url); else location.href = r.url;
      } else {
        toast('Счёт создан: ' + (r.price || '') + ' ₽');
      }
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = 'Оформить'; }
  };

  // ---------- Админка: протоколы, события, промокоды, компенсация ----------
  async function adminExtrasHtml() {
    let ph = null, ev = null, pr = null, stats = null, vkPool = null;
    try { ph = await api('/api/v1/admin/protocols-health'); } catch (_) {}
    try { ev = await api('/api/v1/admin/events'); } catch (_) {}
    try { pr = await api('/api/v1/admin/promocodes'); } catch (_) {}
    try { stats = await api('/api/v1/admin/stats'); } catch (_) {}
    try { vkPool = await api('/api/v1/admin/vk-tokens'); } catch (_) {}
    let html = '';

    if (stats) {
      const utm = (stats.utm || []).map((u) => `<div class="row"><span class="k">${esc(u.source)}</span>
        <span class="v">${u.users} чел. · ${u.revenue} ₽ · ARPU ${u.arpu || 0} ₽${u.roi != null ? ` · ROI ${Math.round(u.roi * 100)}%` : ''}</span></div>`).join('')
        || '<p class="note">Нет данных по источникам.</p>';
      html += `<div class="card"><h3>📊 Аналитика</h3>
        <div class="row"><span class="k">Выручка</span><span class="v">${stats.revenue} ₽</span></div>
        <div class="row"><span class="k">Оплат</span><span class="v">${stats.payments.paid}/${stats.payments.total} · ${Math.round((stats.payments.conversion || 0) * 100)}%</span></div>
        <div class="row"><span class="k">Триал → оплата</span><span class="v">${stats.trials.converted}/${stats.trials.total} · ${Math.round((stats.trials.conversion || 0) * 100)}%</span></div>
        <div class="row"><span class="k">Android / iOS</span><span class="v">${stats.platforms.android} / ${stats.platforms.ios}</span></div>
        <div class="row"><span class="k">Активных</span><span class="v">${stats.subscribers.active} из ${stats.subscribers.total}</span></div>
        <h3 style="margin-top:12px">UTM: выручка / ARPU</h3>${utm}</div>`;
    }

    if (vkPool) {
      const pool = vkPool.pool || {};
      const rows = (vkPool.tokens || []).map((t) => {
        const kind = t.auth_kind === 'token' ? 'токен' : 'cookies';
        let state = t.is_active ? 'активен' : 'выключен';
        let color = t.is_active ? 'var(--ok)' : 'var(--err)';
        if (t.needs_refresh) { state = '⚠️ нужно обновить токен'; color = 'var(--err)'; }
        else if (t.is_active && t.cooldown_until) { state = 'пауза до ' + t.cooldown_until; color = 'var(--warn)'; }
        const err = t.last_error ? `<br><small class="note">${esc(t.last_error)}</small>` : '';
        return `<div class="row"><span class="k">${esc(t.label)} · ${kind}
          <br><small class="note">нагрузка ${t.assigned_users}/${t.max_users} · ошибок ${t.error_count}</small>${err}</span>
          <span class="v" style="color:${color}">${state}
          <button class="btn secondary sm" onclick="vkTokenReset(${t.id})">сброс</button>
          <button class="btn secondary sm" onclick="vkTokenRemove(${t.id})">убрать</button></span></div>`;
      }).join('') || '<p class="note">Пул пуст — добавьте аккаунт ниже.</p>';
      html += `<div class="card"><h3>🔑 VK Creator</h3>
        <p class="note">Готовы: ${pool.ready || 0} из ${pool.active || 0} · занято слотов ${pool.assigned || 0}/${pool.capacity || 0}</p>
        ${rows}
        <textarea id="vk_tokens_text" class="inp" rows="4" style="margin-top:10px" placeholder="Вставьте строку cookies (с remixsid) ИЛИ прямой бессрочный токен vk1.a.... — по одной на аккаунт. Формат: метка|cookies|cookies… или метка|vk1.a.... либо просто токен."></textarea>
        <div class="ctrl-grid" style="margin-top:8px">
          <input id="vk_tokens_limit" class="inp" placeholder="Макс. клиентов на аккаунт (12)" inputmode="numeric">
          <button class="btn" onclick="vkTokenAdd(this)">➕ Сохранить аккаунты</button>
        </div></div>`;
    }

    if (ph) {
      const rows = (ph.protocols || []).map((p) => {
        const color = p.status === 'online' ? 'var(--ok)' : p.status === 'degraded' ? 'var(--warn)' : 'var(--err)';
        const disabled = (ph.disabled || []).includes(p.protocol);
        return `<div class="row"><span class="k">${esc(p.node_id)} · ${esc(p.protocol)}<br><small class="note">${esc(p.error || '')}</small></span>
          <span class="v" style="color:${color}">${p.status}${p.latency_ms ? ' · ' + p.latency_ms + ' ms' : ''}
          <button class="btn secondary sm" onclick="protoToggle('${esc(p.protocol)}', ${disabled ? 'true' : 'false'})">${disabled ? 'вкл' : 'выкл'}</button></span></div>`;
      }).join('') || '<p class="note">Нет данных health-checker.</p>';
      const relay = ph.summary && ph.summary.relay ? ph.summary.relay : null;
      html += `<div class="card"><h3>📡 Протоколы и релей <button class="btn secondary sm" style="float:right" onclick="protoRecheck(this)">⟳ Проверить</button></h3>
        ${relay ? `<div class="row"><span class="k">RU-релей 168.80.1.143:8000</span><span class="v">${esc(relay.status)} · ${relay.latency || 0} ms</span></div>` : ''}
        ${rows}</div>`;
    }

    if (ev) {
      const rows = (ev.events || []).slice(0, 50).map((e) => {
        const t = new Date((e.ts || 0) * 1000).toLocaleString('ru-RU', { hour12: false });
        return `<div class="event-row"><span class="event-ts">${esc(t)}</span><span>${esc(e.text || '')}</span></div>`;
      }).join('') || '<p class="note">Событий пока нет.</p>';
      html += `<div class="card"><h3>🧾 Системные события (50)</h3>${rows}</div>`;
    }

    if (pr) {
      const rows = (pr.promocodes || []).map((p) => `<div class="row"><span class="k">${esc(p.code)}</span>
        <span class="v">-${p.discount_percent}% · +${p.bonus_days} дн. · ${p.used_count}/${p.max_uses || '∞'}</span></div>`).join('')
        || '<p class="note">Промокодов нет.</p>';
      html += `<div class="card"><h3>🏷 Промокоды</h3>${rows}
        <div class="ctrl-grid" style="margin-top:10px">
          <input id="promo_code" class="inp" placeholder="КОД" autocomplete="off">
          <input id="promo_disc" class="inp" placeholder="Скидка %" inputmode="numeric">
          <input id="promo_days" class="inp" placeholder="Бонус дней" inputmode="numeric">
          <input id="promo_uses" class="inp" placeholder="Лимит (0=∞)" inputmode="numeric">
        </div>
        <button class="btn" style="margin-top:8px" onclick="promoCreate(this)">➕ Создать промокод</button></div>`;
    }

    html += `<div class="card"><h3>🎁 Массовая компенсация</h3>
      <div class="ctrl-grid"><input id="comp_days" class="inp" placeholder="Дней" value="1" inputmode="numeric">
      <button class="btn" onclick="compensate(this)">Начислить активным</button></div>
      <p class="note">Начисляет дни всем активным подпискам (до 1000 за раз).</p></div>`;

    html += `<div class="card"><h3>🛡 Экстренная push-рассылка</h3>
      <input id="push_domain" class="inp" placeholder="Резервный домен, например https://new.example.com" autocomplete="off">
      <textarea id="push_key" class="inp" placeholder="Или ключ/конфиг обхода (необязательно)" rows="3" style="margin-top:8px"></textarea>
      <input id="push_message" class="inp" placeholder="Текст уведомления (необязательно)" style="margin-top:8px">
      <button class="btn" style="margin-top:8px" onclick="pushEmergency(this)">📨 Отправить всем устройствам</button>
      <p class="note">Доставка через FCM/APNs. Клиент сохранит конфиг в Cache Storage и покажет уведомление.</p></div>`;

    html += `<div class="card"><h3>📦 Загрузка клиентов</h3>
      <select id="apk_target" class="inp">
        <option value="kogateway">KOGateway-arm64-v8a.apk — Android (основной)</option>
        <option value="android">Rawline.apk — Android (legacy)</option>
        <option value="windows">Hiddify-Windows-Setup.exe — Windows</option>
        <option value="aivpn">KOGateway-Windows.zip — K.O. Gateway для Windows</option>
        <option value="singbox">sing-box-windows.zip — ядро для PowerShell-клиента</option>
      </select>
      <input id="apk_file" type="file" accept=".apk,.exe,.zip" class="inp" style="margin-top:8px">
      <button class="btn" style="margin-top:8px" onclick="uploadApk(this)">⬆️ Загрузить</button>
      <p class="note">Файл встаёт на своё место в /static/downloads и сразу раздаётся клиентам.</p></div>`;
    return html;
  }

  window.protoRecheck = async function (btn) {
    btn.disabled = true; btn.textContent = '⏳';
    try {
      const summary = await api('/api/v1/admin/protocols/recheck', { method: 'POST', body: '{}' });
      toast('Проверка: ' + (summary.overall || 'готово'));
      render();
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = '⟳ Проверить'; }
  };

  window.protoToggle = async function (name, disabled) {
    try {
      await api('/api/v1/admin/protocols/toggle', { method: 'POST', body: JSON.stringify({ name, enabled: disabled }) });
      toast('Протокол ' + name + (disabled ? ' включён' : ' выключен'));
      render();
    } catch (e) { toast(e.message); }
  };

  window.vkTokenAdd = async function (btn) {
    btn.disabled = true;
    try {
      const text = (document.getElementById('vk_tokens_text').value || '').trim();
      if (!text) { toast('Вставьте cookies или токен vk1.a....'); return; }
      const limitRaw = (document.getElementById('vk_tokens_limit').value || '').trim();
      const body = { text };
      if (limitRaw) body.default_max_users = Number(limitRaw);
      const r = await api('/api/v1/admin/vk-tokens', { method: 'POST', body: JSON.stringify(body) });
      toast('Сохранено аккаунтов: ' + (r.added || 0));
      render();
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; }
  };

  window.vkTokenReset = async function (id) {
    try {
      await api('/api/v1/admin/vk-tokens/reset', { method: 'POST', body: JSON.stringify({ id }) });
      toast('Аккаунт возвращён в пул');
      render();
    } catch (e) { toast(e.message); }
  };

  window.vkTokenRemove = async function (id) {
    try {
      await api('/api/v1/admin/vk-tokens/remove', { method: 'POST', body: JSON.stringify({ id }) });
      toast('Аккаунт убран из выдачи');
      render();
    } catch (e) { toast(e.message); }
  };

  window.promoCreate = async function (btn) {
    btn.disabled = true;
    try {
      const body = {
        code: (document.getElementById('promo_code').value || '').trim(),
        discount_percent: Number(document.getElementById('promo_disc').value || 0),
        bonus_days: Number(document.getElementById('promo_days').value || 0),
        max_uses: Number(document.getElementById('promo_uses').value || 0),
      };
      await api('/api/v1/admin/promocodes', { method: 'POST', body: JSON.stringify(body) });
      toast('Промокод создан');
      render();
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };

  window.compensate = async function (btn) {
    if (!confirm('Начислить дни всем активным подпискам?')) return;
    btn.disabled = true;
    try {
      const days = Number(document.getElementById('comp_days').value || 1);
      const r = await api('/api/v1/admin/users/compensate', { method: 'POST', body: JSON.stringify({ days }) });
      toast('Начислено: ' + r.affected + ' аккаунтов');
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };

  window.pushEmergency = async function (btn) {
    const domain = (document.getElementById('push_domain').value || '').trim();
    const key = (document.getElementById('push_key').value || '').trim();
    const message = (document.getElementById('push_message').value || '').trim();
    if (!domain && !key) { toast('Укажите домен или ключ'); return; }
    if (!confirm('Отправить экстренный конфиг всем подписанным устройствам?')) return;
    btn.disabled = true;
    btn.textContent = '⏳ Отправляем…';
    try {
      const r = await api('/api/v1/admin/push-emergency-config', {
        method: 'POST',
        body: JSON.stringify({ domain: domain || null, key: key || null, message: message || null }),
      });
      toast('Отправлено ' + r.sent + '/' + r.total + ', ошибок ' + r.failed);
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = '📨 Отправить всем устройствам'; }
  };

  window.uploadApk = async function (btn) {
    const input = document.getElementById('apk_file');
    const target = document.getElementById('apk_target');
    if (!input || !input.files || !input.files[0]) { toast('Выберите файл клиента'); return; }
    btn.disabled = true; btn.textContent = '⏳ Загружаем…';
    try {
      const form = new FormData();
      form.append('file', input.files[0]);
      form.append('target', target ? target.value : 'android');
      const headers = {};
      if (token) headers['Authorization'] = 'Bearer ' + token;
      const r = await fetch('/api/v1/admin/upload-apk', { method: 'POST', body: form, headers });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(data.error || data.detail || ('HTTP ' + r.status));
      toast('Загружено: ' + (data.target || 'файл') + ', ' + (data.size || 0) + ' байт');
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = '⬆️ Загрузить'; }
  };

})();
