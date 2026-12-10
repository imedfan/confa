const R = location.pathname.replace(/\/$/, '');
const code = decodeURIComponent(R.split('/').pop() || '');
const $ = id => document.getElementById(id);

document.title = 'Комната ' + code;
$('room-code').textContent = code;

$('entry-form').onsubmit = async e => {
  e.preventDefault();
  const errEl = $('entry-error');
  errEl.hidden = true;
  const pin = $('pin').value;
  const name = $('name').value;
  const role = $('role').value;
  const agent = $('agent-client').value;
  try {
    const resp = await fetch(R + '/enter', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin, name, role, agent }),
    });
    const data = await resp.json();
    if (!resp.ok) {
      errEl.textContent = data.error || 'Не удалось войти в комнату.';
      errEl.hidden = false;
      return;
    }
    location.reload();
  } catch (_err) {
    errEl.textContent = 'Ошибка соединения.';
    errEl.hidden = false;
  }
};
