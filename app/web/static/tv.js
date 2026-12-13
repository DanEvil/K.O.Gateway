/* ============================================================
   K.O. Gateway — телевизоры
   1) Помечает <html> классом .tv (включает tv.css) до первой отрисовки.
   2) Учит страницу пульту: стрелки двигают фокус по геометрии,
      Enter нажимает, Back возвращает на шаг назад.
   Своя кнопка «назад» нужна потому, что не каждый ТВ-браузер
   отдаёт системную клавишу как history.back().
   ============================================================ */
(function () {
  'use strict';

  var UA = navigator.userAgent || '';
  var TV_UA = /(Android\s*TV|Google\s*TV|GoogleTV|SmartTV|SMART-TV|SMARTTV|HbbTV|NetCast|Tizen|Web0S|webOS|BRAVIA|Aquos|Viera|PhilipsTV|AFT[A-Z0-9]|FireTV|Roku|AppleTV|CrKey|Opera\s*TV|MIBOX|MiTV|DTV)/i;
  var MOBILE_UA = /(iPhone|iPad|iPod|Android.*Mobile|Windows\s*Phone)/i;

  function flag(name) {
    var m = new RegExp('[?&]' + name + '=([^&#]*)').exec(location.search);
    return m ? decodeURIComponent(m[1]) : null;
  }

  var forced = flag('tv');
  var stored = null;
  try {
    if (forced === '1' || forced === '0') localStorage.setItem('kotv', forced);
    stored = localStorage.getItem('kotv');
  } catch (e) {
    stored = forced;
  }

  var isTV;
  if (stored === '1') {
    isTV = true;
  } else if (stored === '0') {
    isTV = false;
  } else {
    var byUA = TV_UA.test(UA) && !MOBILE_UA.test(UA);
    // ТВ-приставки и Android TV часто ходят без слова TV в UA:
    // «Linux; Android 10» без Mobile и с крупным экраном — это коробка.
    var byBox = /Android/i.test(UA) && !/Mobile/i.test(UA) &&
      Math.min(screen.width || 0, screen.height || 0) >= 480;
    var byRemote = false;
    try {
      byRemote = window.matchMedia('(pointer: none)').matches &&
        Math.min(screen.width || 0, screen.height || 0) >= 700;
    } catch (e) {
      byRemote = false;
    }
    isTV = byUA || byBox || byRemote;
  }

  if (!isTV) return;

  document.documentElement.classList.add('tv');
  window.KOTV = true;

  var SEL = 'a[href],button:not([disabled]),input:not([disabled]):not([type="hidden"]),' +
    'select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])';

  function visible(el) {
    if (!el || el.disabled || el.getAttribute('aria-hidden') === 'true') return false;
    var r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom < -4000 || r.top > 60000) return false;
    var cs = window.getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || cs.opacity === '0') return false;
    return true;
  }

  function candidates() {
    var list = document.querySelectorAll(SEL);
    var out = [];
    for (var i = 0; i < list.length; i++) {
      if (visible(list[i])) out.push(list[i]);
    }
    return out;
  }

  function reveal(el) {
    try {
      el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    } catch (e) {
      el.scrollIntoView(false);
    }
  }

  function focusEl(el) {
    if (!el) return;
    el.focus({ preventScroll: true });
    reveal(el);
  }

  function isTyping(el) {
    if (!el) return false;
    var tag = (el.tagName || '').toLowerCase();
    if (tag === 'textarea' || tag === 'select') return true;
    if (tag === 'input') {
      var t = (el.type || 'text').toLowerCase();
      return ['checkbox', 'radio', 'button', 'submit', 'reset', 'range', 'color'].indexOf(t) === -1;
    }
    return !!el.isContentEditable;
  }

  function move(dir) {
    var list = candidates();
    if (!list.length) return;

    var cur = document.activeElement;
    if (!cur || cur === document.body || list.indexOf(cur) === -1) {
      focusEl(list[0]);
      return;
    }

    var a = cur.getBoundingClientRect();
    var ax = a.left + a.width / 2;
    var ay = a.top + a.height / 2;
    var best = null;
    var bestScore = Infinity;

    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      if (el === cur) continue;
      var b = el.getBoundingClientRect();
      var dx = (b.left + b.width / 2) - ax;
      var dy = (b.top + b.height / 2) - ay;
      var primary;
      var secondary;
      if (dir === 'up') { primary = -dy; secondary = Math.abs(dx); }
      else if (dir === 'down') { primary = dy; secondary = Math.abs(dx); }
      else if (dir === 'left') { primary = -dx; secondary = Math.abs(dy); }
      else { primary = dx; secondary = Math.abs(dy); }

      // цель должна лежать в нужной стороне, а не «почти рядом»
      if (primary < 6) continue;
      var score = primary + secondary * 2.4;
      if (score < bestScore) {
        bestScore = score;
        best = el;
      }
    }

    if (best) focusEl(best);
  }

  function firstIn(scope) {
    var list = candidates();
    if (!list.length) return;
    var cur = document.activeElement;
    if (cur && cur !== document.body && document.contains(cur) && visible(cur)) return;
    if (scope) {
      for (var i = 0; i < list.length; i++) {
        if (scope.contains(list[i])) {
          focusEl(list[i]);
          return;
        }
      }
    }
    focusEl(list[0]);
  }

  function boot() {
    document.addEventListener('focusin', function (e) {
      if (e.target && e.target.classList) e.target.classList.add('tv-focus');
    }, true);

    document.addEventListener('focusout', function (e) {
      if (e.target && e.target.classList) e.target.classList.remove('tv-focus');
    }, true);

    document.addEventListener('keydown', function (e) {
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      var key = e.key;
      var target = e.target;

      if (key === 'ArrowUp' || key === 'ArrowDown' || key === 'ArrowLeft' || key === 'ArrowRight') {
        if (isTyping(target)) return; // курсор в поле важнее навигации
        e.preventDefault();
        move(key.slice(5).toLowerCase());
        return;
      }

      if (key === 'Enter' || key === ' ' || key === 'Select') {
        if (isTyping(target)) return;
        if (document.activeElement && document.activeElement !== document.body) return;
        e.preventDefault();
        firstIn(document.getElementById('app') || document.querySelector('main'));
        return;
      }

      if (key === 'Escape' || key === 'GoBack' || key === 'BrowserBack') {
        if (history.length > 1) {
          e.preventDefault();
          history.back();
        }
      }
    }, true);

    // SPA перерисовывает содержимое — возвращаем фокус на видимую кнопку,
    // чтобы пульт не оставался «на пустоте».
    var scope = document.getElementById('app') || document.querySelector('main') || document.body;
    var pending = 0;
    if (window.MutationObserver && scope) {
      new MutationObserver(function () {
        clearTimeout(pending);
        pending = setTimeout(function () {
          if (document.activeElement === document.body || !document.activeElement) {
            firstIn(scope);
          }
        }, 140);
      }).observe(scope, { childList: true, subtree: true });
    }

    setTimeout(function () { firstIn(scope); }, 350);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
