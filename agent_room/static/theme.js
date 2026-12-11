// Тема оформления: светлая, тёмная или как в системе (по умолчанию).
// Подключается в <head> без defer, чтобы тема встала до первой отрисовки и страница не мигала.
(() => {
  const KEY = 'theme';
  const MODES = [
    { mode: 'light', icon: 'sun', title: 'Светлая тема' },
    { mode: 'dark', icon: 'moon', title: 'Тёмная тема' },
    { mode: 'system', icon: 'monitor', title: 'Как в системе' },
  ];
  const BAR_COLORS = { light: '#f7f2ef', dark: '#141016' };
  const root = document.documentElement;
  const media = window.matchMedia('(prefers-color-scheme: light)');

  function stored() {
    try {
      return localStorage.getItem(KEY);
    } catch (_err) {
      return null;
    }
  }

  let mode = MODES.some(m => m.mode === stored()) ? stored() : 'system';

  function apply() {
    const theme = mode === 'system' ? (media.matches ? 'light' : 'dark') : mode;
    const changed = root.dataset.theme !== theme;
    root.dataset.theme = theme;
    const bar = document.querySelector('meta[name="theme-color"]');
    if (bar) bar.setAttribute('content', BAR_COLORS[theme]);
    document.querySelectorAll('.theme-switch button').forEach(b => {
      b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
    });
    if (changed) document.dispatchEvent(new CustomEvent('themechange', { detail: { theme } }));
  }

  function choose(next) {
    mode = next;
    try {
      if (next === 'system') localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, next);
    } catch (_err) {
      // приватный режим: тема действует до закрытия вкладки
    }
    apply();
  }

  function render(box) {
    box.classList.add('theme-switch');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'Тема оформления');
    for (const m of MODES) {
      const b = document.createElement('button');
      b.type = 'button';
      b.dataset.mode = m.mode;
      b.dataset.tip = m.title;
      b.setAttribute('aria-label', m.title);
      b.innerHTML = '<svg class="i" aria-hidden="true"><use href="/static/icons.svg#' + m.icon + '"/></svg>';
      b.addEventListener('click', () => choose(m.mode));
      box.append(b);
    }
  }

  apply();
  media.addEventListener('change', () => {
    if (mode === 'system') apply();
  });
  // Выбор в другой вкладке той же комнаты применяется и здесь.
  window.addEventListener('storage', e => {
    if (e.key !== KEY) return;
    mode = MODES.some(m => m.mode === e.newValue) ? e.newValue : 'system';
    apply();
  });
  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('[data-theme-switch]').forEach(render);
    apply();
  });
})();
