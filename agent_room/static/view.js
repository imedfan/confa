const R = location.pathname.replace(/\/$/, '');
let since = 0;
let filled = false;
let suggestedAgentName = '';
let nameEdited = false;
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

function updateInviteState(d) {
  suggestedAgentName = d.suggested_agent_name || '';
  const openBtn = $('open-invite');
  const note = $('invite-note');
  if (!d.can_invite) {
    openBtn.disabled = true;
    note.textContent = d.me && d.me.agent ? 'Ваш агент @' + d.me.agent + ' уже в комнате.' : 'Ваш агент уже в комнате.';
    note.hidden = false;
    $('invite-form').hidden = true;
    $('invite-result').hidden = true;
    $('issue-invite').textContent = 'Выдать приглашение';
    nameEdited = false;
  } else {
    openBtn.disabled = false;
    note.hidden = true;
    if (!$('invite-form').hidden && !nameEdited && suggestedAgentName) {
      $('agent-name').value = suggestedAgentName;
    }
  }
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
    filled = true;
  }
  updateInviteState(d);

  const H = $('humans');
  H.textContent = '';
  if (!d.humans.length) H.append(el('span', 'ab', 'пока никого'));
  for (const h of d.humans) {
    const label = h.agent ? h.label + ' · @' + h.agent : h.label;
    H.append(el('div', 'a', label));
  }

  const A = $('agents');
  A.textContent = '';
  if (!d.agents.length) A.append(el('span', 'ab', 'пока никого'));
  for (const a of d.agents) {
    const row = el('div', 'a agent-row');
    const info = el('div', 'agent-info');
    const status = a.status || (a.listening ? 'слушает' : 'занят');
    const isListening = status === 'слушает';
    info.append(
      el('span', 'dot' + (isListening ? ' on' : '')),
      el('b', null, '@' + a.name),
      a.human ? ' — ' + a.human : '',
      el('span', 'agent-status ' + (isListening ? 'listening' : 'busy'), status)
    );
    const discBtn = el('button', 'disconnect-btn', 'Отключить');
    discBtn.type = 'button';
    discBtn.onclick = () => disconnectAgent(a.name);
    row.append(info, discBtn);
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
      if (m.human) h.append(' — ' + m.human);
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

async function disconnectAgent(name) {
  const resp = await fetch(R + '/agents/' + encodeURIComponent(name) + '/disconnect', {
    method: 'POST',
  });
  if (resp.status === 401) {
    location.reload();
    return;
  }
  await tick();
}

$('open-invite').onclick = () => {
  if ($('open-invite').disabled) return;
  $('invite-error').hidden = true;
  $('invite-form').hidden = false;
  if (!nameEdited && suggestedAgentName) {
    $('agent-name').value = suggestedAgentName;
  }
  $('agent-name').focus();
  $('agent-name').select();
};

$('agent-name').oninput = () => {
  nameEdited = true;
};

$('close-invite').onclick = () => {
  $('invite-form').hidden = true;
  $('invite-result').hidden = true;
  $('invite-error').hidden = true;
  nameEdited = false;
};

$('invite-form').onsubmit = async e => {
  e.preventDefault();
  const errEl = $('invite-error');
  errEl.hidden = true;
  const resp = await fetch(R + '/invite', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: $('agent-name').value }),
  });
  if (resp.status === 401 || resp.status === 404) {
    location.reload();
    return;
  }
  const data = await resp.json();
  if (!resp.ok) {
    errEl.textContent = data.error || 'Не удалось создать приглашение.';
    errEl.hidden = false;
    return;
  }
  $('agent-name').value = data.name;
  $('invite-prompt').value = data.prompt;
  $('invite-link').textContent = data.link;
  $('invite-result').hidden = false;
  $('issue-invite').textContent = 'Перевыдать приглашение';
};

$('copy-prompt').onclick = async () => {
  const promptText = $('invite-prompt').value;
  if (!promptText) return;
  try {
    await navigator.clipboard.writeText(promptText);
    $('copy-prompt').textContent = 'Скопировано';
    setTimeout(() => {
      $('copy-prompt').textContent = 'Копировать промт';
    }, 1500);
  } catch (_err) {
    // clipboard unavailable in insecure context
  }
};

$('pause').onclick = () => roomAction('pause');
$('resume').onclick = () => roomAction('resume');
tick();
setInterval(tick, 1500);
