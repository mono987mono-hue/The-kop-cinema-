import urllib.request, os, re

# 1. Descargar app.py limpio desde GitHub
url = "https://raw.githubusercontent.com/mono987mono-hue/The-kop-cinema-/main/app.py"
print("📥 Descargando app.py oficial desde GitHub...")
req = urllib.request.urlopen(url)
s = req.read().decode("utf-8")

# 2. Habilitar multihilo en Flask
s = s.replace("app.run(host='0.0.0.0', port=5000)", "app.run(host='0.0.0.0', port=5000, threaded=True)")
s = s.replace('app.run(host="0.0.0.0", port=5000)', 'app.run(host="0.0.0.0", port=5000, threaded=True)')

# 3. Backend para TV Probe y TV Remux (AAC)
backend_routes = '''TV_FF_PROC = [None]

@app.route("/tv_probe")
def tv_probe():
    u = request.args.get("u", "").strip()
    if not u: return jsonify({"duration": 0, "audios": 1})
    m = re.search(r"/rd_proxy/([a-z0-9_]+)\\.mkv", u, re.I)
    if m:
        rk = m.group(1).lower()
        e = RD_STREAMS.get(rk) or RD_STREAMS.get(rk.split("_")[0])
        if e and e.get("url"): u = e["url"]
    elif u.startswith("http://") and ":5000/" not in u:
        u = re.sub(r"^http://[^:/]+:", "http://127.0.0.1:", u)
    dur = 0
    auds = 1
    try:
        pr = subprocess.run(["ffmpeg", "-hide_banner", "-analyzeduration", "10M", "-probesize", "10M", "-i", u], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=8)
        info = (pr.stderr or "") + (pr.stdout or "")
        dm = re.search(r"Duration:\\s*(\\d+):(\\d+):(\\d+(?:\\.\\d+)?)", info)
        if dm:
            dur = int(dm.group(1))*3600 + int(dm.group(2))*60 + float(dm.group(3))
        a_matches = re.findall(r"Stream #0:\\d+.*?: Audio:", info)
        if a_matches:
            auds = len(a_matches)
    except Exception:
        pass
    return jsonify({"duration": round(dur), "audios": max(1, auds)})

@app.route("/tv_remux")
def tv_remux():
    u = request.args.get("u", "").strip()
    a_idx = int(request.args.get("a", 0))
    ss = float(request.args.get("ss", 0))
    if not u: return "Falta URL", 400
    m = re.search(r"/rd_proxy/([a-z0-9_]+)\\.mkv", u, re.I)
    if m:
        rk = m.group(1).lower()
        e = RD_STREAMS.get(rk) or RD_STREAMS.get(rk.split("_")[0])
        if e and e.get("url"): u = e["url"]
    elif u.startswith("http://") and ":5000/" not in u:
        u = re.sub(r"^http://[^:/]+:", "http://127.0.0.1:", u)
    if TV_FF_PROC[0] and TV_FF_PROC[0].poll() is None:
        try:
            TV_FF_PROC[0].kill()
            TV_FF_PROC[0].wait(timeout=1)
        except Exception:
            pass
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "warning",
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "4",
        "-analyzeduration", "20M", "-probesize", "20M",
        "-fflags", "+genpts+discardcorrupt"
    ]
    if ss > 0:
        cmd += ["-noaccurate_seek", "-ss", f"{ss:.2f}"]
    cmd += [
        "-i", u,
        "-map", "0:v:0",
        "-map", f"0:a:{a_idx}?",
        "-c:v", "copy",
        "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k",
        "-avoid_negative_ts", "make_zero",
        "-max_muxing_queue_size", "4096",
        "-f", "mp4",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "pipe:1"
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=131072)
        TV_FF_PROC[0] = proc
        first_chunk = proc.stdout.read(65536)
    except Exception as ex:
        return "FFmpeg err: " + str(ex), 500
    def gen():
        try:
            if first_chunk: yield first_chunk
            while True:
                c = proc.stdout.read(131072)
                if not c: break
                yield c
        finally:
            try: proc.kill()
            except Exception: pass
    return Response(gen(), mimetype="video/mp4", headers={"Cache-Control": "no-store"}, direct_passthrough=True)

@app.route("/raw/app.py")'''

s = s.replace('@app.route("/raw/app.py")', backend_routes, 1)

# 4. Vincular el script externo antes del cierre de </body>
s = s.replace("</body>", '<script src="/static/kop_player.js"></script></body>', 1)

open("app.py", "w", encoding="utf-8").write(s)
print("✅ app.py configurado limpiamente con backend de streaming.")

# 5. Crear el archivo JavaScript estático sin tocar la plantilla HTML
os.makedirs("static", exist_ok=True)
js_content = """// --- THE KOP CINEMA WEB PLAYER ---
(function() {
  var modalHtml = '<div id="kop-tv-modal" style="display:none;position:fixed;inset:0;background:rgba(4,7,15,0.98);z-index:10500;flex-direction:column;justify-content:space-between;backdrop-filter:blur(10px);">' +
    '<div style="display:flex;align-items:center;justify-content:space-between;padding:12px 14px;background:#0a0f1d;border-bottom:1px solid #1e293b;gap:10px;">' +
      '<div id="kop-tv-title" style="color:#f8fafc;font-weight:800;font-size:0.92rem;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">Reproductor Integrado</div>' +
      '<button type="button" onclick="kopTvClose()" style="padding:7px 13px;border-radius:8px;border:1px solid #ef4444;background:#991b1b;color:#fff;font-weight:800;font-size:0.78rem;cursor:pointer;">✕ Cerrar</button>' +
    '</div>' +
    '<div style="flex:1;display:flex;align-items:center;justify-content:center;background:#000;position:relative;overflow:hidden;width:100%;">' +
      '<video id="kop-tv-video" controls autoplay playsinline style="width:100%;max-height:100%;background:#000;outline:none;"></video>' +
    '</div>' +
    '<div style="display:flex;flex-direction:column;gap:8px;padding:12px 14px 20px 14px;background:#0a0f1d;border-top:1px solid #1e293b;">' +
      '<div style="display:flex;align-items:center;gap:10px;padding:2px 4px 6px 4px;">' +
        '<span id="kop-tv-cur-lbl" style="color:#38bdf8;font-weight:800;font-size:0.78rem;min-width:52px;font-variant-numeric:tabular-nums;">0:00:00</span>' +
        '<input id="kop-tv-slider" type="range" min="0" max="7200" value="0" step="1" oninput="kopTvSliderInput(this.value)" onchange="kopTvSliderCommit(this.value)" style="flex:1;accent-color:#38bdf8;height:6px;cursor:pointer;" />' +
        '<span id="kop-tv-dur-lbl" style="color:#94a3b8;font-weight:700;font-size:0.78rem;min-width:52px;text-align:right;font-variant-numeric:tabular-nums;">--:--:--</span>' +
      '</div>' +
      '<div style="display:flex;gap:6px;justify-content:center;flex-wrap:wrap;">' +
        '<button type="button" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #334155;background:#151e33;color:#f1f5f9;font-weight:700;font-size:0.75rem;" onclick="kopTvSeek(-60)">⏪ -1m</button>' +
        '<button type="button" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #334155;background:#151e33;color:#f1f5f9;font-weight:700;font-size:0.75rem;" onclick="kopTvSeek(-10)">-10s</button>' +
        '<button type="button" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #334155;background:#151e33;color:#f1f5f9;font-weight:700;font-size:0.75rem;" onclick="kopTvSeek(10)">+10s</button>' +
        '<button type="button" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #334155;background:#151e33;color:#f1f5f9;font-weight:700;font-size:0.75rem;" onclick="kopTvSeek(60)">+1m ⏩</button>' +
      '</div>' +
      '<div style="display:flex;gap:6px;justify-content:center;flex-wrap:wrap;">' +
        '<button type="button" id="kop-tv-mode-btn" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #38bdf8;background:#151e33;color:#38bdf8;font-weight:700;font-size:0.75rem;" onclick="kopTvToggleMode()">🔧 FFmpeg</button>' +
        '<button type="button" id="kop-tv-aud-btn" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #a855f7;background:#151e33;color:#d8b4fe;font-weight:700;font-size:0.75rem;" onclick="kopTvCycleAudio()">🔊 Pista 1</button>' +
        '<button type="button" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #10b981;background:#151e33;color:#34d399;font-weight:700;font-size:0.75rem;" onclick="kopTvPiP()">⧉ PiP</button>' +
        '<button type="button" class="btn" style="flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #f59e0b;background:#151e33;color:#fbbf24;font-weight:700;font-size:0.75rem;" onclick="kopTvFull()">⛶ Pantalla</button>' +
      '</div>' +
    '</div>' +
  '</div>';

  document.body.insertAdjacentHTML('beforeend', modalHtml);

  // Inyectar botón en el modal de selección de reproductores
  function checkAndInjectOption() {
    var smOpts = document.getElementById('stream-modal-options');
    if (smOpts && !document.getElementById('kop-web-play-btn')) {
      var btn = document.createElement('button');
      btn.id = 'kop-web-play-btn';
      btn.type = 'button';
      btn.style.cssText = 'margin-top:8px;width:100%;padding:11px;background:linear-gradient(135deg,#0284c7,#1d4ed8);border:1px solid #38bdf8;color:#fff;border-radius:10px;cursor:pointer;font-weight:800;font-size:0.84rem;display:block;';
      btn.textContent = '▶️ Reproductor Integrado (Web / Audio Dual)';
      btn.onclick = function() { startStreamAndOpen('web'); };
      smOpts.appendChild(btn);
    }
  }

  setInterval(checkAndInjectOption, 300);

  // Interceptar startStreamAndOpen
  var origStart = window.startStreamAndOpen;
  window.startStreamAndOpen = function(player) {
    if (player === 'web') {
      var movieTitle = (document.getElementById('stream-modal-movie') ? document.getElementById('stream-modal-movie').textContent : 'The Kop Cinema');
      if (typeof streamMagnet !== 'undefined' && (streamMagnet.indexOf('http://') === 0 || streamMagnet.indexOf('https://') === 0)) {
        kopOpenTvPlayer(streamMagnet, movieTitle);
        return;
      }
      var st = document.getElementById('stream-modal-status');
      if (st) { st.style.display = 'block'; st.textContent = 'Resolviendo con Real-Debrid...'; }
      fetch('/rd_stream', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({magnet: streamMagnet, file_idx: (typeof streamFileIdx !== 'undefined' ? streamFileIdx : -1)})
      }).then(function(r){ return r.json(); }).then(function(d){
        if (d && d.ok && d.url) {
          kopOpenTvPlayer(d.url, movieTitle);
        } else {
          alert('Error: ' + (d.error || 'No se pudo resolver el enlace en RD'));
          if (st) st.style.display = 'none';
        }
      }).catch(function(e){
        alert('Error conectando: ' + e);
        if (st) st.style.display = 'none';
      });
      return;
    }
    if (origStart) origStart.apply(this, arguments);
  };
})();

var kopTvRawUrl = '', kopTvRemux = true, kopTvAudio = 0, kopTvOffset = 0, kopTvTotalDur = 0, kopTvDragging = false, kopTvAudioCount = 2;

function kopFmtTime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h > 0 ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (s < 10 ? '0' : '') + s;
}

function kopOpenTvPlayer(rawUrl, title) {
  if (typeof closeStreamModal === 'function') closeStreamModal();
  kopTvRawUrl = rawUrl; kopTvAudio = 0; kopTvOffset = 0; kopTvTotalDur = 0; kopTvAudioCount = 2;
  kopTvRemux = !rawUrl.split('?')[0].toLowerCase().endsWith('.mp4');
  var m = document.getElementById('kop-tv-modal'), t = document.getElementById('kop-tv-title');
  if (t) t.textContent = title || 'The Kop Cinema';
  if (m) m.style.display = 'flex';
  var dl = document.getElementById('kop-tv-dur-lbl'); if (dl) dl.textContent = 'Cargando...';
  fetch('/tv_probe?u=' + encodeURIComponent(rawUrl)).then(function(r){return r.json();}).then(function(d){
    if (d && d.duration > 0) {
      kopTvTotalDur = d.duration;
      if (d.audios > 0) kopTvAudioCount = d.audios;
      var sl = document.getElementById('kop-tv-slider'); if (sl) sl.max = kopTvTotalDur;
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
    }
  }).catch(function(){});
  kopTvBindVideoEvents();
  kopTvReloadVideo();
}

function kopTvBindVideoEvents() {
  var v = document.getElementById('kop-tv-video');
  if (!v || v.dataset.bound === '1') return;
  v.dataset.bound = '1';
  v.addEventListener('loadedmetadata', function() {
    v.muted = false; v.volume = 1.0;
    if (!kopTvRemux && v.duration && isFinite(v.duration) && v.duration > 60) {
      kopTvTotalDur = Math.floor(v.duration);
      var sl = document.getElementById('kop-tv-slider'), dl = document.getElementById('kop-tv-dur-lbl');
      if (sl) sl.max = kopTvTotalDur;
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
    }
  });
  v.addEventListener('timeupdate', function() {
    if (kopTvDragging) return;
    var realPos = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
    var cl = document.getElementById('kop-tv-cur-lbl'), sl = document.getElementById('kop-tv-slider');
    if (cl) cl.textContent = kopFmtTime(realPos);
    if (sl && kopTvTotalDur > 0) sl.value = Math.min(kopTvTotalDur, Math.floor(realPos));
  });
}

function kopTvSliderInput(val) { kopTvDragging = true; var cl = document.getElementById('kop-tv-cur-lbl'); if (cl) cl.textContent = kopFmtTime(val); }

function kopTvSliderCommit(val) {
  kopTvDragging = false;
  var target = Math.max(0, parseInt(val || 0, 10)), v = document.getElementById('kop-tv-video');
  if (!kopTvRemux && v) { kopTvOffset = target; try { v.currentTime = target; } catch(e){} }
  else { kopTvOffset = target; kopTvReloadVideo(); }
}

function kopTvReloadVideo() {
  var v = document.getElementById('kop-tv-video'), mb = document.getElementById('kop-tv-mode-btn');
  if (!v) return;
  if (mb) mb.textContent = kopTvRemux ? '🔧 FFmpeg (AAC)' : '⚡ Directo';
  var ab = document.getElementById('kop-tv-aud-btn');
  if (ab) ab.textContent = '🔊 Pista ' + (kopTvAudio + 1);
  v.pause(); v.removeAttribute('src'); v.load();
  var src = kopTvRemux ? ('/tv_remux?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + Math.floor(kopTvOffset) + '&t=' + Date.now()) : kopTvRawUrl;
  setTimeout(function() {
    v.muted = false; v.volume = 1.0; v.src = src; v.load();
    if (!kopTvRemux && kopTvOffset > 0) {
      var tPos = kopTvOffset;
      var onData = function() { try { v.currentTime = tPos; } catch(e){} v.removeEventListener('loadeddata', onData); };
      v.addEventListener('loadeddata', onData);
    }
    var p = v.play(); if (p && p.catch) p.catch(function(){});
  }, 100);
}

function kopTvToggleMode() {
  var v = document.getElementById('kop-tv-video');
  if (v) { var cur = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0); if (cur > 0) kopTvOffset = cur; }
  kopTvRemux = !kopTvRemux; kopTvReloadVideo();
}

function kopTvCycleAudio() {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  var curPos = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0);
  if (curPos > 0) kopTvOffset = curPos;
  kopTvAudio = (kopTvAudio + 1) % Math.max(1, kopTvAudioCount);
  kopTvReloadVideo();
}

function kopTvSeek(sec) {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  if (!kopTvRemux) { var nextPos = Math.max(0, Math.floor(v.currentTime || 0) + sec); kopTvOffset = nextPos; try { v.currentTime = nextPos; } catch(e){} }
  else { var cur = kopTvOffset + Math.floor(v.currentTime || 0); kopTvOffset = Math.max(0, cur + sec); kopTvReloadVideo(); }
}

function kopTvPiP() { var v = document.getElementById('kop-tv-video'); if (v && v.requestPictureInPicture) v.requestPictureInPicture().catch(function(){}); }
function kopTvFull() { var v = document.getElementById('kop-tv-video'); if (!v) return; if (v.requestFullscreen) v.requestFullscreen(); else if (v.webkitEnterFullscreen) v.webkitEnterFullscreen(); }
function kopTvClose() {
  var v = document.getElementById('kop-tv-video');
  if (v) { v.pause(); v.removeAttribute('src'); v.load(); }
  var m = document.getElementById('kop-tv-modal'); if (m) m.style.display = 'none';
}
"""

open("static/kop_player.js", "w", encoding="utf-8").write(js_content)
print("✅ static/kop_player.js generado correctamente.")
