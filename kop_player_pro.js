(function(){
  window.KOP_BASE_SUB_SYNC = 0.0;
  window.kopSubDelay = 0.0;
  window.kopMkvSubs = window.kopMkvSubs || [];
  window.kopActiveSubMode = 'none';
  window.kopActiveMkvIdx = -1;
  window.kopActiveExtUrl = '';
  window.kopSubCues = [];
  window.kopLiveSubSs = 0;
  window.kopSubAbs = true;
  var lastVttLen = 0, lastUrl = '', lastSeek = 0, lastPollPos = 0, lastPollTs = 0, subCueCursor = 0, stIdx = 0;
  var usrPaused = false, pipTrack = null, lastSubHtml = '', miniDragBound = false, miniTx = 0, miniTy = 0;
  var stList = [{l:'🎨 Amarillo M',c:'#fde047',s:'1.15rem'},{l:'🎨 Amarillo G',c:'#fde047',s:'1.42rem'},{l:'🎨 Blanco M',c:'#fff',s:'1.15rem'},{l:'🎨 Cian M',c:'#38bdf8',s:'1.18rem'}];

  function escHtml(s){
    return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }

  function lockLocalOnly(){
    if(!document.getElementById('kop-no-chrome-css')){
      var s = document.createElement('style'); s.id = 'kop-no-chrome-css';
      s.textContent = '#kop-tv-video::-webkit-media-controls,#kop-tv-video::-webkit-media-controls-enclosure,#kop-tv-video::-webkit-media-controls-panel,#kop-tv-video::-webkit-media-controls-overlay-play-button{display:none!important;opacity:0!important;pointer-events:none!important;}#kop-sub-picker{position:fixed!important;bottom:calc(146px + env(safe-area-inset-bottom, 0px))!important;left:50%!important;transform:translateX(-50%)!important;width:min(92vw,370px)!important;max-height:55dvh!important;overflow-y:auto!important;background:rgba(20,18,16,0.97)!important;border:1px solid rgba(255,255,255,0.13)!important;border-radius:18px!important;padding:12px!important;z-index:99999!important;box-shadow:0 20px 50px rgba(0,0,0,0.85)!important;}#kop-sub-picker.open{display:block!important;}#kop-tv-modal.kop-pip-mode{opacity:0.001!important;pointer-events:none!important;z-index:-1!important;}#kop-tv-modal.kop-mini-mode{position:fixed!important;z-index:99990!important;aspect-ratio:16/9!important;touch-action:none!important;will-change:transform!important;}#kop-tv-modal.kop-mini-mode .wp-video-wrap,#kop-tv-modal.kop-mini-mode .wp-video{width:100%!important;height:100%!important;max-height:100%!important;object-fit:contain!important;}';
      document.head.appendChild(s);
    }
    var v = document.getElementById('kop-tv-video');
    if(v){
      v.controls = false; v.removeAttribute('controls');
      var inNativePip = (document.pictureInPictureElement === v);
      if(v.textTracks){
        for(var i=0;i<v.textTracks.length;i++){
          if(inNativePip && v.textTracks[i] === pipTrack) continue;
          if(v.textTracks[i].mode !== 'disabled') v.textTracks[i].mode = 'disabled';
        }
      }
    }
    var m = document.getElementById('kop-tv-modal'), pk = document.getElementById('kop-sub-picker'), apk = document.getElementById('kop-aud-picker');
    if(m && pk && pk.parentElement !== m) m.appendChild(pk);
    if(m && apk && apk.parentElement !== m) m.appendChild(apk);
  }

  function toSec(s){
    var p = (s||'').trim().replace(',','.').split(':');
    return p.length===3 ? (+p[0]*3600 + +p[1]*60 + +p[2]) : (p.length===2 ? (+p[0]*60 + +p[1]) : (+p[0]||0));
  }

  window.kopParseSubContent = function(raw){
    var lines = (raw||'').replace(/\r\n?/g,'\n').split('\n'), cues = [], i = 0;
    var rx = /(\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}|\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}|\d{2}:\d{2}[.,]\d{1,3})/;
    while(i < lines.length){
      var m = lines[i].trim().match(rx);
      if(m){
        var st = toSec(m[1]), et = toSec(m[2]), tx = []; i++;
        while(i < lines.length && lines[i].trim() !== '' && !lines[i].match(rx)){ tx.push(lines[i]); i++; }
        var cl = tx.join('\n').replace(/\{[^}]*\}/g,'').replace(/<\/?[^>]+>/g,'').replace(/\\N/gi,'\n').trim();
        if(cl && et > st) cues.push({start:st, end:et, text:cl});
      } else i++;
    }
    cues.sort(function(a, b){ return a.start - b.start; });
    subCueCursor = 0;
    return cues;
  };

  function getVTime(){
    var v = document.getElementById('kop-tv-video'); if(!v) return 0;
    return ((typeof kopTvRemux!=='undefined' && kopTvRemux) ? (Number(kopTvOffset)||0) : 0) + (v.currentTime||0);
  }

  function getAnchorSs(ss){
    if(typeof ss === 'number') return Math.max(0, Math.floor(ss));
    return Math.max(0, Math.floor(getVTime()));
  }

  function findCueUpperBound(cues, t){
    var n = cues.length;
    if(!n || t < cues[0].start) return -1;
    var idx = subCueCursor;
    if(idx >= 0 && idx < n && cues[idx].start <= t){
      if(idx + 1 < n && cues[idx + 1].start <= t && (idx + 2 >= n || cues[idx + 2].start > t)){
        subCueCursor = idx + 1;
        return idx + 1;
      }
      if(idx + 1 >= n || cues[idx + 1].start > t) return idx;
    }
    var lo = 0, hi = n - 1, ans = -1;
    while(lo <= hi){
      var mid = (lo + hi) >> 1;
      if(cues[mid].start <= t){ ans = mid; lo = mid + 1; }
      else { hi = mid - 1; }
    }
    subCueCursor = ans >= 0 ? ans : 0;
    return ans;
  }

  function getActiveLines(){
    var cues = window.kopSubCues;
    if(window.kopActiveSubMode === 'none' || !cues.length) return [];
    var base = (window.kopActiveSubMode === 'mkv' && !window.kopSubAbs) ? (Number(window.kopLiveSubSs)||0) : 0;
    var t = (getVTime() - base) + window.KOP_BASE_SUB_SYNC + window.kopSubDelay;
    var hi = findCueUpperBound(cues, t);
    if(hi < 0) return [];
    var matched = [];
    for(var i = hi; i >= 0 && (t - cues[i].start) <= 30; i--){
      var c = cues[i];
      if(t >= c.start && t <= c.end && matched.indexOf(c.text) < 0){
        matched.push(c.text);
      }
    }
    matched.reverse();
    return matched.slice(0, 2);
  }

  function clearPipNativeTrack(){
    if(!pipTrack) return;
    try{
      pipTrack.mode = 'disabled';
      if(pipTrack.cues){
        for(var i = pipTrack.cues.length - 1; i >= 0; i--){
          pipTrack.removeCue(pipTrack.cues[i]);
        }
      }
    }catch(e){}
  }

  function syncPipNativeTrack(){
    var v = document.getElementById('kop-tv-video');
    if(!v || document.pictureInPictureElement !== v){
      clearPipNativeTrack();
      return;
    }
    if(window.kopActiveSubMode === 'none' || !window.kopSubCues.length || typeof window.VTTCue === 'undefined'){
      clearPipNativeTrack();
      return;
    }
    try{
      if(!pipTrack && v.addTextTrack){
        pipTrack = v.addTextTrack('subtitles', 'KopStream', 'es');
      }
      if(!pipTrack) return;
      pipTrack.mode = 'hidden';
      if(pipTrack.cues){
        for(var i = pipTrack.cues.length - 1; i >= 0; i--){
          pipTrack.removeCue(pipTrack.cues[i]);
        }
      }
      var isRemux = (typeof kopTvRemux !== 'undefined' && kopTvRemux);
      var off = isRemux ? (Number(kopTvOffset) || 0) : 0;
      var base = (window.kopActiveSubMode === 'mkv' && !window.kopSubAbs) ? (Number(window.kopLiveSubSs) || 0) : 0;
      var shift = window.KOP_BASE_SUB_SYNC + window.kopSubDelay;
      var nowV = v.currentTime || 0;
      // Add cues near current playback window (keeps native TextTrack instant & light even on 2000-cue files)
      var winMin = Math.max(0, nowV - 15);
      var winMax = nowV + 1800;
      for(var k = 0; k < window.kopSubCues.length; k++){
        var c = window.kopSubCues[k];
        var sT = c.start + base - off - shift;
        var eT = c.end + base - off - shift;
        if(eT <= winMin || sT > winMax) continue;
        if(sT < 0) sT = 0;
        if(eT > sT + 0.05){
          pipTrack.addCue(new window.VTTCue(sT, eT, c.text));
        }
      }
      pipTrack.mode = 'showing';
    }catch(e){}
  }

  function bindMiniDrag(m){
    if(miniDragBound || !m) return;
    miniDragBound = true;
    var dragging = false, sx = 0, sy = 0, bx = 0, by = 0;
    m.addEventListener('pointerdown', function(ev){
      if(!m.classList.contains('kop-mini-mode')) return;
      if(ev.target && ev.target.closest && ev.target.closest('button')) return;
      dragging = true;
      sx = ev.clientX; sy = ev.clientY;
      bx = miniTx; by = miniTy;
      try{ m.setPointerCapture(ev.pointerId); }catch(e){}
    });
    m.addEventListener('pointermove', function(ev){
      if(!dragging || !m.classList.contains('kop-mini-mode')) return;
      miniTx = Math.max(-window.innerWidth + 120, Math.min(window.innerWidth - 120, bx + (ev.clientX - sx)));
      miniTy = Math.max(-window.innerHeight + 90, Math.min(window.innerHeight - 90, by + (ev.clientY - sy)));
      m.style.transform = 'translate3d(' + miniTx + 'px,' + miniTy + 'px,0)';
    });
    var endDrag = function(){ dragging = false; };
    m.addEventListener('pointerup', endDrag);
    m.addEventListener('pointercancel', endDrag);
  }

  function renderSub(){
    if(window.kopActiveSubMode === 'none'){
      if(lastSubHtml !== ''){
        lastSubHtml = '';
        var ov0 = document.getElementById('kop-sub-overlay');
        if(ov0) ov0.innerHTML = '';
      }
      return;
    }
    var m = document.getElementById('kop-tv-modal');
    if(!m || m.style.display === 'none') return;
    var ov = document.getElementById('kop-sub-overlay'), v = document.getElementById('kop-tv-video');
    if(!ov || !v) return;
    if(document.pictureInPictureElement === v){
      if(lastSubHtml !== ''){ lastSubHtml = ''; ov.innerHTML = ''; }
      return;
    }
    var out = getActiveLines();
    var html = out.length ? ('<span>' + out.join('<br>').replace(/\n/g,'<br>') + '</span>') : '';
    if(html !== lastSubHtml){
      lastSubHtml = html;
      ov.innerHTML = html;
    }
  }

  function updBtn(txt){ var b = document.getElementById('kop-tv-sub-btn'); if(b) b.textContent = txt; }
  function getSidParam(){ return 'sid=' + encodeURIComponent(window.KOP_TV_SID || 'default'); }

  window.kopActivateMkvSub = function(idx, ss, skipFetch){
    if(typeof kopTvRawUrl === 'undefined' || !kopTvRawUrl) return;
    var subObj = (window.kopMkvSubs || []).find(function(x){ return x.idx === +idx; });
    if(subObj && subObj.is_image){
      if(typeof kopTvToast === 'function'){
        kopTvToast('🖼️ Subtítulo de imagen (' + (subObj.codec_label || 'PGS') + '): no soportado en web. Usa VLC/Just o elige un .SRT.', 3600);
      }
      return;
    }
    window.kopActiveSubMode = 'mkv';
    window.kopActiveMkvIdx = +idx;
    window.kopSubAbs = true;
    var s = getAnchorSs(ss);
    window.kopLiveSubSs = s;
    lastSeek = s;
    lastPollPos = s;
    lastPollTs = Date.now();
    subCueCursor = 0;
    lastVttLen = 0;
    window.kopSubCues = [];
    window._kopSuppressAutoSub = false;
    var shortLbl = subObj ? String(subObj.label || ('Pista #' + (+idx+1))).replace(/\s*\[[^\]]*\]\s*$/, '').slice(0, 16) : ('Pista #' + (+idx+1));
    updBtn('💬 ' + shortLbl);
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
    if(skipFetch) return;
    window._kopRemuxHasSub = false;
    fetch('/tv_direct_sub?' + getSidParam() + '&u=' + encodeURIComponent(kopTvRawUrl) + '&s=' + idx + '&ss=' + s + '&t=' + Date.now())
      .then(function(r){ return r.json(); })
      .then(function(res){
        if(res && res.is_image && typeof kopTvToast === 'function'){
          kopTvToast('🖼️ ' + (res.msg || 'Subtítulo de imagen (PGS/DVD): usa VLC/Just o un .SRT'), 3600);
          window.kopDisableSubs();
        }
      })
      .catch(function(){});
  };

  window.kopActivateExtSub = function(u){
    window.kopActiveSubMode = 'ext'; window.kopActiveExtUrl = u; window.kopLiveSubSs = 0; window.kopSubAbs = true; window._kopRemuxHasSub = false;
    window._kopSuppressAutoSub = false;
    updBtn('💬 Sub .SRT');
    fetch(u.replace('/sub_dl?','/sub_vtt?')).then(function(r){return r.text();}).then(function(t){ window.kopSubCues = window.kopParseSubContent(t); lastSubHtml=''; renderSub(); syncPipNativeTrack(); }).catch(function(){});
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  };

  window.kopDisableSubs = function(){
    window.kopActiveSubMode = 'none'; window.kopActiveMkvIdx = -1; window.kopActiveExtUrl = ''; window.kopSubCues = []; window._kopRemuxHasSub = false;
    window._kopSuppressAutoSub = true;
    lastSubHtml = '';
    var ov = document.getElementById('kop-sub-overlay'); if(ov) ov.innerHTML = ''; updBtn('💬 Sub: OFF');
    clearPipNativeTrack();
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  };

  window.kopForceMkvProbe = function(){
    if(typeof kopTvRawUrl === 'undefined' || !kopTvRawUrl) return;
    var pk = document.getElementById('kop-sub-picker');
    if(pk) pk.innerHTML = '<div style="padding:14px;text-align:center;color:#fde68a;font-size:0.8rem;">⏳ Escaneando todos los subtítulos del archivo...</div>';
    fetch('/tv_probe?force=1&' + getSidParam() + '&u=' + encodeURIComponent(kopTvRawUrl))
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(typeof window.kopApplyProbeData === 'function') window.kopApplyProbeData(d, false);
        else if(d && d.mkv_subs) window.kopMkvSubs = d.mkv_subs;
        window.kopRenderSubPicker();
      })
      .catch(function(){ window.kopRenderSubPicker(); });
  };

  window.kopRenderSubPicker = function(){
    lockLocalOnly();
    var pk = document.getElementById('kop-sub-picker'); if(!pk) return;
    var mkvCount = (window.kopMkvSubs || []).length;
    var h = '<div style="font-size:0.8rem;font-weight:800;color:#fde68a;margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;"><span>💬 Subtítulos (' + mkvCount + ' en archivo)</span><span onclick="event.stopPropagation();document.getElementById(\'kop-sub-picker\').classList.remove(\'open\')" style="cursor:pointer;padding:2px 7px;">✕</span></div>';
    h += '<div class="kop-sp-item' + (window.kopActiveSubMode==='none' ? ' active' : '') + '" onclick="event.stopPropagation();window.kopDisableSubs()"><span>🚫 Desactivar Subtítulos</span><span class="kop-sp-badge">OFF</span></div>';

    if(mkvCount > 0){
      window.kopMkvSubs.forEach(function(s){
        var isImg = !!s.is_image;
        var act = (!isImg && window.kopActiveSubMode==='mkv' && window.kopActiveMkvIdx===s.idx) ? ' active' : '';
        var cls = 'kop-sp-item' + act + (isImg ? ' is-image-sub' : '');
        var badge = isImg ? ((s.codec_label || 'PGS') + ' · VLC') : (s.codec_label || 'MKV');
        var prefix = act ? '✓ ' : (isImg ? '🖼️ ' : '');
        h += '<div class="' + cls + '" onclick="event.stopPropagation();window.kopActivateMkvSub(' + s.idx + ')"><span>' + prefix + escHtml(s.label || ('Sub #' + (s.idx + 1))) + '</span><span class="kop-sp-badge' + (isImg ? ' is-img' : '') + '">' + escHtml(badge) + '</span></div>';
      });
    }
    h += '<div class="kop-sp-item" onclick="event.stopPropagation();window.kopForceMkvProbe()" style="border-style:dashed;color:#fde68a;"><span>🔄 Re-escanear subtítulos internos del torrent</span><span>Probar</span></div>';

    // Deduplicate external Yify .SRT links across all torrent cards and show real version name
    var seenExt = new Set();
    var extIdx = 0;
    document.querySelectorAll('a.sub-dl-btn').forEach(function(a){
      var u = a.getAttribute('href');
      if(!u || seenExt.has(u)) return;
      seenExt.add(u);
      extIdx++;
      var card = a.closest('.sub-item-card');
      var verEl = card ? card.querySelector('.sub-item-version') : null;
      var verTxt = verEl ? verEl.textContent.trim().slice(0, 34) : ('Subtítulo .SRT #' + extIdx);
      var act = (window.kopActiveSubMode==='ext' && window.kopActiveExtUrl===u) ? ' active' : '';
      h += '<div class="kop-sp-item' + act + '" onclick="event.stopPropagation();window.kopActivateExtSub(\'' + u.replace(/'/g,"\\'") + '\')"><span>🌐 ' + escHtml(verTxt) + '</span><span class="kop-sp-badge">SRT</span></div>';
    });

    h += '<div class="kop-sp-item" onclick="event.stopPropagation();document.getElementById(\'kop-local-srt-inp\').click()"><span>📂 Cargar .SRT / .ASS del teléfono</span><span class="kop-sp-badge">Subir</span></div>';
    pk.innerHTML = h;
  };

  window.kopTvCycleSub = function(ev){
    if(ev && ev.stopPropagation) ev.stopPropagation();
    lockLocalOnly();
    var apk = document.getElementById('kop-aud-picker'); if(apk) apk.classList.remove('open');
    var st = document.getElementById('kop-sub-tools'); if(st) st.classList.remove('open');
    var cfgb = document.getElementById('kop-tv-cfg-sub-btn'); if(cfgb) cfgb.classList.remove('active');
    var pk = document.getElementById('kop-sub-picker'); if(!pk) return;
    if(pk.classList.contains('open')){ pk.classList.remove('open'); return; }
    window.kopRenderSubPicker(); pk.classList.add('open');
    fetch('/tv_live_state?' + getSidParam()).then(function(r){return r.json();}).then(function(d){
      if(typeof window.kopApplyProbeData === 'function') window.kopApplyProbeData(d, false);
      if(d.mkv_subs && d.mkv_subs.length){ window.kopMkvSubs = d.mkv_subs; window.kopRenderSubPicker(); }
      else if(!window.kopMkvSubs || !window.kopMkvSubs.length) window.kopForceMkvProbe();
    }).catch(function(){});
  };

  window.kopAutoStartSub = function(){
    lockLocalOnly();
    if(typeof kopTvRawUrl !== 'undefined' && kopTvRawUrl !== lastUrl){
      lastUrl = kopTvRawUrl;
      if(!window._kopRestoreSubActive){
        window.kopActiveSubMode = 'none'; window.kopActiveMkvIdx = -1;
        updBtn('💬 Sub: OFF');
      }
    }
    if(window.kopActiveSubMode === 'mkv' && window.kopActiveMkvIdx >= 0){
      var subObj = (window.kopMkvSubs || []).find(function(x){ return x.idx === window.kopActiveMkvIdx; });
      if(subObj){
        var shortLbl = String(subObj.label || ('Pista #' + (window.kopActiveMkvIdx + 1))).replace(/\s*\[[^\]]*\]\s*$/, '').slice(0, 16);
        updBtn('💬 ' + shortLbl);
      }
      return;
    }
    // Default: keep subtitles OFF until the user explicitly selects one from the picker
    if(window.kopActiveSubMode === 'none'){
      updBtn('💬 Sub: OFF');
    }
  };

  window.kopSetSubDelay = function(val){
    window.kopSubDelay = Math.round((+val || 0) * 10) / 10;
    var l = document.getElementById('kop-sub-delay-lbl');
    if(l) l.textContent = (window.kopSubDelay > 0 ? '+' : '') + window.kopSubDelay.toFixed(1) + 's';
    renderSub(); syncPipNativeTrack();
  };

  window.kopAdjustSubDelay = function(d, rst){
    window.kopSetSubDelay(rst ? 0.0 : (window.kopSubDelay + (+d||0)));
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  };

  window.kopToggleSubTools = function(ev){
    if(ev && ev.stopPropagation) ev.stopPropagation();
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
    var apk = document.getElementById('kop-aud-picker'); if(apk) apk.classList.remove('open');
    var t = document.getElementById('kop-sub-tools');
    var b = document.getElementById('kop-tv-cfg-sub-btn');
    if(t){
      var isOpen = t.classList.toggle('open');
      if(b) b.classList.toggle('active', isOpen);
    }
  };

  window.kopSubStyleIdx = 0;
  window.kopSetSubStyle = function(idx){
    stIdx = ((parseInt(idx, 10) || 0) % stList.length + stList.length) % stList.length;
    window.kopSubStyleIdx = stIdx;
    var s = stList[stIdx], ov = document.getElementById('kop-sub-overlay'), b = document.getElementById('kop-sub-style-btn');
    if(ov){ ov.style.color = s.c; ov.style.fontSize = s.s; } if(b) b.textContent = s.l;
  };

  window.kopCycleSubStyle = function(){
    window.kopSetSubStyle(stIdx + 1);
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  };

  window.kopHandleLocalSrt = function(inp){
    if(!inp||!inp.files||!inp.files[0]) return;
    var r = new FileReader();
    r.onload = function(e){ window.kopSubCues = window.kopParseSubContent(e.target.result); window.kopActiveSubMode = 'local'; window.kopLiveSubSs = 0; window.kopSubAbs = true; updBtn('💬 Sub Local'); lastSubHtml=''; renderSub(); syncPipNativeTrack(); };
    r.readAsText(inp.files[0], 'UTF-8');
  };

  window.kopExpandFromMini = function(ev){
    if(ev && ev.stopPropagation) ev.stopPropagation();
    clearPipNativeTrack();
    if(document.pictureInPictureElement && document.exitPictureInPicture) document.exitPictureInPicture().catch(function(){});
    var m = document.getElementById('kop-tv-modal');
    if(m){
      m.classList.remove('kop-pip-mode');
      m.classList.remove('kop-mini-mode');
      m.classList.remove('kop-fs-idle');
      miniTx = 0; miniTy = 0;
      m.style.transform = '';
    }
    if(m && m.style.display !== 'none' && typeof window.kopFxPause === 'function') window.kopFxPause(false);
    if(m && m.style.display !== 'none' && typeof window.kopFxRefresh === 'function') setTimeout(window.kopFxRefresh, 60);
  };

  window.kopTvPiP = function(){ window.kopTvToggleMini(); };

  window.kopTvToggleMini = function(ev){
    if(ev && ev.stopPropagation) ev.stopPropagation();
    var m = document.getElementById('kop-tv-modal'), v = document.getElementById('kop-tv-video'); if(!m||!v) return;
    if(document.pictureInPictureElement || m.classList.contains('kop-pip-mode') || m.classList.contains('kop-mini-mode')){ window.kopExpandFromMini(); return; }
    if(document.fullscreenElement || document.webkitFullscreenElement){ if(document.exitFullscreen) document.exitFullscreen().catch(function(){}); else if(document.webkitExitFullscreen) document.webkitExitFullscreen(); }

    // Pause WebGL CAS immediately so GPU renders native hardware video at full smooth FPS
    if(typeof window.kopFxPause === 'function') window.kopFxPause(true);

    var fbMini = function(){
      m.classList.remove('kop-pip-mode');
      m.classList.add('kop-mini-mode');
      miniTx = 0; miniTy = 0;
      m.style.transform = 'translate3d(0,0,0)';
      bindMiniDrag(m);
    };

    // Zero-copy native hardware Picture-in-Picture directly on #kop-tv-video (no canvas/captureStream stutter!)
    var canNativePip = !!(document.pictureInPictureEnabled && v.requestPictureInPicture && !v.disablePictureInPicture && v.readyState >= 1);
    if(canNativePip){
      try{
        v.requestPictureInPicture().then(function(){
          m.classList.remove('kop-mini-mode');
          m.classList.add('kop-pip-mode');
          syncPipNativeTrack();
        }).catch(function(){
          fbMini();
        });
      }catch(e){
        fbMini();
      }
    } else {
      fbMini();
    }
  };

  window.kopTvFull = function(){
    var m = document.getElementById('kop-tv-modal'); if(!m) return;
    window.kopExpandFromMini();
    if(document.fullscreenElement || document.webkitFullscreenElement){ if(document.exitFullscreen) document.exitFullscreen(); else if(document.webkitExitFullscreen) document.webkitExitFullscreen(); }
    else { if(m.requestFullscreen) m.requestFullscreen(); else if(m.webkitRequestFullscreen) m.webkitRequestFullscreen(); }
    if(typeof window.kopFxRefresh === 'function') setTimeout(window.kopFxRefresh, 120);
  };

  window.kopTvTogglePlay = function(){
    var v=document.getElementById('kop-tv-video'), b=document.getElementById('kop-tv-play-btn');
    if(v){
      if(v.paused){
        usrPaused=false;
        v.play().catch(function(){});
        if(typeof kopDirectAuxAudio !== 'undefined' && kopDirectAuxAudio && kopDirectAuxAudio.getAttribute && kopDirectAuxAudio.getAttribute('src') && !kopTvRemux){
          kopDirectAuxAudio.play().catch(function(){});
        }
        if(b) b.textContent='⏸️ Pausa';
      } else {
        usrPaused=true;
        v.pause();
        if(typeof kopDirectAuxAudio !== 'undefined' && kopDirectAuxAudio){
          try{ kopDirectAuxAudio.pause(); }catch(e){}
        }
        if(b) b.textContent='▶️ Play';
      }
    }
  };

  window.kopToggleUiOrPlay = function(){
    var pk = document.getElementById('kop-sub-picker');
    if(pk && pk.classList.contains('open')){ pk.classList.remove('open'); return; }
    var apk = document.getElementById('kop-aud-picker');
    if(apk && apk.classList.contains('open')){ apk.classList.remove('open'); return; }
    var st = document.getElementById('kop-sub-tools');
    if(st && st.classList.contains('open')){
      st.classList.remove('open');
      var cfgb = document.getElementById('kop-tv-cfg-sub-btn'); if(cfgb) cfgb.classList.remove('active');
      return;
    }
    var m = document.getElementById('kop-tv-modal');
    if(m){
      m.classList.toggle('kop-fs-idle');
      if(!m.classList.contains('kop-fs-idle') && typeof window.kopSyncHudClock === 'function') window.kopSyncHudClock();
    }
  };

  /* === KOP FORMATOS DE PANTALLA 20:9 (S20 FE) + ZOOM FINO (v35) === */
  var ASP_ORDER = ['original', 'cine21', 'cover', 'zoom15', 'wide', 'fill'];
  var ASP_MODES = {
    original: { fit: 'contain', sx: 1.0,  sy: 1.0,  icon: '📐', btn: '📐 Original',      hud: '📐 Original (sin recorte)' },
    cine21:   { fit: 'contain', sx: 1.34, sy: 1.34, icon: '🎬', btn: '🎬 Cine 21:9',     hud: '🎬 Cine 21:9 (sin barras negras)' },
    cover:    { fit: 'cover',   sx: 1.0,  sy: 1.0,  icon: '📱', btn: '📱 Llenar 20:9',   hud: '📱 Llenar 20:9 (proporcional)' },
    zoom15:   { fit: 'contain', sx: 1.16, sy: 1.16, icon: '🔍', btn: '🔍 Zoom +16%',     hud: '🔍 Zoom suave +16%' },
    wide:     { fit: 'contain', sx: 1.14, sy: 1.04, icon: '🖥️', btn: '🖥️ Suave 18:9',    hud: '🖥️ Panorámico suave 18:9' },
    fill:     { fit: 'fill',    sx: 1.0,  sy: 1.0,  icon: '↔️', btn: '↔️ Toda Pantalla', hud: '↔️ Toda la pantalla (100%)' }
  };
  var aspKey = 'original';
  var extraZoom = 100;
  try {
    var savedAsp = localStorage.getItem('kop_aspect_mode') || 'original';
    if (ASP_MODES[savedAsp]) aspKey = savedAsp;
  } catch(e) {}

  function applyAspectToVideo() {
    var v = document.getElementById('kop-tv-video');
    var cfg = ASP_MODES[aspKey] || ASP_MODES.original;
    var z = Math.max(100, Math.min(165, extraZoom)) / 100;
    if (v) {
      v.style.setProperty('object-fit', cfg.fit, 'important');
      var tx = +(cfg.sx * z).toFixed(3);
      var ty = +(cfg.sy * z).toFixed(3);
      if (Math.abs(tx - 1.0) > 0.002 || Math.abs(ty - 1.0) > 0.002) {
        v.style.setProperty('transform', 'scale(' + tx + ', ' + ty + ')', 'important');
      } else {
        v.style.removeProperty('transform');
      }
    }
    var b = document.getElementById('kop-tv-aspect-btn');
    if (b) b.textContent = cfg.btn;
    var qb = document.getElementById('kop-tv-quick-asp-btn');
    if (qb) {
      qb.textContent = cfg.icon || '📐';
      qb.title = 'Formato: ' + cfg.btn;
      qb.classList.toggle('is-active', aspKey !== 'original' || extraZoom !== 100);
    }
    document.querySelectorAll('.kop-asp-chip[data-asp]').forEach(function(ch){
      ch.classList.toggle('active', ch.getAttribute('data-asp') === aspKey);
    });
    var zl = document.getElementById('kop-zoom-val');
    if (zl) zl.textContent = extraZoom + '%';
    if (typeof window.kopFxRefresh === 'function') window.kopFxRefresh();
  }

  window.kopSetAspectMode = function(key, silent) {
    if (!ASP_MODES[key]) key = 'original';
    aspKey = key;
    extraZoom = 100;
    try { localStorage.setItem('kop_aspect_mode', key); } catch(e){}
    applyAspectToVideo();
    if (!silent) fxShowHud(ASP_MODES[key].hud);
  };

  window.kopAdjustZoom = function(delta, reset) {
    if (reset) extraZoom = 100;
    else extraZoom = Math.max(100, Math.min(165, extraZoom + (+delta || 0)));
    applyAspectToVideo();
    fxShowHud(extraZoom === 100 ? '🔍 Zoom 100% (base)' : ('🔍 Zoom ' + extraZoom + '%'));
  };

  window.kopTvCycleAspect = function(){
    var idx = ASP_ORDER.indexOf(aspKey);
    var next = ASP_ORDER[(idx + 1) % ASP_ORDER.length];
    window.kopSetAspectMode(next, false);
  };

  /* === KOP WEBGL2 AMD FIDELITYFX CAS v2 + CLARIDAD LOCAL (v35) === */
  var FX_ORDER = ['off', 'cine', 'ultra', 'anime', 'hdr'];
  var FX_PROFILES = {
    off:   { label: 'Original',   btn: '✨ Imagen: Original', hud: 'Imagen Original (HW)',            sharp: 0.0,  clarity: 0.0,  lineDark: 0.0,  noiseGate: 0.015, contrast: 0.0,  vibrance: 0.0,  shadowLift: 0.0,  gamma: 1.0  },
    cine:  { label: 'Cine CAS',   btn: '✨ Imagen: Cine',     hud: '✨ Cine · CAS + Micro-contraste', sharp: 0.85, clarity: 0.22, lineDark: 0.0,  noiseGate: 0.018, contrast: 0.14, vibrance: 0.14, shadowLift: 0.02, gamma: 1.0  },
    ultra: { label: 'Ultra CAS+', btn: '🔥 Imagen: Ultra',    hud: '🔥 Ultra Nítido · CAS+ HD',       sharp: 1.35, clarity: 0.38, lineDark: 0.0,  noiseGate: 0.014, contrast: 0.20, vibrance: 0.20, shadowLift: 0.04, gamma: 0.99 },
    anime: { label: 'Anime',      btn: '🎌 Imagen: Anime',    hud: '🎌 Anime · Tinta + Color Vivo',   sharp: 1.15, clarity: 0.26, lineDark: 0.26, noiseGate: 0.012, contrast: 0.18, vibrance: 0.32, shadowLift: 0.0,  gamma: 0.97 },
    hdr:   { label: 'Noche/HDR',  btn: '🌙 Imagen: HDR+',     hud: '🌙 Noche / Recuperación HDR+',    sharp: 0.78, clarity: 0.28, lineDark: 0.0,  noiseGate: 0.016, contrast: 0.24, vibrance: 0.34, shadowLift: 0.22, gamma: 0.84 }
  };
  window.kopImgProfiles = FX_PROFILES;

  var fxState = {
    profile: 'off',
    strength: 100,
    bright: 1.0,
    paused: false,
    comparing: false,
    glFailed: false,
    gl: null,
    prog: null,
    tex: null,
    texW: 0,
    texH: 0,
    cw: 0,
    ch: 0,
    sizeDirty: true,
    uniformKey: '',
    loc: null,
    canvas: null,
    running: false,
    rafId: 0,
    rvfcId: 0
  };

  try {
    var savedProf = localStorage.getItem('kop_img_profile') || 'off';
    if (FX_PROFILES[savedProf]) fxState.profile = savedProf;
    var savedStr = parseInt(localStorage.getItem('kop_img_strength') || '100', 10);
    if (isFinite(savedStr) && savedStr >= 50 && savedStr <= 150) fxState.strength = savedStr;
  } catch(e) {}

  function fxShowHud(msg) {
    var hud = document.getElementById('kop-gesture-hud');
    if (!hud) return;
    hud.textContent = msg;
    hud.classList.add('show');
    clearTimeout(window._kopFxHudTmr);
    window._kopFxHudTmr = setTimeout(function(){ hud.classList.remove('show'); }, 1100);
  }

  function fxCompile(gl, type, src) {
    var sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      try { gl.deleteShader(sh); } catch(e){}
      return null;
    }
    return sh;
  }

  function fxInitGl() {
    if (fxState.glFailed) return false;
    if (fxState.gl && fxState.prog) return true;
    var cv = document.getElementById('kop-tv-gl');
    if (!cv) {
      var wrap = document.getElementById('kop-video-wrap');
      if (!wrap) return false;
      cv = document.createElement('canvas');
      cv.id = 'kop-tv-gl';
      cv.className = 'kop-tv-gl';
      var vidEl = document.getElementById('kop-tv-video');
      if (vidEl && vidEl.nextSibling) wrap.insertBefore(cv, vidEl.nextSibling);
      else wrap.appendChild(cv);
    }
    fxState.canvas = cv;
    var opts = { alpha: false, antialias: false, depth: false, stencil: false, premultipliedAlpha: false, preserveDrawingBuffer: false, powerPreference: 'high-performance' };
    var gl = null;
    try { gl = cv.getContext('webgl2', opts) || cv.getContext('webgl', opts) || cv.getContext('experimental-webgl', opts); } catch(e) {}
    if (!gl) { fxState.glFailed = true; return false; }

    var vsSrc = [
      'attribute vec2 a_pos;',
      'attribute vec2 a_uv;',
      'uniform vec2 u_scale;',
      'varying vec2 v_uv;',
      'void main() {',
      '  v_uv = a_uv;',
      '  gl_Position = vec4(a_pos * u_scale, 0.0, 1.0);',
      '}'
    ].join('\n');

    var fsSrc = [
      'precision highp float;',
      'varying vec2 v_uv;',
      'uniform sampler2D u_tex;',
      'uniform vec2 u_texel;',
      'uniform float u_sharp;',
      'uniform float u_clarity;',
      'uniform float u_lineDark;',
      'uniform float u_noiseGate;',
      'uniform float u_contrast;',
      'uniform float u_vibrance;',
      'uniform float u_shadowLift;',
      'uniform float u_gamma;',
      'uniform float u_bright;',
      'float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }',
      'void main() {',
      '  vec3 c = texture2D(u_tex, v_uv).rgb;',
      '  float lC = luma(c);',
      '  if (u_sharp > 0.001 || u_clarity > 0.001) {',
      '    vec3 n  = texture2D(u_tex, v_uv + vec2(0.0, -u_texel.y)).rgb;',
      '    vec3 s  = texture2D(u_tex, v_uv + vec2(0.0,  u_texel.y)).rgb;',
      '    vec3 w  = texture2D(u_tex, v_uv + vec2(-u_texel.x, 0.0)).rgb;',
      '    vec3 e  = texture2D(u_tex, v_uv + vec2( u_texel.x, 0.0)).rgb;',
      '    float lN = luma(n); float lS = luma(s); float lW = luma(w); float lE = luma(e);',
      '    float mnL = min(min(min(lN, lS), min(lW, lE)), lC);',
      '    float mxL = max(max(max(lN, lS), max(lW, lE)), lC);',
      '    float avg1 = 0.25 * (lN + lS + lW + lE);',
      '    float detail1 = lC - avg1;',
      '    float localRange = mxL - mnL;',
      '    float noiseMask = smoothstep(u_noiseGate, u_noiseGate + 0.04, localRange);',
      '    float haloGuard = 1.0 - 0.55 * smoothstep(0.32, 0.78, localRange);',
      '    float dSharp = clamp(detail1 * u_sharp * noiseMask * haloGuard, -0.26, 0.26);',
      '    float dClar = 0.0;',
      '    if (u_clarity > 0.001) {',
      '      vec2 t2 = u_texel * 2.25;',
      '      float lNW = luma(texture2D(u_tex, v_uv + vec2(-t2.x, -t2.y)).rgb);',
      '      float lNE = luma(texture2D(u_tex, v_uv + vec2( t2.x, -t2.y)).rgb);',
      '      float lSW = luma(texture2D(u_tex, v_uv + vec2(-t2.x,  t2.y)).rgb);',
      '      float lSE = luma(texture2D(u_tex, v_uv + vec2( t2.x,  t2.y)).rgb);',
      '      float avg2 = 0.25 * (lNW + lNE + lSW + lSE);',
      '      dClar = clamp((lC - avg2) * u_clarity * noiseMask, -0.14, 0.14);',
      '    }',
      '    float dLine = 0.0;',
      '    if (u_lineDark > 0.001 && detail1 < -0.015) {',
      '      dLine = clamp(detail1 * u_lineDark * 1.4, -0.16, 0.0);',
      '    }',
      '    c = clamp(c + vec3(dSharp + dClar + dLine), 0.0, 1.0);',
      '  }',
      '  if (u_shadowLift > 0.001) {',
      '    float y = luma(c);',
      '    float lift = u_shadowLift * pow(1.0 - y, 2.1) * smoothstep(0.0, 0.05, y);',
      '    c = clamp(c + vec3(lift), 0.0, 1.0);',
      '  }',
      '  if (abs(u_gamma - 1.0) > 0.001) {',
      '    c = pow(max(c, vec3(0.0001)), vec3(u_gamma));',
      '  }',
      '  if (u_contrast > 0.001) {',
      '    vec3 sc = c * c * (3.0 - 2.0 * c);',
      '    c = mix(c, sc, u_contrast);',
      '  }',
      '  if (u_vibrance > 0.001) {',
      '    float avg = luma(c);',
      '    float sat = max(c.r, max(c.g, c.b)) - min(c.r, min(c.g, c.b));',
      '    float boost = u_vibrance * (1.0 - clamp(sat * 1.15, 0.0, 1.0));',
      '    c = clamp(mix(vec3(avg), c, 1.0 + boost), 0.0, 1.0);',
      '  }',
      '  c = clamp(c * u_bright, 0.0, 1.0);',
      '  gl_FragColor = vec4(c, 1.0);',
      '}'
    ].join('\n');

    var vs = fxCompile(gl, gl.VERTEX_SHADER, vsSrc);
    var fs = fxCompile(gl, gl.FRAGMENT_SHADER, fsSrc);
    if (!vs || !fs) { fxState.glFailed = true; return false; }

    var prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      fxState.glFailed = true;
      return false;
    }

    var buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([
      -1, -1, 0, 1,
       1, -1, 1, 1,
      -1,  1, 0, 0,
       1,  1, 1, 0
    ]), gl.STATIC_DRAW);

    gl.useProgram(prog);
    var aPos = gl.getAttribLocation(prog, 'a_pos');
    var aUv = gl.getAttribLocation(prog, 'a_uv');
    gl.enableVertexAttribArray(aPos);
    gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 16, 0);
    gl.enableVertexAttribArray(aUv);
    gl.vertexAttribPointer(aUv, 2, gl.FLOAT, false, 16, 8);

    var tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

    fxState.gl = gl;
    fxState.prog = prog;
    fxState.tex = tex;
    fxState.loc = {
      u_scale: gl.getUniformLocation(prog, 'u_scale'),
      u_texel: gl.getUniformLocation(prog, 'u_texel'),
      u_sharp: gl.getUniformLocation(prog, 'u_sharp'),
      u_clarity: gl.getUniformLocation(prog, 'u_clarity'),
      u_lineDark: gl.getUniformLocation(prog, 'u_lineDark'),
      u_noiseGate: gl.getUniformLocation(prog, 'u_noiseGate'),
      u_contrast: gl.getUniformLocation(prog, 'u_contrast'),
      u_vibrance: gl.getUniformLocation(prog, 'u_vibrance'),
      u_shadowLift: gl.getUniformLocation(prog, 'u_shadowLift'),
      u_gamma: gl.getUniformLocation(prog, 'u_gamma'),
      u_bright: gl.getUniformLocation(prog, 'u_bright')
    };

    cv.addEventListener('webglcontextlost', function(e){
      e.preventDefault();
      fxState.gl = null; fxState.prog = null; fxState.tex = null;
      fxState.texW = 0; fxState.texH = 0; fxState.sizeDirty = true; fxState.uniformKey = '';
      fxApplyFallbackCss();
    });
    return true;
  }

  function isNativeHdrStream() {
    var ht = String(window.kopTvHdrType || (typeof kopTvHdrType !== 'undefined' ? kopTvHdrType : '') || '').toUpperCase();
    return ht === 'HDR10' || ht === 'HDR10+' || ht === 'HLG' || ht === 'HDR';
  }

  function fxApplyFallbackCss() {
    var v = document.getElementById('kop-tv-video');
    var cv = fxState.canvas || document.getElementById('kop-tv-gl');
    if (cv) cv.style.display = 'none';
    if (!v) return;
    v.classList.remove('kop-sharp-on', 'kop-fx-ultra', 'kop-fx-hdr', 'kop-fx-anime');
    if (fxState.profile === 'off' || fxState.comparing) return;
    // Keep filter:none on native HDR10/HLG streams unless user explicitly chose 'hdr' (Night/HDR+)
    // so Chrome Android preserves true 10-bit hardware HDR tone-mapping instead of dropping to SDR 8-bit.
    if (isNativeHdrStream() && fxState.profile !== 'hdr') return;
    if (fxState.profile === 'hdr') v.classList.add('kop-fx-hdr');
    else if (fxState.profile === 'anime') v.classList.add('kop-fx-anime');
    else if (fxState.profile === 'ultra') v.classList.add('kop-fx-ultra');
    else v.classList.add('kop-sharp-on');
  }

  function fxClearFallbackCss() {
    var v = document.getElementById('kop-tv-video');
    if (v) v.classList.remove('kop-sharp-on', 'kop-fx-ultra', 'kop-fx-hdr', 'kop-fx-anime');
  }

  function fxSyncCanvasSize(v) {
    var cv = fxState.canvas;
    if (!cv || !v) return false;
    var wrap = document.getElementById('kop-video-wrap') || v.parentElement;
    var rect = wrap ? wrap.getBoundingClientRect() : v.getBoundingClientRect();
    var dpr = Math.min(window.devicePixelRatio || 1, 1.25);
    var cw = Math.max(2, Math.round(rect.width * dpr));
    var ch = Math.max(2, Math.round(rect.height * dpr));
    var maxSide = 1280;
    if (cw > maxSide || ch > maxSide) {
      var sc = maxSide / Math.max(cw, ch);
      cw = Math.max(2, Math.round(cw * sc));
      ch = Math.max(2, Math.round(ch * sc));
    }
    if (cv.width !== cw || cv.height !== ch) {
      cv.width = cw;
      cv.height = ch;
    }
    fxState.cw = cw;
    fxState.ch = ch;
    fxState.sizeDirty = false;
    if (fxState.gl) fxState.gl.viewport(0, 0, cw, ch);
    return true;
  }

  function fxRenderOnce() {
    if (fxState.profile === 'off' || fxState.paused || fxState.comparing) return;
    var m = document.getElementById('kop-tv-modal');
    var v = document.getElementById('kop-tv-video');
    if (!m || m.style.display === 'none' || m.classList.contains('kop-pip-mode') || !v) return;
    if (v.readyState < 2 || !v.videoWidth || !v.videoHeight) return;

    // On native HDR10/HLG streams, 4K/UHD (>=2400px), or mobile HD/FHD (>=1280px), keep Android's zero-copy
    // Hardware Video Overlay (SurfaceFlinger) intact instead of WebGL texSubImage2D readback.
    var isMobileDev = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent || '') || (navigator.maxTouchPoints > 1 && window.innerWidth <= 1024);
    if (isNativeHdrStream() || v.videoWidth >= 2400 || (isMobileDev && v.videoWidth >= 1280)) {
      fxCancelLoop();
      fxApplyFallbackCss();
      return;
    }

    if (!fxInitGl()) { fxApplyFallbackCss(); return; }

    var gl = fxState.gl, cv = fxState.canvas, loc = fxState.loc;
    if (fxState.sizeDirty || !fxState.cw || !fxState.ch) {
      fxSyncCanvasSize(v);
    }
    var cw = fxState.cw, ch = fxState.ch;

    try {
      gl.bindTexture(gl.TEXTURE_2D, fxState.tex);
      if (fxState.texW === v.videoWidth && fxState.texH === v.videoHeight) {
        gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, v);
      } else {
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, v);
        fxState.texW = v.videoWidth;
        fxState.texH = v.videoHeight;
        fxState.uniformKey = '';
      }
    } catch(err) {
      fxState.glFailed = true;
      fxApplyFallbackCss();
      return;
    }

    var uKey = fxState.profile + '|' + fxState.strength + '|' + (fxState.bright || 1) + '|' + aspKey + '|' + extraZoom + '|' + cw + 'x' + ch + '|' + v.videoWidth + 'x' + v.videoHeight;
    if (fxState.uniformKey !== uKey) {
      fxState.uniformKey = uKey;
      var va = v.videoWidth / v.videoHeight;
      var ca = cw / ch;
      var cfg = ASP_MODES[aspKey] || ASP_MODES.original;
      var z = Math.max(100, Math.min(165, extraZoom)) / 100;
      var sx = 1.0, sy = 1.0;
      if (cfg.fit === 'contain') {
        if (va > ca) sy = ca / va;
        else sx = va / ca;
      } else if (cfg.fit === 'cover') {
        if (va > ca) sx = va / ca;
        else sy = ca / va;
      }
      sx *= cfg.sx * z;
      sy *= cfg.sy * z;

      var prof = FX_PROFILES[fxState.profile] || FX_PROFILES.cine;
      var mult = Math.max(0.5, Math.min(1.5, (fxState.strength || 100) / 100));
      var gammaAdj = 1.0 + (prof.gamma - 1.0) * mult;

      gl.useProgram(fxState.prog);
      gl.uniform2f(loc.u_scale, sx, sy);
      gl.uniform2f(loc.u_texel, 1.0 / v.videoWidth, 1.0 / v.videoHeight);
      gl.uniform1f(loc.u_sharp, prof.sharp * mult);
      gl.uniform1f(loc.u_clarity, prof.clarity * mult);
      gl.uniform1f(loc.u_lineDark, prof.lineDark * mult);
      gl.uniform1f(loc.u_noiseGate, prof.noiseGate);
      gl.uniform1f(loc.u_contrast, prof.contrast * mult);
      gl.uniform1f(loc.u_vibrance, prof.vibrance * mult);
      gl.uniform1f(loc.u_shadowLift, prof.shadowLift * mult);
      gl.uniform1f(loc.u_gamma, gammaAdj);
      gl.uniform1f(loc.u_bright, fxState.bright || 1.0);
    }

    gl.clearColor(0.0, 0.0, 0.0, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

    if (cv.style.display !== 'block') {
      fxClearFallbackCss();
      cv.style.display = 'block';
    }
  }

  function fxCancelLoop() {
    fxState.running = false;
    if (fxState.rafId) { cancelAnimationFrame(fxState.rafId); fxState.rafId = 0; }
    var v = document.getElementById('kop-tv-video');
    if (fxState.rvfcId && v && v.cancelVideoFrameCallback) {
      try { v.cancelVideoFrameCallback(fxState.rvfcId); } catch(e){}
      fxState.rvfcId = 0;
    }
  }

  function fxScheduleNext() {
    if (!fxState.running || fxState.profile === 'off' || fxState.paused || fxState.comparing || fxState.glFailed) return;
    var v = document.getElementById('kop-tv-video');
    var m = document.getElementById('kop-tv-modal');
    if (!v || !m || m.style.display === 'none' || m.classList.contains('kop-pip-mode')) {
      fxState.running = false;
      return;
    }
    if (typeof v.requestVideoFrameCallback === 'function') {
      fxState.rvfcId = v.requestVideoFrameCallback(function(){
        fxState.rvfcId = 0;
        fxRenderOnce();
        fxScheduleNext();
      });
    } else {
      fxState.rafId = requestAnimationFrame(function(){
        fxState.rafId = 0;
        if (!v.paused) fxRenderOnce();
        fxScheduleNext();
      });
    }
  }

  function fxStartLoop() {
    if (fxState.profile === 'off' || fxState.paused || fxState.comparing) {
      fxCancelLoop();
      var cv = fxState.canvas || document.getElementById('kop-tv-gl');
      if (cv) cv.style.display = 'none';
      if (fxState.profile === 'off' || fxState.comparing) fxClearFallbackCss();
      return;
    }
    if (fxState.glFailed) {
      fxApplyFallbackCss();
      return;
    }
    fxRenderOnce();
    if (!fxState.running) {
      fxState.running = true;
      fxScheduleNext();
    }
  }

  function fxUpdateUi() {
    var prof = FX_PROFILES[fxState.profile] || FX_PROFILES.off;
    var btn = document.getElementById('kop-tv-sharp-btn');
    if (btn) {
      btn.textContent = prof.btn;
      btn.classList.toggle('is-fx-on', fxState.profile !== 'off');
    }
    document.querySelectorAll('.kop-fx-chip[data-fx]').forEach(function(ch){
      ch.classList.toggle('active', ch.getAttribute('data-fx') === fxState.profile);
    });
    var strRow = document.getElementById('kop-fx-str-row');
    var strInp = document.getElementById('kop-fx-strength');
    var strLbl = document.getElementById('kop-fx-str-val');
    if (strRow) strRow.style.display = fxState.profile === 'off' ? 'none' : 'flex';
    if (strInp && +strInp.value !== fxState.strength) strInp.value = fxState.strength;
    if (strLbl) strLbl.textContent = fxState.strength + '%';
  }

  window.kopSetImgProfile = function(key, silent) {
    if (!FX_PROFILES[key]) key = 'off';
    fxState.profile = key;
    fxState.paused = false;
    fxState.comparing = false;
    try { localStorage.setItem('kop_img_profile', key); } catch(e){}
    fxUpdateUi();
    fxStartLoop();
    if (!silent) fxShowHud(FX_PROFILES[key].hud);
  };

  window.kopSetImgStrength = function(val, silent) {
    var n = Math.max(50, Math.min(150, parseInt(val, 10) || 100));
    fxState.strength = n;
    try { localStorage.setItem('kop_img_strength', String(n)); } catch(e){}
    var strLbl = document.getElementById('kop-fx-str-val');
    if (strLbl) strLbl.textContent = n + '%';
    if (fxState.profile !== 'off') fxRenderOnce();
    if (!silent) fxShowHud('✨ Intensidad ' + n + '%');
  };

  window.kopFxCompare = function(showOriginal) {
    if (fxState.profile === 'off') return;
    fxState.comparing = !!showOriginal;
    if (fxState.comparing) {
      fxStartLoop();
      fxShowHud('👁️ Original (antes)');
    } else {
      fxStartLoop();
      fxShowHud((FX_PROFILES[fxState.profile] || FX_PROFILES.cine).hud);
    }
  };

  window.kopCycleImgProfile = function() {
    var idx = FX_ORDER.indexOf(fxState.profile);
    var next = FX_ORDER[(idx + 1) % FX_ORDER.length];
    window.kopSetImgProfile(next, false);
  };
  window.kopTvToggleSharp = window.kopCycleImgProfile;

  window.kopFxSyncBrightness = function(b) {
    var n = parseFloat(b);
    if (!isFinite(n)) n = 1.0;
    fxState.bright = Math.max(0.35, Math.min(1.65, n));
    if (fxState.profile !== 'off' && !fxState.glFailed) fxRenderOnce();
  };

  window.kopFxPause = function(flag) {
    fxState.paused = !!flag;
    if (fxState.paused) {
      fxCancelLoop();
      var cv = fxState.canvas || document.getElementById('kop-tv-gl');
      if (cv) cv.style.display = 'none';
    } else {
      fxStartLoop();
    }
  };

  window.kopFxStop = function() {
    fxCancelLoop();
    fxState.comparing = false;
    var cv = fxState.canvas || document.getElementById('kop-tv-gl');
    if (cv) cv.style.display = 'none';
    fxClearFallbackCss();
  };

  window.kopFxRefresh = function(resetGl) {
    fxState.paused = false;
    fxState.comparing = false;
    fxState.sizeDirty = true;
    fxState.uniformKey = '';
    if (resetGl) { fxState.glFailed = false; fxState.texW = 0; fxState.texH = 0; }
    fxUpdateUi();
    if (fxState.profile !== 'off') {
      fxStartLoop();
      fxRenderOnce();
    }
  };

  window.addEventListener('resize', function(){ fxState.sizeDirty = true; if (fxState.profile !== 'off') fxRenderOnce(); });
  window.addEventListener('orientationchange', function(){ fxState.sizeDirty = true; if (fxState.profile !== 'off') setTimeout(fxRenderOnce, 120); });
  /* === END KOP WEBGL2 CAS ENGINE === */

  lockLocalOnly();
  applyAspectToVideo();
  fxUpdateUi();
  var sb = document.getElementById('kop-tv-sub-btn');
  if(sb){ sb.removeAttribute('onclick'); sb.onclick = function(e){ e.preventDefault(); e.stopPropagation(); window.kopTvCycleSub(e); }; }
  var vid = document.getElementById('kop-tv-video');
  if(vid){
    vid.addEventListener('loadeddata', function(){
      fxState.glFailed = false;
      fxState.texW = 0; fxState.texH = 0; fxState.sizeDirty = true; fxState.uniformKey = '';
      applyAspectToVideo();
      var m = document.getElementById('kop-tv-modal');
      var isMiniOrPip = (document.pictureInPictureElement === vid) || (m && (m.classList.contains('kop-mini-mode') || m.classList.contains('kop-pip-mode')));
      if(!isMiniOrPip) fxStartLoop();
    });
    vid.addEventListener('seeked', function(){
      if (fxState.profile !== 'off' && !fxState.paused) setTimeout(fxRenderOnce, 30);
      if (document.pictureInPictureElement === vid) syncPipNativeTrack();
    });
    vid.addEventListener('play', function(){
      usrPaused = false;
      var m = document.getElementById('kop-tv-modal');
      var isMiniOrPip = (document.pictureInPictureElement === vid) || (m && (m.classList.contains('kop-mini-mode') || m.classList.contains('kop-pip-mode')));
      if(!isMiniOrPip) fxStartLoop();
    });
    vid.addEventListener('enterpictureinpicture', function(){
      var m = document.getElementById('kop-tv-modal');
      if(m){ m.classList.remove('kop-mini-mode'); m.classList.add('kop-pip-mode'); }
      if(typeof window.kopFxPause === 'function') window.kopFxPause(true);
      syncPipNativeTrack();
    });
    vid.addEventListener('leavepictureinpicture', function(){
      clearPipNativeTrack();
      var m = document.getElementById('kop-tv-modal');
      if(m){
        m.classList.remove('kop-pip-mode');
        m.classList.remove('kop-mini-mode');
        m.style.transform = '';
      }
      if(m && m.style.display !== 'none'){
        if(typeof window.kopFxPause === 'function') window.kopFxPause(false);
        if(typeof window.kopFxRefresh === 'function') setTimeout(window.kopFxRefresh, 60);
      }
      lastSubHtml = '';
      renderSub();
    });
  }
  setInterval(renderSub, 140);
  setInterval(function(){
    var m = document.getElementById('kop-tv-modal'); if(!m || m.style.display==='none') return;
    var needMkvSub = (window.kopActiveSubMode === 'mkv' && window.kopActiveMkvIdx >= 0);
    var needProbe = (typeof kopTvProbeDone !== 'undefined' && !kopTvProbeDone) || (typeof kopTvTotalDur !== 'undefined' && kopTvTotalDur <= 0);
    if(!needMkvSub && !needProbe) return;
    var off = getAnchorSs();
    if(needMkvSub && !window._kopRemuxHasSub){
      var nowTs = Date.now();
      var vEl = document.getElementById('kop-tv-video');
      var rate = (vEl && vEl.playbackRate && isFinite(vEl.playbackRate)) ? vEl.playbackRate : 1.0;
      var elapsedSec = lastPollTs ? ((nowTs - lastPollTs) / 1000) * rate : 0;
      var jumped = (off < lastSeek - 2) || (lastPollTs > 0 && Math.abs((off - lastPollPos) - elapsedSec) > 12);
      lastPollPos = off;
      lastPollTs = nowTs;
      if(jumped){
        window.kopActivateMkvSub(window.kopActiveMkvIdx, off);
        return;
      }
    }
    fetch('/tv_live_state?' + getSidParam()).then(function(r){return r.json();}).then(function(d){
      if(!d) return;
      if(typeof window.kopApplyProbeData === 'function'){
        window.kopApplyProbeData(d, false);
      } else if(d.mkv_subs && d.mkv_subs.length){
        var empty = !window.kopMkvSubs.length;
        window.kopMkvSubs = d.mkv_subs;
        if(empty) window.kopAutoStartSub();
      }
      if(needMkvSub && d.vtt && d.vtt.length !== lastVttLen){
        lastVttLen = d.vtt.length;
        window.kopLiveSubSs = +d.sub_ss || 0;
        window.kopSubAbs = (typeof d.sub_abs === 'boolean') ? d.sub_abs : true;
        window.kopSubCues = window.kopParseSubContent(d.vtt);
        syncPipNativeTrack();
      }
    }).catch(function(){});
  }, 2500);
})();
