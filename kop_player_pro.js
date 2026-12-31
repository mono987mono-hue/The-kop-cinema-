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
      s.textContent = '#kop-tv-video::-webkit-media-controls,#kop-tv-video::-webkit-media-controls-enclosure,#kop-tv-video::-webkit-media-controls-panel,#kop-tv-video::-webkit-media-controls-overlay-play-button{display:none!important;opacity:0!important;pointer-events:none!important;}#kop-sub-picker{position:fixed!important;bottom:calc(146px + env(safe-area-inset-bottom, 0px))!important;left:50%!important;transform:translateX(-50%)!important;width:min(92vw,370px)!important;max-height:55dvh!important;overflow-y:auto!important;background:rgba(15,13,10,0.94)!important;backdrop-filter:blur(18px)!important;-webkit-backdrop-filter:blur(18px)!important;border:1px solid rgba(52,211,153,0.35)!important;border-radius:18px!important;padding:12px!important;z-index:99999!important;box-shadow:0 20px 50px rgba(0,0,0,0.85)!important;}#kop-sub-picker.open{display:block!important;}#kop-tv-modal.kop-pip-mode{opacity:0.001!important;pointer-events:none!important;z-index:-1!important;}#kop-tv-modal.kop-mini-mode{position:fixed!important;z-index:99990!important;aspect-ratio:16/9!important;touch-action:none!important;transition:width .18s,height .18s!important;}#kop-tv-modal.kop-mini-mode .wp-video-wrap,#kop-tv-modal.kop-mini-mode .wp-video{width:100%!important;height:100%!important;max-height:100%!important;object-fit:contain!important;}';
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
    var shortLbl = subObj ? String(subObj.label || ('Pista #' + (+idx+1))).replace(/\s*\[[^\]]*\]\s*$/, '').slice(0, 16) : ('Pista #' + (+idx+1));
    updBtn('💬 ' + shortLbl);
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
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
    updBtn('💬 Sub .SRT');
    fetch(u.replace('/sub_dl?','/sub_vtt?')).then(function(r){return r.text();}).then(function(t){ window.kopSubCues = window.kopParseSubContent(t); renderSub(); });
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
  };

  window.kopDisableSubs = function(){
    window.kopActiveSubMode = 'none'; window.kopActiveMkvIdx = -1; window.kopSubCues = []; window._kopRemuxHasSub = false;
    var ov = document.getElementById('kop-sub-overlay'); if(ov) ov.innerHTML = ''; updBtn('💬 Sub: OFF');
    var pk = document.getElementById('kop-sub-picker'); if(pk) pk.classList.remove('open');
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
    if(typeof kopTvRawUrl !== 'undefined' && kopTvRawUrl !== lastUrl){ lastUrl = kopTvRawUrl; window.kopActiveSubMode = 'none'; window.kopActiveMkvIdx = -1; }
    if(window.kopActiveSubMode !== 'none') return;
    if(window.kopSelectedSubUrl){ window.kopActivateExtSub(window.kopSelectedSubUrl); return; }
    var textSub = (window.kopMkvSubs || []).find(function(s){ return !s.is_image; });
    if(textSub){
      // If remux hasn't started yet (during initial 1.2s probe race), just select it so kopTvReloadVideo muxes it in 1 single connection!
      var v = document.getElementById('kop-tv-video');
      var hasSrc = !!(v && v.getAttribute('src'));
      window.kopActivateMkvSub(textSub.idx, getAnchorSs(), !hasSrc && (typeof kopTvRemux !== 'undefined' && kopTvRemux));
    }
  };

  window.kopAdjustSubDelay = function(d, rst){
    window.kopSubDelay = rst ? 0.0 : Math.round((window.kopSubDelay + (+d||0))*10)/10;
    var l = document.getElementById('kop-sub-delay-lbl');
    if(l) l.textContent = (window.kopSubDelay > 0 ? '+' : '') + window.kopSubDelay.toFixed(1) + 's';
    renderSub(); if(document.pictureInPictureElement) drawPip();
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

  window.kopCycleSubStyle = function(){
    stIdx = (stIdx+1)%stList.length; var s = stList[stIdx], ov = document.getElementById('kop-sub-overlay'), b = document.getElementById('kop-sub-style-btn');
    if(ov){ ov.style.color = s.c; ov.style.fontSize = s.s; } if(b) b.textContent = s.l;
    if(document.pictureInPictureElement) drawPip();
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
        try{ if(pipVd.buffered && pipVd.buffered.length) pipVd.currentTime = pipVd.buffered.end(pipVd.buffered.length-1); }catch(e){}
      });
    };
    var fbMini = function(){
      if(pipTmr){ clearInterval(pipTmr); pipTmr=null; }
      m.classList.remove('kop-pip-mode'); m.classList.add('kop-mini-mode');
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

  window.kopTvCycleAspect = function(){ var v=document.getElementById('kop-tv-video'), b=document.getElementById('kop-tv-aspect-btn'); if(v){ aspIdx=(aspIdx+1)%3; v.style.setProperty('object-fit',aspModes[aspIdx],'important'); if(b)b.textContent=aspLbls[aspIdx]; } };

  lockLocalOnly();
  var sb = document.getElementById('kop-tv-sub-btn');
  if(sb){ sb.removeAttribute('onclick'); sb.onclick = function(e){ e.preventDefault(); e.stopPropagation(); window.kopTvCycleSub(e); }; }
  var vid = document.getElementById('kop-tv-video');
  if(vid){
    vid.addEventListener('loadeddata', primePip);
    vid.addEventListener('play', function(){ usrPaused=false; primePip(); });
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
