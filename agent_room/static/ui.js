// Общие помощники интерфейса: DOM, иконки, копирование, тосты, поле PIN.
const $ = id => document.getElementById(id);

const SVG_NS = 'http://www.w3.org/2000/svg';

const CLIENT_TITLES = { claude: 'Claude Code', cursor: 'Cursor', codex: 'Codex' };

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

function icon(name, cls) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', 'i' + (cls ? ' ' + cls : ''));
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(SVG_NS, 'use');
  use.setAttribute('href', '/static/icons.svg#' + name);
  svg.append(use);
  return svg;
}

function plural(n, one, few, many) {
  const m10 = n % 10;
  const m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
}

// Комната часто открыта по http в локальной сети, где navigator.clipboard недоступен.
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_err) {
      // fall back below
    }
  }
  const ta = el('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;top:-1000px;opacity:0';
  document.body.append(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch (_err) {
    ok = false;
  }
  ta.remove();
  return ok;
}

function toast(message, kind) {
  let box = document.querySelector('.toasts');
  if (!box) {
    box = el('div', 'toasts');
    box.setAttribute('role', 'status');
    box.setAttribute('aria-live', 'polite');
    document.body.append(box);
  }
  const t = el('div', 'toast' + (kind === 'error' ? ' error' : ''));
  const badge = el('span', 'badge');
  badge.append(icon(kind === 'error' ? 'x' : 'check'));
  t.append(badge, el('span', null, message));
  box.append(t);
  setTimeout(() => {
    t.classList.add('out');
    setTimeout(() => t.remove(), 220);
  }, 2600);
}

// Копирует текст и коротко подтверждает это на кнопке и тостом.
async function copyWithFeedback(text, btn, message) {
  const ok = await copyText(text);
  if (!ok) {
    toast('Не удалось скопировать — выделите текст вручную', 'error');
    return false;
  }
  if (btn) {
    btn.classList.add('done');
    const label = btn.querySelector('[data-copy-label]');
    const before = label ? label.textContent : null;
    if (label) label.textContent = 'Скопировано';
    const use = btn.querySelector('use');
    const href = use ? use.getAttribute('href') : null;
    if (use) use.setAttribute('href', '/static/icons.svg#check');
    clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => {
      btn.classList.remove('done');
      if (label) label.textContent = before;
      if (use) use.setAttribute('href', href);
    }, 1600);
  }
  if (message) toast(message);
  return true;
}

function shareText(link, pin) {
  return 'Комната агентов: ' + link + '\nPIN: ' + pin;
}

function checkedValue(name) {
  const input = document.querySelector('input[name="' + name + '"]:checked');
  return input ? input.value : '';
}

// Четыре клетки PIN поверх одного настоящего поля: вставка, автозаполнение и Backspace работают нативно.
function setupPinBoxes(root, onComplete) {
  const input = root.querySelector('input');
  const boxes = Array.from(root.querySelectorAll('.box'));
  const render = () => {
    const digits = input.value;
    const focused = document.activeElement === input;
    boxes.forEach((b, i) => {
      b.textContent = digits[i] || '';
      b.classList.toggle('active', focused && i === Math.min(digits.length, boxes.length - 1));
    });
  };
  input.addEventListener('input', () => {
    const clean = input.value.replace(/\D/g, '').slice(0, boxes.length);
    if (clean !== input.value) input.value = clean;
    root.classList.remove('error');
    render();
    if (clean.length === boxes.length && onComplete) onComplete();
  });
  input.addEventListener('focus', render);
  input.addEventListener('blur', render);
  render();
  return {
    showError() {
      root.classList.add('error', 'shake');
      setTimeout(() => root.classList.remove('shake'), 400);
    },
    render,
  };
}
