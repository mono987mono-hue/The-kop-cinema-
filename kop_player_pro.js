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
  var lastVttLen = 0, lastUrl = '', lastSeek = 0, aspIdx = 0, stIdx = 0;
  var pipCv = null, pipCtx = null, pipVd = null, pipStm = null, vKeep = null, pipTmr = null, usrPaused = false;
  var aspModes = ['contain','cover','fill'], aspLbls = ['📐 Original','📐 Llenar','📐 Estirar'];
  var stList = [{l:'🎨 Amarillo M',c:'#fde047',s:'1.15rem'},{l:'🎨 Amarillo G',c:'#fde047',s:'1.42rem'},{l:'🎨 Blanco M',c:'#fff',s:'1.15rem'},{l:'🎨 Cian M',c:'#38bdf8',s:'1.18rem'}];

  function escHtml(s){
    return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  }

  function lockLocalOnly(){
    if(!document.getElementById('kop-no-chrome-css')){
      var s = document.createElement('style'); s.id = 'kop-no-chrome-css';
      s.textContent = '#kop-tv-video::-webkit-media-controls,#kop-tv-video::-webkit-media-controls-enclosure,#kop-tv-video::-webkit-media-controls-panel,#kop-tv-video::-webkit-media-controls-overlay-play-button{display:none!important;opacity:0!important;pointer-events:none!important;}#kop-sub-picker{position:fixed!important;bottom:calc(146px + env(safe-area-inset-bottom, 0px))!important;left:50%!important;transform:translateX(-50%)!important;width:min(92vw,370px)!important;max-height:55dvh!important;overflow-y:auto!important;background:rgba(20,18,16,0.96)!important;backdrop-filter:blur(18px)!important;-webkit-backdrop-filter:blur(18px)!important;border:1px solid rgba(255,255,255,0.13)!important;border-radius:18px!important;padding:12px!important;z-index:99999!important;box-shadow:0 20px 50px rgba(0,0,0,0.85)!important;}#kop-sub-picker.open{display:block!important;}#kop-tv-modal.kop-pip-mode{opacity:0.001!important;pointer-events:none!important;z-index:-1!important;}#kop-tv-modal.kop-mini-mode{position:fixed!important;z-index:99990!important;aspect-ratio:16/9!important;touch-action:none!important;transition:width .18s,height .18s!important;}#kop-tv-modal.kop-mini-mode .wp-video-wrap,#kop-tv-modal.kop-mini-mode .wp-video{width:100%!important;height:100%!important;max-height:100%!important;object-fit:contain!important;}';
      document.head.appendChild(s);
    }
    var v = document.getElementById('kop-tv-video');
    if(v){
      v.controls = false; v.removeAttribute('controls');
      if(v.textTracks){ for(var i=0;i<v.textTracks.length;i++) v.textTracks[i].mode='disabled'; }
    }
    var m = document.getElementById('kop-tv-modal'), pk = document.getElementById('kop-sub-picker'), apk = document.getElementById('kop-aud-picker');
    if(m && pk && pk.parentElement !== m) m.appendChild(pk);
    if(m && apk && apk.parentElement !== m) m.appendChild(apk);
    ensurePipEngine();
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

  function getActiveLines(){
    if(window.kopActiveSubMode === 'none' || !window.kopSubCues.length) return [];
    var base = (window.kopActiveSubMode === 'mkv' && !window.kopSubAbs) ? (Number(window.kopLiveSubSs)||0) : 0;
    var t = (getVTime() - base) + window.KOP_BASE_SUB_SYNC + window.kopSubDelay, out = [];
    for(var i=0; i<window.kopSubCues.length; i++){
      var c = window.kopSubCues[i];
      if(t >= c.start && t <= c.end && out.indexOf(c.text) < 0) out.push(c.text);
    }
    return out.slice(0,2);
  }

  function ensurePipEngine(){
    if(!pipCv){
      pipCv = document.createElement('canvas'); pipCv.width = 854; pipCv.height = 480;
      pipCv.style.cssText = 'position:fixed;right:0;bottom:0;width:320px;height:180px;aspect-ratio:16/9;opacity:0.001;pointer-events:none;z-index:-1;';
      document.body.appendChild(pipCv); pipCtx = pipCv.getContext('2d', {alpha:false});
      if(pipCtx){ pipCtx.fillStyle='#000'; pipCtx.fillRect(0,0,854,480); }
    }
    if(!pipVd){
      pipVd = document.createElement('video'); pipVd.width = 854; pipVd.height = 480; pipVd.muted = true; pipVd.playsInline = true;
      pipVd.setAttribute('playsinline',''); pipVd.style.cssText = 'position:fixed;right:0;bottom:0;width:320px;height:180px;aspect-ratio:16/9;opacity:0.001;pointer-events:none;z-index:-1;';
      document.body.appendChild(pipVd);
      pipVd.addEventListener('enterpictureinpicture', function(){
        try{ if(pipVd.buffered && pipVd.buffered.length) pipVd.currentTime = pipVd.buffered.end(pipVd.buffered.length-1); }catch(e){}
      });
      pipVd.addEventListener('play', function(){ if(document.pictureInPictureElement===pipVd){ usrPaused=false; var v=document.getElementById('kop-tv-video'); if(v&&v.paused) v.play().catch(function(){}); } });
      pipVd.addEventListener('pause', function(){ setTimeout(function(){ if(document.pictureInPictureElement===pipVd){ usrPaused=true; var v=document.getElementById('kop-tv-video'); if(v&&!v.paused) v.pause(); } }, 80); });
      pipVd.addEventListener('leavepictureinpicture', function(){
        if(pipTmr){ clearInterval(pipTmr); pipTmr=null; }
        var m = document.getElementById('kop-tv-modal'), v = document.getElementById('kop-tv-video');
        if(m){ m.classList.remove('kop-pip-mode'); m.classList.remove('kop-mini-mode'); }
        if(v && !usrPaused && v.paused) v.play().catch(function(){});
      });
    }
  }

  function drawPip(){
    ensurePipEngine();
    var v = document.getElementById('kop-tv-video'), cw = 854, ch = 480;
    if(!pipCtx) return;
    if(v && v.readyState >= 2 && v.videoWidth > 0){
      try{ pipCtx.drawImage(v, 0, 0, cw, ch); }catch(e){}
    }
    var act = getActiveLines();
    if(act.length){
      pipCtx.font = '800 34px sans-serif'; pipCtx.textAlign = 'center'; pipCtx.textBaseline = 'bottom';
      var raw = act.join('\n').split('\n'), lns = [];
      raw.forEach(function(r){
        var wds = r.trim().split(/\s+/), cur = '';
        wds.forEach(function(w){ var tst = cur ? cur+' '+w : w; if(pipCtx.measureText(tst).width > cw*0.88 && cur){ lns.push(cur); cur = w; } else cur = tst; });
        if(cur) lns.push(cur);
      });
      var by = ch - 20, lh = 40, col = (stList[stIdx]&&stList[stIdx].c)||'#fde047';
      for(var i=Math.min(lns.length,3)-1; i>=0; i--){
        var s = lns[i], tw = pipCtx.measureText(s).width;
        pipCtx.fillStyle = 'rgba(8,7,5,0.78)'; pipCtx.fillRect((cw-tw)/2-12, by-lh+5, tw+24, lh-2);
        pipCtx.lineWidth = 5; pipCtx.lineJoin = 'round'; pipCtx.strokeStyle = '#000'; pipCtx.strokeText(s, cw/2, by);
        pipCtx.fillStyle = col; pipCtx.fillText(s, cw/2, by); by -= lh;
      }
    }
  }

  function primePip(){
    ensurePipEngine(); drawPip();
    if(!pipStm && pipCv.captureStream){ try{ pipStm = pipCv.captureStream(30); pipVd.srcObject = pipStm; }catch(e){} }
    if(pipVd && pipVd.paused) pipVd.play().catch(function(){});
    var v = document.getElementById('kop-tv-video');
    if(v && !vKeep){ try{ vKeep = v.captureStream ? v.captureStream() : (v.mozCaptureStream ? v.mozCaptureStream() : null); }catch(e){} }
  }

  function renderSub(){
    var ov = document.getElementById('kop-sub-overlay'), v = document.getElementById('kop-tv-video');
    if(!ov || !v) return;
    if(v.controls){ v.controls = false; v.removeAttribute('controls'); }
    var out = getActiveLines();
    ov.innerHTML = out.length ? '<span>' + out.join('<br>').replace(/\n/g,'<br>') + '</span>' : '';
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
    fetch(u.replace('/sub_dl?','/sub_vtt?')).then(function(r){return r.text();}).then(function(t){ window.kopSubCues = window.kopParseSubContent(t); renderSub(); }).catch(function(){});
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  };

  window.kopDisableSubs = function(){
    window.kopActiveSubMode = 'none'; window.kopActiveMkvIdx = -1; window.kopActiveExtUrl = ''; window.kopSubCues = []; window._kopRemuxHasSub = false;
    window._kopSuppressAutoSub = true;
    var ov = document.getElementById('kop-sub-overlay'); if(ov) ov.innerHTML = ''; updBtn('💬 Sub: OFF');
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
      if(!window._kopRestoreSubActive && !window._kopSuppressAutoSub){
        window.kopActiveSubMode = 'none'; window.kopActiveMkvIdx = -1;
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
    if(window._kopSuppressAutoSub || window.kopActiveSubMode !== 'none') return;
    if(window.kopSelectedSubUrl){ window.kopActivateExtSub(window.kopSelectedSubUrl); return; }
    var textSub = (window.kopMkvSubs || []).find(function(s){ return !s.is_image; });
    if(textSub){
      // If remux hasn't started yet (during initial 1.2s probe race), just select it so kopTvReloadVideo muxes it in 1 single connection!
      var v = document.getElementById('kop-tv-video');
      var hasSrc = !!(v && v.getAttribute('src'));
      window.kopActivateMkvSub(textSub.idx, getAnchorSs(), !hasSrc && (typeof kopTvRemux !== 'undefined' && kopTvRemux));
    }
  };

  window.kopSetSubDelay = function(val){
    window.kopSubDelay = Math.round((+val || 0) * 10) / 10;
    var l = document.getElementById('kop-sub-delay-lbl');
    if(l) l.textContent = (window.kopSubDelay > 0 ? '+' : '') + window.kopSubDelay.toFixed(1) + 's';
    renderSub(); if(document.pictureInPictureElement) drawPip();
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
    if(document.pictureInPictureElement) drawPip();
  };

  window.kopCycleSubStyle = function(){
    window.kopSetSubStyle(stIdx + 1);
    if(typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  };

  window.kopHandleLocalSrt = function(inp){
    if(!inp||!inp.files||!inp.files[0]) return;
    var r = new FileReader();
    r.onload = function(e){ window.kopSubCues = window.kopParseSubContent(e.target.result); window.kopActiveSubMode = 'local'; window.kopLiveSubSs = 0; window.kopSubAbs = true; updBtn('💬 Sub Local'); renderSub(); };
    r.readAsText(inp.files[0], 'UTF-8');
  };

  window.kopExpandFromMini = function(ev){
    if(ev && ev.stopPropagation) ev.stopPropagation();
    if(pipTmr){ clearInterval(pipTmr); pipTmr=null; }
    if(document.pictureInPictureElement && document.exitPictureInPicture) document.exitPictureInPicture().catch(function(){});
    var m = document.getElementById('kop-tv-modal');
    if(m){ m.classList.remove('kop-pip-mode'); m.classList.remove('kop-mini-mode'); m.classList.remove('kop-fs-idle'); }
    if(typeof window.kopFxRefresh === 'function') setTimeout(window.kopFxRefresh, 60);
  };

  window.kopTvPiP = function(){ window.kopTvToggleMini(); };

  window.kopTvToggleMini = function(ev){
    if(ev && ev.stopPropagation) ev.stopPropagation();
    var m = document.getElementById('kop-tv-modal'), v = document.getElementById('kop-tv-video'); if(!m||!v) return;
    if(document.pictureInPictureElement || m.classList.contains('kop-pip-mode') || m.classList.contains('kop-mini-mode')){ window.kopExpandFromMini(); return; }
    if(document.fullscreenElement || document.webkitFullscreenElement){ if(document.exitFullscreen) document.exitFullscreen().catch(function(){}); else if(document.webkitExitFullscreen) document.webkitExitFullscreen(); }
    primePip();
    if(pipTmr) clearInterval(pipTmr);
    pipTmr = setInterval(drawPip, 33);
    var goPip = function(){
      if(!pipVd || !pipVd.requestPictureInPicture) return Promise.reject();
      return pipVd.requestPictureInPicture().then(function(){
        m.classList.remove('kop-mini-mode'); m.classList.add('kop-pip-mode');
        if(typeof window.kopFxPause === 'function') window.kopFxPause(true);
        try{ if(pipVd.buffered && pipVd.buffered.length) pipVd.currentTime = pipVd.buffered.end(pipVd.buffered.length-1); }catch(e){}
      });
    };
    var fbMini = function(){
      if(pipTmr){ clearInterval(pipTmr); pipTmr=null; }
      m.classList.remove('kop-pip-mode'); m.classList.add('kop-mini-mode');
      if(typeof window.kopFxRefresh === 'function') setTimeout(window.kopFxRefresh, 80);
    };
    if(pipVd && pipVd.readyState >= 1) goPip().catch(fbMini);
    else if(pipVd){
      var onM = function(){ pipVd.removeEventListener('loadedmetadata',onM); goPip().catch(fbMini); };
      pipVd.addEventListener('loadedmetadata', onM);
    } else fbMini();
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
        if(pipVd) pipVd.play().catch(function(){});
        if(typeof kopDirectAuxAudio !== 'undefined' && kopDirectAuxAudio && kopDirectAuxAudio.getAttribute && kopDirectAuxAudio.getAttribute('src') && !kopTvRemux){
          kopDirectAuxAudio.play().catch(function(){});
        }
        if(b) b.textContent='⏸️ Pausa';
      } else {
        usrPaused=true;
        v.pause();
        if(pipVd) pipVd.pause();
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
    if(m) m.classList.toggle('kop-fs-idle');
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
      fxApplyFallbackCss();
    });
    return true;
  }

  function fxApplyFallbackCss() {
    var v = document.getElementById('kop-tv-video');
    var cv = fxState.canvas || document.getElementById('kop-tv-gl');
    if (cv) cv.style.display = 'none';
    if (!v) return;
    v.classList.remove('kop-sharp-on', 'kop-fx-ultra', 'kop-fx-hdr', 'kop-fx-anime');
    if (fxState.profile === 'off' || fxState.comparing) return;
    if (fxState.profile === 'hdr') v.classList.add('kop-fx-hdr');
    else if (fxState.profile === 'anime') v.classList.add('kop-fx-anime');
    else if (fxState.profile === 'ultra') v.classList.add('kop-fx-ultra');
    else v.classList.add('kop-sharp-on');
  }

  function fxClearFallbackCss() {
    var v = document.getElementById('kop-tv-video');
    if (v) v.classList.remove('kop-sharp-on', 'kop-fx-ultra', 'kop-fx-hdr', 'kop-fx-anime');
  }

  function fxRenderOnce() {
    if (fxState.profile === 'off' || fxState.paused || fxState.comparing) return;
    var m = document.getElementById('kop-tv-modal');
    var v = document.getElementById('kop-tv-video');
    if (!m || m.style.display === 'none' || m.classList.contains('kop-pip-mode') || !v) return;
    if (v.readyState < 2 || !v.videoWidth || !v.videoHeight) return;

    if (!fxInitGl()) { fxApplyFallbackCss(); return; }

    var gl = fxState.gl, cv = fxState.canvas, loc = fxState.loc;
    var wrap = document.getElementById('kop-video-wrap') || v.parentElement;
    var rect = wrap ? wrap.getBoundingClientRect() : v.getBoundingClientRect();
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var cw = Math.max(2, Math.round(rect.width * dpr));
    var ch = Math.max(2, Math.round(rect.height * dpr));
    var maxSide = 2160;
    if (cw > maxSide || ch > maxSide) {
      var sc = maxSide / Math.max(cw, ch);
      cw = Math.max(2, Math.round(cw * sc));
      ch = Math.max(2, Math.round(ch * sc));
    }
    if (cv.width !== cw || cv.height !== ch) {
      cv.width = cw;
      cv.height = ch;
    }

    try {
      gl.viewport(0, 0, cw, ch);
      gl.bindTexture(gl.TEXTURE_2D, fxState.tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, v);
    } catch(err) {
      fxState.glFailed = true;
      fxApplyFallbackCss();
      return;
    }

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

    gl.clearColor(0.0, 0.0, 0.0, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

    fxClearFallbackCss();
    if (cv.style.display !== 'block') cv.style.display = 'block';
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
    if (resetGl) fxState.glFailed = false;
    fxUpdateUi();
    if (fxState.profile !== 'off') {
      fxStartLoop();
      fxRenderOnce();
    }
  };

  window.addEventListener('resize', function(){ if (fxState.profile !== 'off') fxRenderOnce(); });
  window.addEventListener('orientationchange', function(){ if (fxState.profile !== 'off') setTimeout(fxRenderOnce, 120); });
  /* === END KOP WEBGL2 CAS ENGINE === */

  lockLocalOnly();
  applyAspectToVideo();
  fxUpdateUi();
  var sb = document.getElementById('kop-tv-sub-btn');
  if(sb){ sb.removeAttribute('onclick'); sb.onclick = function(e){ e.preventDefault(); e.stopPropagation(); window.kopTvCycleSub(e); }; }
  var vid = document.getElementById('kop-tv-video');
  if(vid){
    vid.addEventListener('loadeddata', function(){ primePip(); fxState.glFailed = false; applyAspectToVideo(); fxStartLoop(); });
    vid.addEventListener('seeked', function(){ if (fxState.profile !== 'off') setTimeout(fxRenderOnce, 30); });
    vid.addEventListener('play', function(){ usrPaused=false; primePip(); fxStartLoop(); });
    vid.addEventListener('pause', function(){ if(document.pictureInPictureElement===pipVd && !usrPaused){ setTimeout(function(){ if(document.pictureInPictureElement===pipVd && !usrPaused && vid.paused) vid.play().catch(function(){}); }, 60); } });
  }
  setInterval(renderSub, 80);
  setInterval(function(){
    var m = document.getElementById('kop-tv-modal'); if(!m || m.style.display==='none') return;
    lockLocalOnly();
    var off = getAnchorSs();
    if(window.kopActiveSubMode==='mkv' && window.kopActiveMkvIdx>=0 && !window._kopRemuxHasSub && Math.abs(off - lastSeek) > 8){
      window.kopActivateMkvSub(window.kopActiveMkvIdx, off);
      return;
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
      if(window.kopActiveSubMode==='mkv' && d.vtt && d.vtt.length !== lastVttLen){
        lastVttLen = d.vtt.length;
        window.kopLiveSubSs = +d.sub_ss || 0;
        window.kopSubAbs = (typeof d.sub_abs === 'boolean') ? d.sub_abs : true;
        window.kopSubCues = window.kopParseSubContent(d.vtt);
      }
    }).catch(function(){});
  }, 1200);
})();
