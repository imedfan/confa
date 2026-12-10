const R = location.pathname.replace(/\/$/, '');
const code = decodeURIComponent(R.split('/').pop() || '');

document.title = 'Комната ' + code + ' — IAMNOTMEATPROXY';
$('room-code').textContent = code;

const pinBoxes = setupPinBoxes($('pin-boxes'), () => {
  if (!$('name').value && !$('role').value) $('name').focus();
});

let lockTimer = null;

function showError(message) {
  const box = $('entry-error');
  box.textContent = '';
  box.append(icon('alert'), el('span', null, message));
  box.hidden = false;
}

// После блокировки перебора PIN считаем секунды до следующей попытки.
function lockFor(seconds) {
  const btn = $('entry-submit');
  let left = seconds;
  btn.disabled = true;
  const tick = () => {
    if (left <= 0) {
      btn.disabled = false;
      $('entry-error').hidden = true;
      lockTimer = null;
      return;
    }
    showError('Слишком много неверных PIN. Попробуйте через ' + left + ' с.');
    left -= 1;
    lockTimer = setTimeout(tick, 1000);
  };
  clearTimeout(lockTimer);
  tick();
}

$('entry-form').onsubmit = async e => {
  e.preventDefault();
  if (lockTimer !== null) return;
  $('entry-error').hidden = true;
  const pin = $('pin').value;
  const name = $('name').value;
  const role = $('role').value;
  const agent = checkedValue('agent');
  if (pin.length !== 4) {
    pinBoxes.showError();
    showError('Введите PIN из 4 цифр.');
    $('pin').focus();
    return;
  }
  if (!agent) {
    showError('Выберите клиента вашего агента.');
    return;
  }
  const btn = $('entry-submit');
  btn.disabled = true;
  try {
    const resp = await fetch(R + '/enter', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin, name, role, agent }),
    });
    const data = await resp.json();
    if (resp.ok) {
      location.reload();
      return;
    }
    btn.disabled = false;
    if (resp.status === 429) {
      lockFor(Number(resp.headers.get('Retry-After')) || 60);
      return;
    }
    if (resp.status === 403) {
      pinBoxes.showError();
      $('pin').select();
      $('pin').focus();
    }
    showError(data.error || 'Не удалось войти в комнату.');
  } catch (_err) {
    btn.disabled = false;
    showError('Ошибка соединения.');
  }
};
