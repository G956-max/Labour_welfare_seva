const $ = (s) => document.querySelector(s);
const REMEMBER_KEY = 'lws-remember-username'; // username only — NEVER store passwords

async function post(url, body) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'maiyam' },
    body: JSON.stringify(body),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(d.error || 'Error'), { data: d });
  return d;
}

(async () => {
  // Restore remembered username only (never password)
  const rememberEl = $('#remember-me');
  const userEl = $('#username-input');
  try {
    const savedUser = localStorage.getItem(REMEMBER_KEY);
    if (savedUser && userEl) {
      userEl.value = savedUser;
      if (rememberEl) rememberEl.checked = true;
    }
  } catch (_) { /* storage unavailable */ }

  const s = await fetch('/api/setup-status').then((r) => r.json()).catch(() => ({}));
  const me = await fetch('/api/me').then((r) => (r.ok ? r.json() : null)).catch(() => null);
  if (me && me.user) { location.href = '/'; return; }

  if (s.error) {
    $('#login-err').textContent = `Server error: ${s.error}${s.code ? ` (${s.code})` : ''}`;
  }

  const eyeBtn = $('#pw-eye');
  if (eyeBtn) {
    const openIc = eyeBtn.querySelector('.eye-open');
    const offIc = eyeBtn.querySelector('.eye-off');
    eyeBtn.onclick = () => {
      const i = $('#password-input');
      const show = i.type === 'password';
      i.type = show ? 'text' : 'password';
      if (openIc) openIc.hidden = show;
      if (offIc) offIc.hidden = !show;
    };
  }

  const forgotBtn = $('#forgot-btn');
  const forgotBox = $('#forgot-box');
  if (forgotBtn && forgotBox) {
    forgotBtn.onclick = () => { forgotBox.hidden = !forgotBox.hidden; };
  }

  const heroVideo = $('#hero-video');
  if (heroVideo) {
    const keepPlaying = () => {
      heroVideo.muted = true;
      const p = heroVideo.play();
      if (p && typeof p.catch === 'function') p.catch(() => {});
    };
    keepPlaying();
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && heroVideo.paused) keepPlaying();
    });
  }

  $('#login-form').onsubmit = async (e) => {
    e.preventDefault();
    const f = e.target;
    const uname = f.username.value.trim();
    const pw = f.password.value;
    if (!uname || !pw) {
      $('#login-err').textContent = 'Please enter both username and password.';
      (!uname ? f.username : f.password).focus();
      return;
    }
    const btn = $('#login-btn');
    const label = btn.querySelector('.btn-label');
    btn.disabled = true;
    if (label) label.textContent = 'Signing in…';
    $('#login-err').textContent = '';
    if (forgotBox) forgotBox.hidden = true;
    try {
      await post('/api/login', { username: uname, password: pw });
      try {
        if (rememberEl && rememberEl.checked) localStorage.setItem(REMEMBER_KEY, uname);
        else localStorage.removeItem(REMEMBER_KEY);
      } catch (_) { /* ignore */ }
      location.href = '/';
    } catch (err) {
      $('#login-err').textContent = err.message;
      btn.disabled = false;
      if (label) label.textContent = 'Login';
    }
  };
})();
