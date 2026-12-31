// ============================================================================
// THE KOP CINEMA - REPRODUCTOR INTEGRADO (CON SINCRONIZACION AUDIO DUAL + SUBS)
// ============================================================================
(function() {
  // 1. Inyectar CSS y Modal del Reproductor en el DOM sin tocar app.py
  var style = document.createElement('style');
  style.textContent = [
    '.wp-modal{display:none;position:fixed;inset:0;background:rgba(4,7,15,0.98);z-index:10500;flex-direction:column;justify-content:space-between;backdrop-filter:blur(10px);}',
    '.wp-top{display:flex;align-items:center;justify-content:space-between;padding:12px 14px;background:#0a0f1d;border-bottom:1px solid #1e293b;gap:10px;}',
    '.wp-title{color:#f8fafc;font-weight:800;font-size:0.92rem;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}',
    '.wp-close{padding:7px 13px;border-radius:8px;border:1px solid #ef4444;background:#991b1b;color:#fff;font-weight:800;font-size:0.78rem;cursor:pointer;}',
    '.wp-video-wrap{flex:1;display:flex;align-items:center;justify-content:center;background:#000;position:relative;overflow:hidden;width:100%;}',
    '.wp-video{width:100%;max-height:100%;background:#000;outline:none;}',
    '.wp-controls{display:flex;flex-direction:column;gap:8px;padding:12px 14px 20px 14px;background:#0a0f1d;border-top:1px solid #1e293b;}',
    '.wp-row{display:flex;gap:6px;justify-content:center;flex-wrap:wrap;}',
    '.wp-btn{flex:1;min-width:58px;padding:9px 6px;border-radius:9px;border:1px solid #334155;background:#151e33;color:#f1f5f9;font-weight:700;font-size:0.75rem;text-align:center;cursor:pointer;}',
    '.wp-btn:active{transform:scale(0.96);background:#1e293b;}'
  ].join('\n');
  document.head.appendChild(style);

  var modalWrap = document.createElement('div');
  modalWrap.id = 'kop-tv-modal';
  modalWrap.className = 'wp-modal';
  modalWrap.innerHTML = [
    '<div class="wp-top">',
    '  <div id="kop-tv-title" class="wp-title">Reproductor Integrado</div>',
    '  <button type="button" class="wp-close" onclick="kopTvClose()">✕ Cerrar</button>',
    '</div>',
    '<div class="wp-video-wrap">',
    '  <video id="kop-tv-video" class="wp-video" controls autoplay playsinline></video>',
    '</div>',
    '<div class="wp-controls">',
    '  <div style="display:flex;align-items:center;gap:10px;padding:2px 4px 6px 4px;">',
    '    <span id="kop-tv-cur-lbl" style="color:#38bdf8;font-weight:800;font-size:0.78rem;min-width:52px;font-variant-numeric:tabular-nums;">0:00:00</span>',
    '    <input id="kop-tv-slider" type="range" min="0" max="7200" value="0" step="1"',
    '           oninput="kopTvSliderInput(this.value)"',
    '           onchange="kopTvSliderCommit(this.value)"',
    '           style="flex:1;accent-color:#38bdf8;height:6px;cursor:pointer;" />',
    '    <span id="kop-tv-dur-lbl" style="color:#94a3b8;font-weight:700;font-size:0.78rem;min-width:52px;text-align:right;font-variant-numeric:tabular-nums;">--:--:--</span>',
    '  </div>',
    '  <div class="wp-row">',
    '    <button type="button" class="wp-btn" onclick="kopTvSeek(-60)">⏪ -1m</button>',
    '    <button type="button" class="wp-btn" onclick="kopTvSeek(-10)">-10s</button>',
    '    <button type="button" class="wp-btn" onclick="kopTvSeek(10)">+10s</button>',
    '    <button type="button" class="wp-btn" onclick="kopTvSeek(60)">+1m ⏩</button>',
    '  </div>',
    '  <div class="wp-row">',
    '    <button type="button" id="kop-tv-mode-btn" class="wp-btn" style="border-color:#38bdf8;color:#38bdf8;" onclick="kopTvToggleMode()">🔧 FFmpeg</button>',
    '    <button type="button" id="kop-tv-aud-btn" class="wp-btn" style="border-color:#a855f7;color:#d8b4fe;" onclick="kopTvCycleAudio()">🔊 Audio</button>',
    '    <button type="button" id="kop-tv-sub-btn" class="wp-btn" style="border-color:#ec4899;color:#f472b6;" onclick="kopToggleSubMenu()">🔤 Subs</button>',
    '    <button type="button" class="wp-btn" style="border-color:#10b981;color:#34d399;" onclick="kopTvPiP()">⧉ PiP</button>',
    '    <button type="button" class="wp-btn" style="border-color:#f59e0b;color:#fbbf24;" onclick="kopTvFull()">⛶ Pantalla</button>',
    '  </div>',
    '  <div id="kop-sub-menu" style="display:none;background:#151e33;border:1px solid #334155;border-radius:10px;padding:10px;max-height:150px;overflow-y:auto;margin-top:4px;">',
    '    <div style="font-size:0.75rem;color:#38bdf8;font-weight:700;margin-bottom:6px;display:flex;justify-content:space-between;align-items:center;">',
    '      <span>🔤 Subtítulos (YTS, SubDivX y Local)</span>',
    '      <label style="background:#0284c7;color:#fff;padding:3px 8px;border-radius:6px;cursor:pointer;font-size:0.7rem;">',
    '        📂 Importar .srt <input type="file" accept=".srt,.vtt,.sub" style="display:none" onchange="kopLoadLocalSub(event)">',
    '      </label>',
    '    </div>',
    '    <div id="kop-sub-list" style="display:flex;flex-direction:column;gap:4px;">',
    '      <div style="color:#94a3b8;font-size:0.72rem;">Toca "Subs" para buscar online o importa un archivo.</div>',
    '    </div>',
    '  </div>',
    '</div>'
  ].join('\n');
  document.body.appendChild(modalWrap);

  // 2. Insertar el boton "▶️ Reproductor Integrado (Web / Audio Dual)" arriba del boton "Cerrar" en #stream-modal
  function ensureWebPlayerButton() {
    if (document.getElementById('kop-web-player-trigger')) return;
    var modal = document.getElementById('stream-modal');
    if (!modal) return;
    var buttons = modal.querySelectorAll('button');
    var closeBtn = null;
    for (var i = 0; i < buttons.length; i++) {
      var oc = buttons[i].getAttribute('onclick') || '';
      if (oc.indexOf('closeStreamModal') !== -1) {
        closeBtn = buttons[i];
        break;
      }
    }
    if (closeBtn && closeBtn.parentNode) {
      var row = document.createElement('div');
      row.id = 'kop-web-player-trigger';
      row.style.cssText = 'display:flex;gap:2px;min-width:0;margin-top:8px;';
      row.innerHTML = '<button type="button" onclick="startStreamAndOpen(\'web\')" style="flex:1;min-width:0;padding:11px 6px;border-radius:10px 0 0 10px;background:linear-gradient(135deg,#0284c7,#1d4ed8);border:1px solid #38bdf8;color:#fff;cursor:pointer;font-weight:800;font-size:0.83rem;">▶️ Reproductor Integrado (Web / Dual)</button>' +
                      '<button type="button" class="fav-star-btn" data-player="web" onclick="toggleFavPlayer(\'web\', event)" style="width:40px;border-radius:0 10px 10px 0;background:#1e293b;border:1px solid #38bdf8;border-left:none;color:#94a3b8;cursor:pointer;font-size:1rem;">★</button>';
      closeBtn.parentNode.insertBefore(row, closeBtn);
      if (typeof renderFavStars === 'function') renderFavStars();
    }
  }
  ensureWebPlayerButton();
  setInterval(ensureWebPlayerButton, 500);

  // 3. Interceptar startStreamAndOpen('web') sin alterar VLC, Just Player ni MX Player
  var origStartStream = window.startStreamAndOpen;
  window.startStreamAndOpen = function(player) {
    if (player === 'web') {
      var movieEl = document.getElementById('stream-modal-movie');
      var movieTitle = movieEl ? movieEl.textContent.trim() : 'The Kop Cinema';
      if (typeof streamMagnet !== 'undefined' && (streamMagnet.indexOf('http://') === 0 || streamMagnet.indexOf('https://') === 0)) {
        kopOpenTvPlayer(streamMagnet, movieTitle);
        return;
      }
      var st = document.getElementById('stream-modal-status');
      if (st) {
        st.style.display = 'block';
        st.style.color = '#38bdf8';
        st.textContent = 'Desbloqueando stream con Real-Debrid...';
      }
      var fIdx = (typeof streamFileIdx !== 'undefined') ? streamFileIdx : -1;
      fetch('/rd_stream', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({magnet: streamMagnet, file_idx: fIdx})
      }).then(function(r) { return r.json(); }).then(function(d) {
        if (d && d.url) {
          if (st) st.style.display = 'none';
          kopOpenTvPlayer(d.url, movieTitle);
        } else {
          if (st) {
            st.style.color = '#ef4444';
            st.textContent = (d && d.error) ? d.error : 'No se pudo obtener el enlace.';
          }
        }
      }).catch(function(err) {
        if (st) {
          st.style.color = '#ef4444';
          st.textContent = 'Error de red: ' + err;
        }
      });
      return;
    }
    if (typeof origStartStream === 'function') {
      return origStartStream.apply(this, arguments);
    }
  };
})();

// ============================================================================
// LOGICA GLOBAL DEL REPRODUCTOR Y SINCRONIZADOR DE AUDIO AUXILIAR
// ============================================================================
var kopTvRawUrl = '', kopTvRemux = true, kopTvAudio = 0, kopTvOffset = 0, kopTvTotalDur = 0, kopTvDragging = false, kopTvAudioCount = 2, kopTvTracks = [], kopTvHistoryPushed = false;
var kopDirectAuxAudio = null, kopDirectAudioBase = 0, kopDirectSeeking = false, kopLastSyncCheck = 0;

function kopIsMp4(u) {
  if (!u) return false;
  return u.split('?')[0].toLowerCase().endsWith('.mp4');
}

function kopStopAuxAudio() {
  if (kopDirectAuxAudio) {
    try {
      kopDirectAuxAudio.pause();
      kopDirectAuxAudio.removeAttribute('src');
      kopDirectAuxAudio.load();
    } catch(e){}
  }
}

function kopSyncAuxAudio(forceReload) {
  var v = document.getElementById('kop-tv-video');
  if (!v || kopTvRemux || kopIsMp4(kopTvRawUrl)) {
    kopStopAuxAudio();
    return;
  }
  if (!kopDirectAuxAudio) kopDirectAuxAudio = new Audio();
  var vTime = v.currentTime || 0;
  var aTime = kopDirectAudioBase + (kopDirectAuxAudio.currentTime || 0);
  var drift = +(vTime - aTime).toFixed(3);
  if (forceReload || !kopDirectAuxAudio.src || Math.abs(drift) > 0.45) {
    kopDirectAudioBase = vTime;
    kopDirectAuxAudio.src = '/tv_audio?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + vTime.toFixed(3) + '&t=' + Date.now();
    kopDirectAuxAudio.load();
    if (!v.paused) {
      var pr = kopDirectAuxAudio.play();
      if (pr && pr.catch) pr.catch(function(){});
    }
  }
}

function kopFmtTime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h > 0 ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (s < 10 ? '0' : '') + s;
}

function kopUpdateAudBtn() {
  var ab = document.getElementById('kop-tv-aud-btn');
  if (!ab) return;
  var lbl = 'Pista ' + (kopTvAudio + 1);
  if (kopTvTracks && kopTvTracks[kopTvAudio] && kopTvTracks[kopTvAudio].lang) {
    lbl += ' (' + kopTvTracks[kopTvAudio].lang + ')';
  }
  ab.textContent = '🔊 ' + lbl;
}

function kopOpenTvPlayer(rawUrl, title) {
  if (typeof closeStreamModal === 'function') closeStreamModal();
  kopStopAuxAudio();
  kopTvRawUrl = rawUrl;
  kopTvAudio = 0;
  kopTvOffset = 0;
  kopTvTotalDur = 0;
  kopTvTracks = [];
  kopTvAudioCount = 2;
  kopTvRemux = !kopIsMp4(rawUrl);

  var m = document.getElementById('kop-tv-modal'), t = document.getElementById('kop-tv-title');
  if (t) t.textContent = title || 'The Kop Cinema';
  if (m) m.style.display = 'flex';
  if (!kopTvHistoryPushed) {
    try { history.pushState({kopPlayerOpen: true}, ''); kopTvHistoryPushed = true; } catch(e){}
  }
  var dl = document.getElementById('kop-tv-dur-lbl');
  if (dl) dl.textContent = 'Cargando...';
  kopUpdateAudBtn();

  fetch('/tv_probe?u=' + encodeURIComponent(rawUrl)).then(function(r){ return r.json(); }).then(function(d){
    if (d && d.duration > 0) {
      kopTvTotalDur = d.duration;
      if (d.audios > 0) kopTvAudioCount = d.audios;
      if (d.tracks) kopTvTracks = d.tracks;
      var sl = document.getElementById('kop-tv-slider');
      if (sl) sl.max = kopTvTotalDur;
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
      kopUpdateAudBtn();
    }
  }).catch(function(){});

  kopTvBindVideoEvents();
  kopTvReloadVideo();
}

window.addEventListener('popstate', function() {
  var m = document.getElementById('kop-tv-modal');
  if (m && m.style.display === 'flex') {
    kopTvHistoryPushed = false;
    kopTvClose(true);
  }
});

function kopTvBindVideoEvents() {
  var v = document.getElementById('kop-tv-video');
  if (!v || v.dataset.bound === '1') return;
  v.dataset.bound = '1';

  v.addEventListener('loadedmetadata', function() {
    v.muted = false;
    v.volume = 1.0;
    if (!kopTvRemux && v.duration && isFinite(v.duration) && v.duration > 60) {
      kopTvTotalDur = Math.floor(v.duration);
      var sl = document.getElementById('kop-tv-slider'), dl = document.getElementById('kop-tv-dur-lbl');
      if (sl) sl.max = kopTvTotalDur;
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
    }
  });

  v.addEventListener('play', function() {
    v.muted = false;
    if (!kopTvRemux && !kopIsMp4(kopTvRawUrl)) kopSyncAuxAudio(false);
  });

  v.addEventListener('pause', function() {
    if (kopDirectAuxAudio) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });

  v.addEventListener('seeking', function() {
    kopDirectSeeking = true;
    if (kopDirectAuxAudio) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });

  v.addEventListener('seeked', function() {
    kopDirectSeeking = false;
    if (!kopTvRemux && !kopIsMp4(kopTvRawUrl)) {
      setTimeout(function() { if (!kopDirectSeeking) kopSyncAuxAudio(true); }, 180);
    }
  });

  v.addEventListener('waiting', function() {
    if (kopDirectAuxAudio) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });

  v.addEventListener('playing', function() {
    if (!kopTvRemux && !kopIsMp4(kopTvRawUrl)) kopSyncAuxAudio(false);
  });

  v.addEventListener('timeupdate', function() {
    if (kopTvDragging) return;
    var realPos = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
    var cl = document.getElementById('kop-tv-cur-lbl'), sl = document.getElementById('kop-tv-slider');
    if (cl) cl.textContent = kopFmtTime(realPos);
    if (sl && kopTvTotalDur > 0) sl.value = Math.min(kopTvTotalDur, Math.floor(realPos));
    var now = Date.now();
    if (!kopTvRemux && !kopDirectSeeking && kopDirectAuxAudio && !v.paused && (now - kopLastSyncCheck > 1500) && !kopIsMp4(kopTvRawUrl)) {
      kopLastSyncCheck = now;
      if (Math.abs((v.currentTime || 0) - (kopDirectAudioBase + (kopDirectAuxAudio.currentTime || 0))) > 0.45) {
        kopSyncAuxAudio(true);
      }
    }
  });
}

function kopTvSliderInput(val) {
  kopTvDragging = true;
  var cl = document.getElementById('kop-tv-cur-lbl');
  if (cl) cl.textContent = kopFmtTime(val);
}

function kopTvSliderCommit(val) {
  kopTvDragging = false;
  var target = Math.max(0, parseInt(val || 0, 10)), v = document.getElementById('kop-tv-video');
  if (!kopTvRemux && v) {
    kopTvOffset = target;
    try { v.currentTime = target; } catch(e){}
  } else {
    kopTvOffset = target;
    kopTvReloadVideo();
  }
}

function kopTvReloadVideo() {
  var v = document.getElementById('kop-tv-video'), mb = document.getElementById('kop-tv-mode-btn');
  if (!v) return;
  kopStopAuxAudio();
  if (mb) mb.textContent = kopTvRemux ? '🔧 FFmpeg' : '⚡ Directo';
  kopUpdateAudBtn();
  v.pause();
  v.removeAttribute('src');
  v.load();
  var src = kopTvRemux
    ? ('/tv_remux?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + Math.floor(kopTvOffset) + '&t=' + Date.now())
    : kopTvRawUrl;
  setTimeout(function() {
    v.muted = false;
    v.volume = 1.0;
    v.src = src;
    v.load();
    if (!kopTvRemux && kopTvOffset > 0) {
      var targetTime = kopTvOffset;
      var restorePos = function() {
        try { v.currentTime = targetTime; } catch(e){}
        v.removeEventListener('loadeddata', restorePos);
      };
      v.addEventListener('loadeddata', restorePos);
    }
    var p = v.play();
    if (p && p.catch) p.catch(function(){});
  }, 120);
}

function kopTvToggleMode() {
  var v = document.getElementById('kop-tv-video');
  if (v) {
    var cur = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0);
    if (cur > 0) kopTvOffset = cur;
  }
  kopTvRemux = !kopTvRemux;
  kopTvReloadVideo();
}

function kopTvCycleAudio() {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  var curPos = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0);
  if (curPos > 0) kopTvOffset = curPos;
  kopTvAudio = (kopTvAudio + 1) % Math.max(1, kopTvAudioCount);
  kopUpdateAudBtn();
  if (!kopTvRemux) {
    if (!kopIsMp4(kopTvRawUrl)) {
      kopSyncAuxAudio(true);
    } else if (v.audioTracks && v.audioTracks.length > 1) {
      for (var i = 0; i < v.audioTracks.length; i++) {
        v.audioTracks[i].enabled = (i === (kopTvAudio % v.audioTracks.length));
      }
    }
    return;
  }
  kopTvReloadVideo();
}

function kopTvSeek(sec) {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  if (!kopTvRemux) {
    var nextPos = Math.max(0, Math.floor(v.currentTime || 0) + sec);
    kopTvOffset = nextPos;
    try { v.currentTime = nextPos; } catch(e){}
  } else {
    var cur = kopTvOffset + Math.floor(v.currentTime || 0);
    kopTvOffset = Math.max(0, cur + sec);
    kopTvReloadVideo();
  }
}

function kopTvPiP() {
  var v = document.getElementById('kop-tv-video');
  if (v && v.requestPictureInPicture) v.requestPictureInPicture().catch(function(){});
}

function kopTvFull() {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  if (v.requestFullscreen) v.requestFullscreen();
  else if (v.webkitEnterFullscreen) v.webkitEnterFullscreen();
}

function kopToggleSubMenu() {
  var sm = document.getElementById('kop-sub-menu');
  if (!sm) return;
  if (sm.style.display === 'none') {
    sm.style.display = 'block';
    kopFetchOnlineSubs();
  } else {
    sm.style.display = 'none';
  }
}

function kopFetchOnlineSubs() {
  var list = document.getElementById('kop-sub-list');
  if (!list) return;
  var titleEl = document.querySelector('.hero-title') || document.getElementById('kop-tv-title');
  var q = titleEl ? titleEl.textContent.trim() : '';
  list.innerHTML = '<div style="color:#94a3b8;font-size:0.72rem;">Buscando en YTS-Subs y SubDivX...</div>';
  fetch('/api/kop/subtitles?q=' + encodeURIComponent(q)).then(function(r){ return r.json(); }).then(function(d){
    var results = d.results || [];
    if (results.length === 0) {
      list.innerHTML = '<div style="color:#ef4444;font-size:0.72rem;">Sin resultados online. Usa "📂 Importar .srt".</div>';
      return;
    }
    list.innerHTML = '';
    for (var i = 0; i < results.length; i++) {
      (function(it) {
        var row = document.createElement('div');
        row.style.cssText = 'padding:6px 8px;background:#1e293b;border-radius:6px;cursor:pointer;font-size:0.74rem;color:#f1f5f9;display:flex;justify-content:space-between;align-items:center;';
        row.innerHTML = '<span>[' + it.source + '] ' + it.label + '</span><span style="color:#38bdf8;font-weight:700;">Aplicar</span>';
        row.onclick = function() { kopApplySubUrl(it.url); };
        list.appendChild(row);
      })(results[i]);
    }
  }).catch(function(){
    list.innerHTML = '<div style="color:#ef4444;font-size:0.72rem;">Error buscando subs.</div>';
  });
}

function kopApplySubUrl(subUrl) {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  v.innerHTML = '';
  var tr = document.createElement('track');
  tr.kind = 'subtitles';
  tr.label = 'Español';
  tr.srclang = 'es';
  tr.default = true;
  tr.src = '/sub_vtt_custom?url=' + encodeURIComponent(subUrl);
  v.appendChild(tr);
  if (v.textTracks && v.textTracks[0]) v.textTracks[0].mode = 'showing';
  if (typeof showToast === 'function') showToast('🔤 Subtítulo activado');
  var sm = document.getElementById('kop-sub-menu');
  if (sm) sm.style.display = 'none';
}

function kopLoadLocalSub(ev) {
  var file = ev.target.files[0];
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function(e) {
    var raw = e.target.result || '';
    var vtt = (raw.indexOf('WEBVTT') !== -1) ? raw : ("WEBVTT\n\n" + raw.replace(/(\d{2}:\d{2}:\d{2}),(\d{3})/g, '$1.$2'));
    var blobUrl = URL.createObjectURL(new Blob([vtt], {type: 'text/vtt'}));
    var v = document.getElementById('kop-tv-video');
    if (v) {
      v.innerHTML = '';
      var tr = document.createElement('track');
      tr.kind = 'subtitles';
      tr.label = 'Español (Local)';
      tr.srclang = 'es';
      tr.default = true;
      tr.src = blobUrl;
      v.appendChild(tr);
      if (v.textTracks && v.textTracks[0]) v.textTracks[0].mode = 'showing';
      if (typeof showToast === 'function') showToast('📂 Subtítulo local cargado');
    }
    var sm = document.getElementById('kop-sub-menu');
    if (sm) sm.style.display = 'none';
  };
  reader.readAsText(file);
}

function kopTvClose(fromPop) {
  kopStopAuxAudio();
  var v = document.getElementById('kop-tv-video');
  if (v) {
    v.pause();
    v.removeAttribute('src');
    v.load();
  }
  var m = document.getElementById('kop-tv-modal');
  if (m) m.style.display = 'none';
  if (!fromPop && kopTvHistoryPushed) {
    kopTvHistoryPushed = false;
    try { history.back(); } catch(e){}
  }
}
