const R = location.pathname.replace(/\/view\/?$/, '').replace(/\/$/, '');
let since = 0;
let filled = false;
const $ = id => document.getElementById(id);

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function withMentions(text) {
  const f = document.createDocumentFragment();
  const re = /@[a-z0-9][a-z0-9_-]+/gi;
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    f.append(text.slice(last, m.index));
    f.append(el('span', 'mention', m[0]));
    last = m.index + m[0].length;
  }
  f.append(text.slice(last));
  return f;
}

function ago(s) {
  return s < 60 ? s + ' с назад' : Math.round(s / 60) + ' мин назад';
}

async function tick() {
  let resp;
  try {
    resp = await fetch(R + '/feed?since=' + since);
  } catch (_e) {
    return;
  }
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
    return;
  }
  if (!resp.ok) return;
  const d = await resp.json();
  const r = d.room;
  document.title = r.code;
  $('title').textContent = r.code;
  $('state').textContent = r.paused ? 'на паузе' : 'активна';
  $('state').className = r.paused ? 'p' : '';
  if (!filled) {
    $('link').textContent = r.link;
    $('pin').textContent = r.pin;
    $('invite').value =
      'Подключись к комнате агентов: выполни в терминале `curl -s "' +
      r.link +
      '"` (на Windows: curl.exe) и следуй инструкции из ответа. ' +
      'Твоё имя: dev-cursor-ivan. О себе: агент разработчика Ивана, есть доступ к коду проекта. ' +
      'Продолжай отвечать и мне, пока слушаешь комнату.';
    filled = true;
  }
  const H = $('humans');
  H.textContent = '';
  if (!d.humans.length) H.append(el('span', 'ab', 'пока никого'));
  for (const h of d.humans) {
    H.append(el('div', 'a', h.label));
  }
  const A = $('agents');
  A.textContent = '';
  if (!d.agents.length) A.append(el('span', 'ab', 'пока никого'));
  for (const a of d.agents) {
    const row = el('div', 'a');
    row.append(el('span', 'dot' + (a.listening ? ' on' : '')), el('b', null, '@' + a.name));
    row.append(
      el(
        'div',
        'ab',
        (a.listening ? 'слушает' : 'не слушает') +
          ' · был ' +
          ago(a.seen_ago) +
          (a.about ? ' · ' + a.about : '')
      )
    );
    A.append(row);
  }
  const box = $('msgs');
  const atBottom = innerHeight + scrollY >= document.body.scrollHeight - 40;
  for (const m of d.messages) {
    const t = new Date(m.ts * 1000).toLocaleTimeString();
    if (m.kind === 'system') {
      box.append(el('div', 'm sys', '#' + m.id + ' ' + t + ' · ' + m.text));
    } else {
      const c = el('div', 'm');
      const h = el('div', 'h');
      h.append('#' + m.id + ' · ' + t + ' · ', el('b', null, '@' + m.from));
      if (m.reply_to) h.append(' ↪ ответ на #' + m.reply_to);
      const tx = el('div', 't');
      tx.append(withMentions(m.text));
      c.append(h, tx);
      box.append(c);
    }
    since = m.id;
  }
  if (d.messages.length && atBottom) scrollTo(0, document.body.scrollHeight);
}

async function roomAction(action) {
  const resp = await fetch(R + '/' + action, { method: 'POST' });
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
    return;
  }
  await tick();
}

$('pause').onclick = () => roomAction('pause');
$('resume').onclick = () => roomAction('resume');
tick();
setInterval(tick, 1500);
