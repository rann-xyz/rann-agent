"""Self-contained web UI for the JARVIS phone (served at /jarvis)."""

JARVIS_HTML = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JARVIS — RANN</title>
<style>
  :root{--bg:#0b0f1a;--card:#111827;--accent:#22c55e;--red:#ef4444;--text:#e5e7eb;--muted:#9ca3af;--line:#1f2937}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;background:radial-gradient(900px 500px at 50% -10%,#1e293b 0%,#0b0f1a 60%);
    color:var(--text);font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
    display:flex;align-items:center;justify-content:center}
  .phone{width:min(420px,100vw);height:min(780px,calc(100vh - 16px));background:linear-gradient(180deg,#0f172a,#0b0f1a);
    border:1px solid var(--line);border-radius:28px;padding:22px;display:flex;flex-direction:column;gap:14px;
    box-shadow:0 30px 80px rgba(0,0,0,.6);overflow:hidden}
  .hidden{display:none !important}
  .view{display:flex;flex-direction:column;gap:14px;flex:1;min-height:0}
  .brand{text-align:center}
  .avatar{width:96px;height:96px;border-radius:50%;margin:6px auto 10px;display:flex;align-items:center;justify-content:center;
    background:radial-gradient(circle at 30% 30%,#38bdf8,#6366f1 60%,#1e1b4b);font-size:38px;font-weight:700;
    box-shadow:0 0 0 6px rgba(99,102,241,.15),0 0 40px rgba(56,189,248,.35)}
  .avatar.talking{animation:pulse 1.2s infinite}
  @keyframes pulse{0%{box-shadow:0 0 0 0 rgba(34,197,94,.55)}70%{box-shadow:0 0 0 22px rgba(34,197,94,0)}100%{box-shadow:0 0 0 0 rgba(34,197,94,0)}}
  h1{font-size:22px;margin:0;letter-spacing:.18em}
  .status{color:var(--muted);font-size:14px;min-height:20px;text-align:center}
  .timer{color:var(--accent);font-variant-numeric:tabular-nums;text-align:center;font-size:13px;min-height:16px}
  .bubbles{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:8px;padding:6px 2px}
  .bubble{padding:9px 12px;border-radius:16px;font-size:14px;line-height:1.35;max-width:88%;white-space:pre-wrap;word-break:break-word}
  .bubble.user{align-self:flex-end;background:#1d4ed8;border-bottom-right-radius:4px}
  .bubble.bot{align-self:flex-start;background:#1f2937;border-bottom-left-radius:4px}
  .controls{display:flex;gap:10px;align-items:center}
  .call-btn{width:64px;height:64px;border-radius:50%;border:0;font-size:26px;cursor:pointer;color:#fff;
    background:var(--accent);box-shadow:0 8px 24px rgba(34,197,94,.35);flex:0 0 auto;transition:transform .08s}
  .call-btn:active{transform:scale(.94)}
  .call-btn.recording{background:var(--red);box-shadow:0 8px 24px rgba(239,68,68,.4)}
  .text-input{flex:1;background:#0f172a;border:1px solid var(--line);border-radius:14px;color:var(--text);
    padding:11px 13px;font-size:14px;outline:none}
  .text-input:focus{border-color:#38bdf8}
  .send-btn{background:#1e293b;border:1px solid var(--line);color:var(--text);border-radius:14px;padding:11px 14px;cursor:pointer}
  form{display:flex;flex-direction:column;gap:10px}
  input[type=email],input[type=password]{background:#0f172a;border:1px solid var(--line);border-radius:12px;color:var(--text);padding:12px}
  .btn{padding:12px;border-radius:12px;border:0;cursor:pointer;background:#6366f1;color:#fff;font-weight:600}
  .btn.secondary{background:#1e293b;border:1px solid var(--line)}
  .hint{color:var(--muted);font-size:12px;text-align:center;line-height:1.5}
  .err{color:#fca5a5;font-size:12px;min-height:16px;text-align:center}
</style>
</head>
<body>
<div class="phone">

  <div id="loginView" class="view">
    <div class="brand">
      <div class="avatar">J</div>
      <h1>JARVIS</h1>
      <div class="status">RANN voice assistant — masukkan akun RANN untuk mengangkat telepon</div>
    </div>
    <form id="loginForm">
      <input id="email" type="email" placeholder="email" autocomplete="username" required>
      <input id="password" type="password" placeholder="password" autocomplete="current-password" required>
      <button id="loginBtn" class="btn" type="submit">Masuk</button>
      <button id="registerBtn" class="btn secondary" type="button">Daftar akun baru</button>
    </form>
    <div id="loginErr" class="err"></div>
    <div class="hint">Butuh mikrofon: pakai Chrome/Edge/Safari dengan HTTPS atau localhost.</div>
  </div>

  <div id="callView" class="view hidden">
    <div class="brand">
      <div id="avatar" class="avatar">J</div>
      <h1>JARVIS</h1>
      <div id="status" class="status">Siap menerima panggilan</div>
      <div id="timer" class="timer"></div>
    </div>
    <div id="bubbles" class="bubbles"></div>
    <div class="controls">
      <button id="callBtn" class="call-btn" title="Tekan untuk bicara"><svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.339 1.85.573 2.81.7A2 2 0 0 1 22 16.92z"/></svg></button>
      <input id="textInput" class="text-input" placeholder="atau ketik pesan..." autocomplete="off">
      <button id="sendBtn" class="send-btn">Kirim</button>
    </div>
    <button id="replayBtn" class="btn secondary hidden" type="button">Putar ulang suara</button>
  </div>

</div>
<script>
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var ICON_CALL = '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.339 1.85.573 2.81.7A2 2 0 0 1 22 16.92z"/></svg>';
  var ICON_STOP = '<svg viewBox="0 0 24 24" width="26" height="26" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
  var recording = false, mediaRecorder = null, chunks = [], micStream = null;
  var timerHandle = null, timerStart = 0, busy = false;

  function api(path, opts) {
    opts = opts || {};
    opts.credentials = 'same-origin';
    return fetch(path, opts).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) { throw new Error(data.detail || ('HTTP ' + res.status)); }
        return data;
      });
    });
  }

  function setStatus(text) { $('status').textContent = text; }
  function addBubble(text, who) {
    var d = document.createElement('div');
    d.className = 'bubble ' + who;
    d.textContent = text;
    $('bubbles').appendChild(d);
    $('bubbles').scrollTop = $('bubbles').scrollHeight;
  }

  function showLogin() { $('loginView').classList.remove('hidden'); $('callView').classList.add('hidden'); }
  function showCall() { $('loginView').classList.add('hidden'); $('callView').classList.remove('hidden'); setStatus('Siap menerima panggilan'); }

  function startTimer() {
    timerStart = Date.now();
    timerHandle = setInterval(function () {
      var s = Math.floor((Date.now() - timerStart) / 1000);
      $('timer').textContent = '00:' + (s < 10 ? '0' : '') + s;
    }, 250);
  }
  function stopTimer() { if (timerHandle) { clearInterval(timerHandle); timerHandle = null; } $('timer').textContent = ''; }

  function resetCallButton() {
    recording = false;
    $('callBtn').classList.remove('recording');
    $('callBtn').innerHTML = ICON_CALL;
    $('avatar').classList.remove('talking');
  }

  function playAudio(url) {
    lastAudioUrl = url;
    $('replayBtn').classList.add('hidden');
    return new Promise(function (resolve) {
      var audio = new Audio(url);
      audio.onplay = function () { setStatus('Berbicara...'); $('avatar').classList.add('talking'); };
      audio.onended = function () { $('avatar').classList.remove('talking'); setStatus('Siap menerima panggilan'); resolve(); };
      audio.onerror = function () { setStatus('Audio gagal diputar'); resolve(); };
      audio.play().catch(function () { setStatus('Tap tombol untuk memutar suara'); $('replayBtn').classList.remove('hidden'); resolve(); });
    });
  }
  var lastAudioUrl = null;
  $('replayBtn').addEventListener('click', function () { if (lastAudioUrl) { playAudio(lastAudioUrl); } });

  async function sendVoice(blob) {
    setStatus('Memproses...');
    var form = new FormData();
    form.append('file', blob, 'speech.webm');
    try {
      var resp = await api('/api/jarvis/voice', { method: 'POST', body: form });
      if (resp.transcript) { addBubble(resp.transcript, 'user'); }
      if (resp.reply) { addBubble(resp.reply, 'bot'); }
      if (resp.audio) { await playAudio(resp.audio); } else { setStatus('Siap menerima panggilan'); }
    } catch (err) {
      setStatus('Gagal: ' + err.message);
    }
  }

  async function startRecording() {
    try {
      micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      setStatus('Mikrofon tidak tersedia: ' + err.message);
      return;
    }
    var mime = '';
    if (window.MediaRecorder) {
      var types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
      for (var i = 0; i < types.length; i++) {
        if (MediaRecorder.isTypeSupported(types[i])) { mime = types[i]; break; }
      }
    }
    if (!window.MediaRecorder) { setStatus('Browser tidak mendukung MediaRecorder'); return; }
    mediaRecorder = new MediaRecorder(micStream, mime ? { mimeType: mime } : undefined);
    chunks = [];
    mediaRecorder.ondataavailable = function (e) { if (e.data && e.data.size) { chunks.push(e.data); } };
    mediaRecorder.onstop = function () {
      if (micStream) { micStream.getTracks().forEach(function (t) { t.stop(); }); micStream = null; }
      stopTimer();
      resetCallButton();
      var blob = new Blob(chunks, { type: (chunks[0] && chunks[0].type) || 'audio/webm' });
      if (!blob.size) { setStatus('Tidak ada audio yang terekam'); return; }
      busy = true;
      sendVoice(blob).then(function () { setStatus('Siap menerima panggilan'); });
    };
    mediaRecorder.start();
    recording = true;
    $('callBtn').classList.add('recording');
    $('callBtn').innerHTML = ICON_STOP;
    setStatus('Mendengarkan... tekan lagi untuk mengirim');
    startTimer();
  }

  function stopRecording() {
    if (mediaRecorder && mediaRecorder.state !== 'inactive') { mediaRecorder.stop(); }
  }

  $('callBtn').addEventListener('click', function () {
    if (busy) { return; }
    if (recording) { stopRecording(); } else { startRecording(); }
  });

  async function sendText() {
    var text = $('textInput').value.trim();
    if (!text || busy) { return; }
    $('textInput').value = '';
    addBubble(text, 'user');
    setStatus('Berpikir...');
    try {
      var resp = await api('/api/jarvis/text', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: text })
      });
      addBubble(resp.reply, 'bot');
      if (resp.audio) { await playAudio(resp.audio); } else { setStatus('Siap menerima panggilan'); }
    } catch (err) {
      addBubble('Error: ' + err.message, 'bot');
      setStatus('Siap menerima panggilan');
    }
  }
  $('sendBtn').addEventListener('click', sendText);
  $('textInput').addEventListener('keydown', function (e) { if (e.key === 'Enter') { sendText(); } });

  $('loginForm').addEventListener('submit', async function (e) {
    e.preventDefault();
    $('loginErr').textContent = '';
    try {
      await api('/auth/login', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: $('email').value.trim(), password: $('password').value })
      });
      showCall();
    } catch (err) { $('loginErr').textContent = err.message; }
  });

  $('registerBtn').addEventListener('click', async function () {
    $('loginErr').textContent = '';
    try {
      await api('/auth/register', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: $('email').value.trim(), password: $('password').value })
      });
      showCall();
    } catch (err) { $('loginErr').textContent = err.message; }
  });

  api('/auth/session').then(function (s) {
    if (s && s.authenticated) { showCall(); } else { showLogin(); }
  }).catch(function () { showLogin(); });
})();
</script>
</body>
</html>
"""
