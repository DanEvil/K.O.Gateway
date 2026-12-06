/* Регистрация PWA и тактильный отклик Telegram WebApp. */
(function () {
  'use strict';
  const tg = window.Telegram && window.Telegram.WebApp;
  if (tg) {
    try {
      tg.ready();
      tg.expand();
      tg.setHeaderColor('#090D16');
      tg.setBackgroundColor('#090D16');
    } catch (_) { /* старые клиенты */ }
  }
  window.haptic = function (type) {
    if (!tg || !tg.HapticFeedback) return;
    try {
      if (type === 'success' || type === 'error' || type === 'warning') {
        tg.HapticFeedback.notificationOccurred(type);
      } else {
        tg.HapticFeedback.impactOccurred(type || 'light');
      }
    } catch (_) { /* ignore */ }
  };
  document.addEventListener('click', (event) => {
    const el = event.target.closest('button, .btn, [data-haptic]');
    if (el) window.haptic('light');
  }, { passive: true });

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/static/sw.js').catch(() => null);
    });
  }
})();
