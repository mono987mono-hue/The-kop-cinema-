
/* === KOP JS BLOCK 1 === */
function switchSectionTab(tab) {
  const tabs = ['dmm', 'direct', 'nyaa'];
  tabs.forEach(t => {
    const sec = document.getElementById('section-' + t);
    const btn = document.getElementById('tab-btn-' + t);
    if (sec) sec.style.display = (tab === t) ? 'block' : 'none';
    if (btn) {
      if (tab === t) btn.classList.add('active-' + t);
      else btn.classList.remove('active-' + t);
    }
  });
  try { localStorage.setItem('kop_saved_tab', tab); } catch(e) {}
}


function toggleSubs(cardId) {
  const el = document.getElementById('subs-' + cardId);
  if (el) {
    el.style.display = (el.style.display === 'block') ? 'none' : 'block';
  }
}

function toggleSubsDirect(cardId) {
  const el = document.getElementById('subs-direct-' + cardId);
  if (el) {
    el.style.display = (el.style.display === 'block') ? 'none' : 'block';
  }
}

function openSubdivxWithCopy(textToCopy) {
  let finalCopy = (textToCopy || '').trim();
  const urlQ = new URLSearchParams(window.location.search).get('q') || '';
  const epMatch = urlQ.match(/\bS\d{1,2}E\d{1,2}\b/i);
  if (epMatch && !/S\d{1,2}E\d{1,2}/i.test(finalCopy)) {
    finalCopy = finalCopy.replace(/\b(19|20)\d{2}\b/, '').trim() + ' ' + epMatch[0].toUpperCase();
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(finalCopy).catch(()=>{});
  } else {
    const ta = document.createElement('textarea');
    ta.value = finalCopy; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch(e){}
    document.body.removeChild(ta);
  }
  const t = document.getElementById('toast');
  if (t) {
    t.innerText = '📋 Copiado "' + finalCopy + '". ¡Pégalo en SubDivX!';
    t.style.display = 'block';
    setTimeout(() => { t.style.display = 'none'; }, 3500);
  }
  window.open('https://subdivx.com/', '_blank');
}
let debounceTimer = null;
let currentSuggestions = [];
let selectedSuggestIndex = -1;

function kopEscapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function kopGetRecentSearches() {
  try {
    const arr = JSON.parse(localStorage.getItem('kop_recent_searches') || '[]');
    return Array.isArray(arr) ? arr.filter(x => typeof x === 'string' && x.trim()).slice(0, 6) : [];
  } catch (e) { return []; }
}
function kopSaveRecentSearch(q) {
  const clean = String(q || '').trim();
  if (!clean || clean.length < 2 || /^magnet:[?]/i.test(clean)) return;
  try {
    let arr = kopGetRecentSearches().filter(x => x.toLowerCase() !== clean.toLowerCase());
    arr.unshift(clean);
    localStorage.setItem('kop_recent_searches', JSON.stringify(arr.slice(0, 6)));
  } catch (e) {}
}
window.kopPickRecentSearch = function(q) {
  const inp = document.getElementById('search-inp');
  const sBox = document.getElementById('suggest-box');
  if (inp) inp.value = q;
  if (sBox) sBox.style.display = 'none';
  kopSaveRecentSearch(q);
  if (typeof triggerSearchLoading === 'function') { try { triggerSearchLoading(q); } catch(e){} }
  window.location.href = '/?q=' + encodeURIComponent(q);
};
window.kopClearRecentSearches = function(ev) {
  if (ev) ev.stopPropagation();
  try { localStorage.removeItem('kop_recent_searches'); } catch (e) {}
  const sBox = document.getElementById('suggest-box');
  if (sBox) sBox.style.display = 'none';
};

function setupSuggest() {
  const inp = document.getElementById('search-inp');
  const clearBtn = document.getElementById('clear-btn');
  const sBox = document.getElementById('suggest-box');
  if (!inp || !sBox) return;

  function updateClearBtn() {
    if (clearBtn) clearBtn.style.display = inp.value ? 'block' : 'none';
  }
  updateClearBtn();

  function showRecentIfEmpty() {
    if (inp.value.trim().length > 0) return;
    const rec = kopGetRecentSearches();
    if (!rec.length) { sBox.style.display = 'none'; return; }
    currentSuggestions = [];
    selectedSuggestIndex = -1;
    sBox.innerHTML = `<div class="kop-recent-box">
      <div class="kop-recent-hdr">
        <span>🕒 Búsquedas recientes</span>
        <button type="button" class="kop-recent-clr" onclick="kopClearRecentSearches(event)">Borrar</button>
      </div>
      <div class="kop-recent-chips">${rec.map(r => {
        const esc = kopEscapeHtml(r);
        const jsEsc = r.replace(/\\/g, '\\\\').replace(/'/g, "\\'");
        return `<button type="button" class="kop-recent-chip" onclick="kopPickRecentSearch('${jsEsc}')">${esc}</button>`;
      }).join('')}</div>
    </div>`;
    sBox.style.display = 'block';
  }

  inp.addEventListener('focus', showRecentIfEmpty);

  inp.addEventListener('input', function() {
    updateClearBtn();
    const val = inp.value.trim();
    if (val.length === 0) {
      showRecentIfEmpty();
      return;
    }
    if (val.length < 2 || /^magnet:[?]/i.test(val)) {
      sBox.style.display = 'none';
      currentSuggestions = [];
      selectedSuggestIndex = -1;
      return;
    }
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      fetch('/api/suggest?q=' + encodeURIComponent(val))
        .then(r => r.json())
        .then(d => {
          currentSuggestions = d.suggestions || [];
          renderSuggestions(currentSuggestions);
        })
        .catch(() => {});
    }, 220);
  });

  inp.addEventListener('keydown', function(e) {
    if (sBox.style.display === 'none' || currentSuggestions.length === 0) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      selectedSuggestIndex = (selectedSuggestIndex + 1) % currentSuggestions.length;
      highlightSuggestion();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      selectedSuggestIndex = (selectedSuggestIndex - 1 + currentSuggestions.length) % currentSuggestions.length;
      highlightSuggestion();
    } else if (e.key === 'Escape') {
      sBox.style.display = 'none';
      selectedSuggestIndex = -1;
    } else if (e.key === 'Tab') {
      if (currentSuggestions.length > 0) {
        e.preventDefault();
        const chosen = selectedSuggestIndex >= 0 ? currentSuggestions[selectedSuggestIndex] : currentSuggestions[0];
        inp.value = chosen.title_orig || chosen.title_es;
        sBox.style.display = 'none';
      }
    }
  });

  document.addEventListener('click', function(e) {
    if (!inp.contains(e.target) && !sBox.contains(e.target)) {
      sBox.style.display = 'none';
    }
  });

  const sForm = document.getElementById('search-form');
  if (sForm) {
    sForm.addEventListener('submit', function(e) {
      kopSaveRecentSearch(inp.value);
      return handleKopMagnetOrSearch(e);
    });
  }
}

function renderSuggestions(list) {
  const sBox = document.getElementById('suggest-box');
  if (!sBox) return;
  if (!list || list.length === 0) {
    sBox.style.display = 'none';
    return;
  }
  selectedSuggestIndex = -1;
  let html = '';
  let hasShownActorDivider = false;
  list.forEach((item, idx) => {
    const isActor = item.media_type === 'Actor';
    if (isActor && !hasShownActorDivider && idx > 0) {
      hasShownActorDivider = true;
      html += `<div style="font-size:0.68rem;font-weight:700;color:#c084fc;padding:5px 12px;background:#0d1424;border-top:1px solid rgba(255,255,255,0.07);border-bottom:1px solid rgba(255,255,255,0.05);display:flex;align-items:center;gap:6px;letter-spacing:0.04em;text-transform:uppercase;"><span>🎭 Actores y Directores</span></div>`;
    }
    const safeTitleEs = kopEscapeHtml(item.title_es);
    const safeTitleOrig = kopEscapeHtml(item.title_orig);
    const safeKnownFor = kopEscapeHtml(item.known_for || '');
    const poster = item.poster ? `<img src="${kopEscapeHtml(item.poster)}" class="suggest-poster" style="${isActor ? 'border-radius:50%;object-fit:cover;object-position:top;' : ''}">` : `<div class="suggest-poster" style="display:flex;align-items:center;justify-content:center;font-size:1.1rem;background:#1f293d;${isActor ? 'border-radius:50%;' : ''}">${isActor ? '🎭' : '🎬'}</div>`;
    const typeClass = isActor ? 'suggest-type-actor' : (item.media_type === 'Serie' ? 'suggest-type-tv' : 'suggest-type-movie');
    const badgeLabel = isActor ? '🎭 Actor' : kopEscapeHtml(item.media_type);
    const subTitle = isActor 
      ? (safeKnownFor ? `<span style="color:#94a3b8;font-size:0.72rem;">Obras: ${safeKnownFor}</span>` : '')
      : ((item.title_orig && item.title_orig !== item.title_es) ? `<span style="font-style:italic;">${safeTitleOrig}</span>` : '');
    const yr = (!isActor && item.year) ? `<span class="suggest-badge">${kopEscapeHtml(item.year)}</span>` : '';
    const tp = `<span class="suggest-badge ${typeClass}">${badgeLabel}</span>`;

    const actionBtn = isActor 
      ? `<button type="button" class="suggest-fill-btn" style="color:#c084fc;border-color:rgba(168,85,247,0.4);" onclick="openActorDirect(event, ${item.person_id})" title="Ver filmografía">Ver obras →</button>`
      : `<button type="button" class="suggest-fill-btn" onclick="fillSuggestion(event, ${idx})" title="Rellenar en el buscador">Rellenar →</button>`;

    html += `
      <div class="suggest-item" data-idx="${idx}" onclick="selectSuggestion(${idx})">
        ${poster}
        <div class="suggest-info">
          <div class="suggest-title">${safeTitleEs}</div>
          <div class="suggest-meta">${subTitle} ${yr} ${tp}</div>
        </div>
        ${actionBtn}
      </div>
    `;
  });
  html += `<div class="suggest-hint">Usa ↑ ↓ para navegar · Enter para abrir</div>`;
  sBox.innerHTML = html;
  sBox.style.display = 'block';
}

function openActorDirect(e, personId) {
  e.stopPropagation();
  if (personId) {
    location.href = '/actor/' + personId;
  }
}

function highlightSuggestion() {
  const items = document.querySelectorAll('.suggest-item');
  const inp = document.getElementById('search-inp');
  items.forEach((it, idx) => {
    if (idx === selectedSuggestIndex) {
      it.classList.add('active');
      const chosen = currentSuggestions[idx];
      if (chosen && inp) {
        inp.value = chosen.title_orig || chosen.title_es;
      }
    } else {
      it.classList.remove('active');
    }
  });
}

function handleKopMagnetOrSearch(e) {
  const inp = document.getElementById('search-inp');
  const val = (inp ? inp.value : '').trim();
  if (/^magnet:[?]/i.test(val)) {
    if (e && e.preventDefault) e.preventDefault();
    if (e && e.stopPropagation) e.stopPropagation();
    const sBox = document.getElementById('suggest-box');
    if (sBox) sBox.style.display = 'none';
    let mag = val;
    if (true) {
      mag += '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce';
    }
    let title = 'Enlace Magnet Directo';
    try {
      const qStr = mag.split('?')[1] || '';
      const dn = new URLSearchParams(qStr).get('dn');
      if (dn) title = decodeURIComponent(dn.replace(/[+]/g, ' '));
    } catch(err) {}
    openStreamMenu(mag, title, false, true);
    return false;
  }
  triggerSearchLoading(val);
  return true;
}

window.kopLoadingMeta = { poster: '', year: '', rating: '' };

function selectSuggestion(idx) {
  const item = currentSuggestions[idx];
  if (!item) return;
  if (item.media_type === 'Actor' && item.person_id) {
    location.href = '/actor/' + item.person_id;
    return;
  }
  window.kopLoadingMeta = {
    poster: item.poster ? item.poster.replace('/w92/', '/w500/') : '',
    year: item.year || '',
    rating: item.media_type || ''
  };
  const inp = document.getElementById('search-inp');
  const target = item.title_orig || item.title_es;
  if (inp) inp.value = target;
  document.getElementById('suggest-box').style.display = 'none';
  triggerSearchLoading(target);
  let u = '/?q=' + encodeURIComponent(target) + '&picked=1';
  if (item.raw_type) u += '&type=' + encodeURIComponent(item.raw_type);
  if (item.tmdb_id) u += '&tmdb_id=' + encodeURIComponent(item.tmdb_id);
  location.href = u;
}

function fillSuggestion(e, idx) {
  e.stopPropagation();
  const item = currentSuggestions[idx];
  if (!item) return;
  const inp = document.getElementById('search-inp');
  if (inp) {
    inp.value = item.title_orig || item.title_es;
    inp.focus();
  }
}

function clearSearch() {
  const inp = document.getElementById('search-inp');
  const clearBtn = document.getElementById('clear-btn');
  const sBox = document.getElementById('suggest-box');
  if (inp) {
    inp.value = '';
    inp.focus();
  }
  if (clearBtn) clearBtn.style.display = 'none';
  if (sBox) sBox.style.display = 'none';
}

window._kopJarvisData = null;
window._kopJarvisAiCache = null;
window._kopJarvisLens = 'top';
window._kopJarvisQuery = '';

function openGeminiModal() {
  const m = document.getElementById('gemini-modal');
  if (!m) return;
  m.style.display = 'flex';
  const pg = window.__KOP_PAGE__ || {};
  const inp = document.getElementById('search-inp');
  const queryVal = (pg.title || (inp && inp.value.trim()) || pg.query || '').trim();
  const titleEl = document.getElementById('gemini-current-title');
  if (titleEl) titleEl.textContent = queryVal || 'J.A.R.V.I.S';
  fetchGeminiData(queryVal, pg.tmdb_id || '', pg.media_type || '');
}

function closeGeminiModal() {
  const m = document.getElementById('gemini-modal');
  if (m) m.style.display = 'none';
}

function switchGeminiTab(tabName) {
  document.querySelectorAll('.gemini-tab-btn').forEach(btn => btn.classList.remove('active'));
  document.querySelectorAll('.gemini-tab-content').forEach(c => c.style.display = 'none');
  const activeBtn = document.getElementById('tab-btn-' + tabName);
  const activeContent = document.getElementById('tab-content-' + tabName);
  if (activeBtn) activeBtn.classList.add('active');
  if (activeContent) activeContent.style.display = 'flex';
}

function selectGeminiMovie(movieTitle, tmdbId, mediaType) {
  closeGeminiModal();
  if (typeof kopSaveRecentSearch === 'function') kopSaveRecentSearch(movieTitle);
  if (typeof triggerSearchLoading === 'function') { try { triggerSearchLoading(movieTitle); } catch(e){} }
  let u = '/?q=' + encodeURIComponent(movieTitle);
  if (tmdbId) u += '&tmdb_id=' + encodeURIComponent(tmdbId) + '&picked=1';
  if (mediaType === 'tv' || mediaType === 'movie') u += '&type=' + encodeURIComponent(mediaType);
  window.location.href = u;
}

window.jarvisPreviewRec = function(tmdbId, mediaType, title, ev) {
  if (ev) ev.stopPropagation();
  if (!tmdbId || typeof openKopPreview !== 'function') return;
  closeGeminiModal();
  openKopPreview(tmdbId, mediaType || 'movie', title || '');
};

window.jarvisSaveRec = function(btn, tmdbId, mediaType, title, poster, year, rating, ev) {
  if (ev) ev.stopPropagation();
  if (typeof window.kopToggleWatchlistItem !== 'function') return;
  const saved = window.kopToggleWatchlistItem({
    id: Number(tmdbId) || 0,
    title: title,
    poster: poster || '',
    year: year || '',
    rating: Number(rating) || 0,
    type: mediaType || 'movie'
  });
  if (btn) {
    btn.classList.toggle('is-saved', !!saved);
    btn.textContent = saved ? '💖' : '❤️';
    btn.title = saved ? 'Guardado en Mi Lista' : 'Guardar en Mi Lista';
  }
};

function _renderJarvisCards(items) {
  const listEl = document.getElementById('gemini-similar-list');
  if (!listEl) return;
  if (!items || !items.length) {
    listEl.innerHTML = '<div class="jarvis-empty">No hay coincidencias en este filtro. Prueba otro lente arriba o usa <b>🤖 IA Profunda</b>.</div>';
    return;
  }
  const wl = (typeof window.kopGetList === 'function') ? window.kopGetList('kop_watchlist') : [];
  const wlSet = new Set(wl.map(x => String((x && x.title) || '').toLowerCase()));

  listEl.innerHTML = items.map(s => {
    const safeTitle = kopEscapeHtml(s.title || '');
    const jsTitle = String(s.title || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    const jsPoster = String(s.poster || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    const tid = kopEscapeHtml(s.tmdb_id || '');
    const mt = kopEscapeHtml(s.media_type || 'movie');
    const isSaved = wlSet.has(String(s.title || '').toLowerCase());
    const posterHtml = s.poster
      ? `<img class="jarvis-rec-poster" src="${kopEscapeHtml(s.poster)}" alt="${safeTitle}" loading="lazy" />`
      : `<div class="jarvis-rec-poster jarvis-rec-poster-ph">🎬</div>`;
    const ratingChip = s.rating > 0 ? `<span class="jarvis-dna-tag is-rate">★ ${kopEscapeHtml(s.rating)}</span>` : '';
    const tagsHtml = (s.tags || []).map(t => `<span class="jarvis-dna-tag">${kopEscapeHtml(t)}</span>`).join('');
    const previewBtn = s.tmdb_id
      ? `<button type="button" class="jarvis-act-sec" onclick="jarvisPreviewRec('${tid}','${mt}','${jsTitle}',event)" title="Ver tráiler y sinopsis">👁️</button>`
      : '';

    return `<div class="jarvis-rec-card">
      ${posterHtml}
      <div class="jarvis-rec-body">
        <div class="jarvis-rec-top">
          <div class="jarvis-rec-title-wrap">
            <span class="jarvis-rec-title">${safeTitle}</span>
            <span class="jarvis-rec-year">${kopEscapeHtml(s.year || '')}</span>
          </div>
          <span class="jarvis-match-pill">${kopEscapeHtml(s.match || 90)}%</span>
        </div>
        <div class="jarvis-rec-tags">${ratingChip}${tagsHtml}</div>
        <div class="jarvis-rec-reason">${kopEscapeHtml(s.reason || '')}</div>
        <div class="jarvis-rec-actions">
          <button type="button" class="jarvis-act-play" onclick="selectGeminiMovie('${jsTitle}','${tid}','${mt}')">▶ Buscar</button>
          ${previewBtn}
          <button type="button" class="jarvis-act-sec ${isSaved ? 'is-saved' : ''}" onclick="jarvisSaveRec(this,'${tid}','${mt}','${jsTitle}','${jsPoster}','${kopEscapeHtml(s.year||'')}','${kopEscapeHtml(s.rating||0)}',event)" title="${isSaved ? 'En Mi Lista' : 'Guardar en Mi Lista'}">${isSaved ? '💖' : '❤️'}</button>
        </div>
      </div>
    </div>`;
  }).join('');
}

window.setJarvisLens = function(lens) {
  window._kopJarvisLens = lens || 'top';
  document.querySelectorAll('#gemini-modal .jarvis-lens-chip').forEach(btn => {
    btn.classList.toggle('active', btn.getAttribute('data-lens') === window._kopJarvisLens);
  });
  const subEl = document.getElementById('jarvis-lens-sub');
  const data = window._kopJarvisData;
  const all = (data && Array.isArray(data.similar)) ? data.similar : [];

  if (lens === 'ai') {
    if (subEl) subEl.textContent = 'Selección profunda de J.A.R.V.I.S por psicología, atmósfera y tono narrativo.';
    if (Array.isArray(window._kopJarvisAiCache) && window._kopJarvisAiCache.length) {
      _renderJarvisCards(window._kopJarvisAiCache);
      return;
    }
    const listEl = document.getElementById('gemini-similar-list');
    if (listEl) listEl.innerHTML = '<div class="jarvis-loading">🤖 J.A.R.V.I.S está analizando atmósfera, guion y joyas afines...</div>';
    const pg = window.__KOP_PAGE__ || {};
    fetch('/api/gemini', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'curate', q: window._kopJarvisQuery, tmdb_id: pg.tmdb_id || '', media_type: pg.media_type || '' })
    })
    .then(r => r.json())
    .then(d => {
      const picks = (d && Array.isArray(d.similar)) ? d.similar : [];
      window._kopJarvisAiCache = picks;
      if (window._kopJarvisLens === 'ai') _renderJarvisCards(picks);
    })
    .catch(() => {
      if (window._kopJarvisLens === 'ai') _renderJarvisCards(all.slice(0, 6));
    });
    return;
  }

  let filtered = all;
  if (lens === 'dna') {
    if (subEl) subEl.textContent = 'Coincidencia de palabras clave temáticas, subgéneros y estructura de trama.';
    filtered = all.filter(x => x.is_dna);
    if (!filtered.length) filtered = all.slice(0, 8);
  } else if (lens === 'director') {
    if (subEl) subEl.textContent = 'Obras del mismo director / creador o con estilo autoral más cercano.';
    filtered = all.filter(x => x.is_dir);
    if (!filtered.length) {
      if (subEl) subEl.textContent = 'Sin otras obras destacadas del mismo director; mostrando afinidad visual.';
      filtered = all.slice(0, 6);
    }
  } else if (lens === 'gems') {
    if (subEl) subEl.textContent = 'Joyas ocultas: alta calificación pero menos mainstream.';
    filtered = all.filter(x => x.is_gem);
    if (!filtered.length) filtered = all.filter(x => (x.rating || 0) >= 7.2).slice(0, 8);
  } else {
    if (subEl) subEl.textContent = 'Ordenado por coincidencia real de trama, palabras clave, dirección y crítica.';
    filtered = all.slice(0, 12);
  }
  _renderJarvisCards(filtered);
};

function fetchGeminiData(movieQuery, tmdbId, mediaType) {
  const listEl = document.getElementById('gemini-similar-list');
  const infoEl = document.getElementById('gemini-info-content');
  const cacheKey = (tmdbId || '') + ':' + (movieQuery || '');
  if (window._kopJarvisData && window._kopJarvisKey === cacheKey) {
    window.setJarvisLens(window._kopJarvisLens || 'top');
    return;
  }
  window._kopJarvisKey = cacheKey;
  window._kopJarvisQuery = movieQuery;
  window._kopJarvisAiCache = null;
  window._kopJarvisLens = 'top';
  document.querySelectorAll('#gemini-modal .jarvis-lens-chip').forEach(b => b.classList.toggle('active', b.getAttribute('data-lens') === 'top'));

  if (listEl) listEl.innerHTML = '<div class="jarvis-loading">🧬 Analizando ADN cinematográfico...</div>';

  fetch('/api/gemini', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'overview', q: movieQuery, tmdb_id: tmdbId || '', media_type: mediaType || '' })
  })
  .then(r => r.json())
  .then(data => {
    window._kopJarvisData = data;
    const hero = data.hero || {};
    const tEl = document.getElementById('gemini-current-title');
    const mEl = document.getElementById('gemini-hero-meta');
    const thumbWrap = document.getElementById('gemini-hero-thumb-wrap');
    const dnaStrip = document.getElementById('gemini-dna-strip');

    if (tEl && hero.title) tEl.textContent = hero.title;
    if (mEl) {
      const mParts = [];
      if (hero.year) mParts.push(hero.year);
      if (hero.rating && Number(hero.rating) > 0) mParts.push('★ ' + hero.rating);
      if (data.details && data.details.duration) mParts.push(data.details.duration);
      mEl.textContent = mParts.join(' · ') || 'Análisis completo';
    }
    if (thumbWrap && hero.poster) {
      thumbWrap.innerHTML = `<img src="${kopEscapeHtml(hero.poster)}" alt="" class="jarvis-hdr-poster" />`;
    }
    if (dnaStrip) {
      const chips = (hero.genres || []).slice(0, 3).concat((hero.keywords || []).slice(0, 4));
      if (chips.length) {
        dnaStrip.innerHTML = chips.map((c, i) => `<span class="jarvis-dna-pill ${i < 3 ? 'is-genre' : ''}">${kopEscapeHtml(c)}</span>`).join('');
        dnaStrip.style.display = 'flex';
      } else {
        dnaStrip.style.display = 'none';
      }
    }

    window.setJarvisLens('top');

    if (infoEl && data.details) {
      const dt = data.details;
      const castHtml = (dt.cast_items && dt.cast_items.length)
        ? `<div class="jarvis-cast-row">${dt.cast_items.map(c => `<a href="/actor/${c.id}" class="jarvis-cast-chip">${c.photo ? `<img src="${kopEscapeHtml(c.photo)}" alt="">` : ''}<span><b>${kopEscapeHtml(c.name)}</b>${c.role ? `<small>${kopEscapeHtml(c.role)}</small>` : ''}</span></a>`).join('')}</div>`
        : `<div class="gemini-info-val">${kopEscapeHtml(dt.cast || '')}</div>`;

      const sagaHtml = (dt.saga_items && dt.saga_items.length > 1)
        ? `<div class="gemini-info-item" style="margin-top:8px;">
            <div class="gemini-info-label">🎞️ Orden de la Saga (${dt.saga_items.length})</div>
            <div class="jarvis-saga-list">${dt.saga_items.map((sg, i) => {
              const jsT = String(sg.title || '').replace(/\\/g, '\\\\').replace(/'/g, "\\'");
              return `<button type="button" class="jarvis-saga-btn ${sg.is_current ? 'is-cur' : ''}" onclick="selectGeminiMovie('${jsT}','${kopEscapeHtml(sg.tmdb_id||'')}','movie')"><span>${i + 1}. ${kopEscapeHtml(sg.title)}</span><small>${kopEscapeHtml(sg.year || '')}</small></button>`;
            }).join('')}</div>
          </div>`
        : '';

      const boxRow = (dt.budget || dt.revenue)
        ? `<div class="gemini-info-grid" style="margin-top:8px;">
            ${dt.budget ? `<div class="gemini-info-item"><div class="gemini-info-label">💰 Presupuesto</div><div class="gemini-info-val">${kopEscapeHtml(dt.budget)}</div></div>` : ''}
            ${dt.revenue ? `<div class="gemini-info-item"><div class="gemini-info-label">🌍 Taquilla</div><div class="gemini-info-val">${kopEscapeHtml(dt.revenue)}</div></div>` : ''}
          </div>`
        : '';

      infoEl.innerHTML = `
        <div class="gemini-info-grid">
          <div class="gemini-info-item">
            <div class="gemini-info-label">⏱️ Duración</div>
            <div class="gemini-info-val">${kopEscapeHtml(dt.duration || '-')}</div>
          </div>
          <div class="gemini-info-item">
            <div class="gemini-info-label">🎬 Dirección</div>
            <div class="gemini-info-val">${kopEscapeHtml(dt.director || '-')}</div>
          </div>
        </div>
        ${boxRow}
        <div class="gemini-info-item" style="margin-top:8px;">
          <div class="gemini-info-label">🎭 Reparto Principal (toca para ver filmografía)</div>
          ${castHtml}
        </div>
        ${sagaHtml}
        <div class="gemini-info-item" style="margin-top:8px;">
          <div class="gemini-info-label">📖 Sinopsis & Datos</div>
          <div class="gemini-info-val jarvis-info-text">${kopEscapeHtml(dt.overview || dt.curiosity || '')}</div>
        </div>
      `;
    }
  })
  .catch(() => {
    if (listEl) listEl.innerHTML = '<div class="jarvis-empty">Error al conectar con J.A.R.V.I.S. Revisa tu conexión.</div>';
  });
}

function _fmtJarvisMsg(raw) {
  return kopEscapeHtml(raw || '')
    .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
    .replace(/\n/g, '<br>');
}

window._kopJarvisHistory = [];
window._kopJarvisMovie = '';
function sendGeminiChat(quickQ) {
  const inp = document.getElementById('gemini-chat-inp');
  const chatBox = document.getElementById('gemini-chat-box');
  const q = quickQ || (inp ? inp.value.trim() : '');
  if (!q || !chatBox) return;
  if (inp) inp.value = '';

  const userDiv = document.createElement('div');
  userDiv.className = 'gemini-msg-user';
  userDiv.textContent = q;
  chatBox.appendChild(userDiv);
  chatBox.scrollTop = chatBox.scrollHeight;

  const pg = window.__KOP_PAGE__ || {};
  const currentMovie = document.getElementById('gemini-current-title')?.textContent || document.getElementById('search-inp')?.value || pg.title || 'Cine';
  if (window._kopJarvisMovie !== currentMovie) {
    window._kopJarvisMovie = currentMovie;
    window._kopJarvisHistory = [];
  }

  const aiLoading = document.createElement('div');
  aiLoading.className = 'gemini-msg-ai';
  aiLoading.textContent = 'Analizando...';
  chatBox.appendChild(aiLoading);
  chatBox.scrollTop = chatBox.scrollHeight;

  const historyToSend = window._kopJarvisHistory.slice(-8);
  fetch('/api/gemini', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      action: 'chat',
      q: currentMovie,
      tmdb_id: pg.tmdb_id || '',
      media_type: pg.media_type || '',
      question: q,
      history: historyToSend
    })
  })
  .then(r => r.json())
  .then(data => {
    const ans = data.answer || 'No se obtuvo respuesta de J.A.R.V.I.S.';
    aiLoading.innerHTML = _fmtJarvisMsg(ans);
    window._kopJarvisHistory.push({ role: 'user', content: q }, { role: 'assistant', content: ans });
    if (window._kopJarvisHistory.length > 8) {
      window._kopJarvisHistory = window._kopJarvisHistory.slice(-8);
    }
    chatBox.scrollTop = chatBox.scrollHeight;
  })
  .catch(() => {
    aiLoading.textContent = 'Hubo un error al consultar con J.A.R.V.I.S.';
  });
}
let kopState = {
  type: 'movie',
  catalog: 'popular',
  genre: 'all',
  provider: 'all',
  year_from: '',
  year_to: '',
  min_rating: '',
  sort: '',
  person: ''
};
let kopCurrentPage = 1;
let kopIsLoading = false;
let kopHasMore = true;
let kopLoadedIds = new Set();
let kopObserver = null;
let kopScrollInited = false;
let kopCatalogAbort = null;
let kopSheetActive = null;
let kopPressTimer = null;
let kopPressTriggered = false;
let kopTouchStartX = 0;
let kopTouchStartY = 0;
let kopCurrentPreviewTitle = "";

const KOP_OPTIONS = {
  type: {
    title: 'Tipo de Contenido',
    items: [
      { id: 'movie', label: '🎬 Películas' },
      { id: 'tv', label: '📺 Series de TV' },
      { id: 'anime', label: '🎌 Anime & Animación Japonesa' },
      { id: 'kdrama', label: '🇰🇷 K-Dramas & Doramas' },
      { id: 'docu', label: '🌍 Documentales' },
      { id: 'animation', label: '🖌️ Animación & Cartoon' },
      { id: 'spanish', label: '🇪🇸 Cine & Series en Español' },
      { id: 'scifi', label: '👽 Ciencia Ficción & Fantasía' },
      { id: 'horror', label: '🧟 Terror & Suspenso' },
      { id: 'classic_cinema', label: '🏛️ Cine Clásico (Pre-2000)' },
      { id: 'action', label: '💥 Acción & Aventura' },
      { id: 'comedy', label: '😂 Comedia & Humor' }
    ]
  },
  catalog: {
    title: 'Catálogo / Criterio',
    items: [
      { id: 'popular', label: '🔥 Popular' },
      { id: 'watchlist', label: '❤️ Mi Lista (Guardados)' },
      { id: 'continue', label: '🕒 Continuar Viendo' },
      { id: 'now_playing', label: '🎟️ En Cines / En Emisión' },
      { id: 'new', label: '✨ Novedades Recientes' },
      { id: 'top_rated', label: '🏆 Mejor Valoradas' },
      { id: 'trending_day', label: '⚡ Tendencias de Hoy' },
      { id: 'classics', label: '🏛️ Clásicos de Culto' },
      { id: 'hidden_gems', label: '💎 Joyas Ocultas' },
      { id: 'most_voted', label: '🗳️ Más Votadas de la Historia' },
      { id: 'blockbusters', label: '🍿 Taquillazos & Blockbusters' },
      { id: 'family_favorites', label: '👨‍👩‍👧‍👦 Para Toda la Familia' },
      { id: 'upcoming', label: '⏳ Próximos Estrenos' }
    ]
  },
  genre: {
    title: 'Categorías y Géneros',
    items: [
      { id: 'all', label: '✨ Por Defecto' },
      { id: '27', label: '🧟 Terror' },
      { id: '28', label: '💥 Acción' },
      { id: '35', label: '😂 Comedia' },
      { id: '878', label: '👽 Ciencia Ficción' },
      { id: '53', label: '🔪 Suspenso / Thriller' },
      { id: '18', label: '🎭 Drama' },
      { id: '12', label: '🗺️ Aventura' },
      { id: '16', label: '🖌️ Animación' },
      { id: '80', label: '🕵️ Crimen & Policial' },
      { id: '10749', label: '❤️ Romance' },
      { id: '14', label: '🧙 Fantasía' },
      { id: '9648', label: '🔍 Misterio' },
      { id: '10752', label: '🎖️ Bélica & Guerra' },
      { id: '10751', label: '🎈 Familia & Infantil' },
      { id: '99', label: '🎥 Documental' },
      { id: '37', label: '🤠 Western' },
      { id: '36', label: '📜 Historia' },
      { id: '10402', label: '🎵 Música & Conciertos' },
      { id: '10770', label: '📺 Película para TV' }
    ]
  },
  provider: {
    title: 'Plataformas de Streaming',
    items: [
      { id: 'all', label: '🌐 Todas las Plataformas' },
      { id: '8', label: '🔴 Netflix' },
      { id: '1899|384', label: '🟣 HBO Max / Max' },
      { id: '337', label: '✨ Disney+' },
      { id: '119|9', label: '📦 Amazon Prime Video' },
      { id: '350', label: '🍏 Apple TV+' },
      { id: '531', label: '⛰️ Paramount+' },
      { id: '283', label: '🍥 Crunchyroll' },
      { id: '619', label: '⭐ Star+' },
      { id: '386', label: '🦚 Peacock' },
      { id: '15', label: '🟢 Hulu' },
      { id: '149', label: '🔵 Movistar Plus+' },
      { id: '63', label: '🎞️ Filmin' },
      { id: '300', label: '🪐 Pluto TV' }
    ]
  }
};

function initKopScrollListeners() {
  if (kopScrollInited) return;
  kopScrollInited = true;
  const modalEl = document.getElementById('kop-modal');
  let modalTicking = false;
  let winTicking = false;
  let lastModalY = modalEl ? (modalEl.scrollTop || 0) : 0;
  let filtersHidden = false;

  // Single passive scroll listener on #kop-modal for BOTH filters bar hide/show & scroll-to-top button.
  // Infinite pagination is handled exclusively by IntersectionObserver (zero double-firing!).
  if (modalEl) {
    modalEl.addEventListener('scroll', () => {
      if (modalTicking) return;
      modalTicking = true;
      requestAnimationFrame(() => {
        const y = modalEl.scrollTop || 0;
        const dy = y - lastModalY;
        const scrollBtn = document.getElementById('kop-scroll-top');
        if (scrollBtn) scrollBtn.classList.toggle('visible', y > 450);

        const fBar = document.querySelector('.kop-filters-bar');
        if (fBar) {
          if (!filtersHidden && y > 12 && dy > 2) {
            filtersHidden = true;
            fBar.classList.add('kop-filters-hidden');
          } else if (filtersHidden && (dy < -5 || y <= 8)) {
            filtersHidden = false;
            fBar.classList.remove('kop-filters-hidden');
          }
        }
        lastModalY = y > 0 ? y : 0;
        modalTicking = false;
      });
    }, { passive: true });
  }

  window.addEventListener('scroll', () => {
    if (winTicking) return;
    winTicking = true;
    requestAnimationFrame(() => {
      const m = document.getElementById('kop-modal');
      if (!m || m.style.display === 'none') {
        const scrollBtn = document.getElementById('kop-scroll-top');
        if (scrollBtn) scrollBtn.classList.toggle('visible', window.scrollY > 450);
      }
      winTicking = false;
    });
  }, { passive: true });
}

function openKopModal() {
  const m = document.getElementById('kop-modal');
  if (m) {
    m.style.display = 'flex';
    document.body.style.overflow = 'hidden';
    initKopScrollListeners();
    initKopGridInteractions();
    if (kopLoadedIds.size === 0) {
      loadKopCatalog(false);
    }
  }
}

function kopScrollToTop() {
  const modalEl = document.getElementById('kop-modal');
  if (modalEl && modalEl.style.display !== 'none') {
    modalEl.scrollTo({ top: 0, behavior: 'smooth' });
  } else {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
}

function closeKopModal() {
  const m = document.getElementById('kop-modal');
  if (m) {
    m.style.display = 'none';
    document.body.style.overflow = '';
  }
  const sView = document.getElementById('kop-search-results-view');
  if (sView) {
    sView.style.display = 'block';
  }
  closeKopSheet();
  closeKopPreview();
}

function setupKopInfiniteObserver() {
  if (kopObserver) {
    kopObserver.disconnect();
  }
  const sentinel = document.getElementById('kop-infinite-sentinel');
  if (!sentinel) return;

  const modalEl = document.getElementById('kop-modal');
  kopObserver = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
      if (entry.isIntersecting && !kopIsLoading && kopHasMore) {
        kopCurrentPage++;
        loadKopCatalog(true);
      }
    });
  }, {
    root: modalEl,
    rootMargin: '450px 0px 450px 0px',
    threshold: 0
  });
  kopObserver.observe(sentinel);
}

function loadKopCatalog(isAppend = false) {
  const grid = document.getElementById('kop-grid');
  const loading = document.getElementById('kop-loading');
  const infLoading = document.getElementById('kop-infinite-loading');
  const sentinel = document.getElementById('kop-infinite-sentinel');
  if (!grid) return;

  if (isAppend) {
    if (kopIsLoading || !kopHasMore) return;
    kopIsLoading = true;
    if (infLoading) infLoading.style.display = 'block';
  } else {
    if (kopCatalogAbort) {
      try { kopCatalogAbort.abort(); } catch(e) {}
    }
    kopCurrentPage = 1;
    kopHasMore = true;
    kopLoadedIds.clear();
    kopIsLoading = true;
    if (loading) loading.style.display = 'block';
    if (infLoading) infLoading.style.display = 'none';
    grid.style.opacity = '0.35';
  }

  if (kopState.catalog === 'watchlist' || kopState.catalog === 'continue') {
    if (loading) loading.style.display = 'none';
    if (infLoading) infLoading.style.display = 'none';
    grid.style.opacity = '1'; kopIsLoading = false; kopHasMore = false;
    renderKopGrid(window.kopGetList('kop_' + kopState.catalog), false);
    return;
  }

  kopCatalogAbort = new AbortController();
  const signal = kopCatalogAbort.signal;
  const params = new URLSearchParams({
    type: kopState.type,
    catalog: kopState.catalog,
    genre: kopState.genre,
    provider: kopState.provider,
    page: kopCurrentPage
  });
  if (kopState.year_from) params.set('year_from', kopState.year_from);
  if (kopState.year_to) params.set('year_to', kopState.year_to);
  if (kopState.min_rating) params.set('min_rating', kopState.min_rating);
  if (kopState.sort) params.set('sort', kopState.sort);
  if (kopState.person) params.set('person', kopState.person);

  fetch('/api/kop/discover?' + params.toString(), { signal })
    .then(r => {
      if (!r.ok) throw new Error('Status ' + r.status);
      return r.json();
    })
    .then(data => {
      if (signal.aborted) return;
      if (loading) loading.style.display = 'none';
      if (infLoading) infLoading.style.display = 'none';
      grid.style.opacity = '1';
      kopIsLoading = false;

      const rawItems = data.results || [];
      const newItems = [];
      rawItems.forEach(it => {
        const uKey = `${it.type || 'm'}_${it.id}`;
        if (!kopLoadedIds.has(uKey)) {
          kopLoadedIds.add(uKey);
          newItems.push(it);
        }
      });

      if (!isAppend) {
        renderKopGrid(newItems, false);
      } else if (newItems.length > 0) {
        renderKopGrid(newItems, true);
      }

      if (rawItems.length < 8 || kopCurrentPage >= 40) {
        kopHasMore = false;
        if (sentinel) sentinel.style.display = 'none';
      } else {
        kopHasMore = true;
        if (sentinel) sentinel.style.display = 'block';
      }

      setupKopInfiniteObserver();
    })
    .catch(err => {
      if (err && err.name === 'AbortError') return;
      console.warn('[Kop Discover Backend Fail, trying browser TMDB]', err);
      const tType = (kopState.type === 'tv' || kopState.type === 'anime' || kopState.type === 'kdrama') ? 'tv' : 'movie';
      let genreParam = '';
      if (kopState.genre && kopState.genre !== 'all') {
        genreParam = `&with_genres=${encodeURIComponent(kopState.genre)}`;
      }
      let providerParam = '';
      if (kopState.provider && kopState.provider !== 'all') {
        const pReg = (kopState.provider === '15' || kopState.provider === '386') ? 'US' : (kopState.provider === '149' || kopState.provider === '63' ? 'ES' : 'MX');
        providerParam = `&with_watch_providers=${encodeURIComponent(kopState.provider)}&watch_region=${pReg}`;
      }
      fetch(`https://api.themoviedb.org/3/discover/${tType}?api_key=15d2ea6d0dc1d476efbca3eba2b9bbfb&language=es-MX&page=${kopCurrentPage}&include_adult=false&sort_by=popularity.desc${genreParam}${providerParam}`, { signal })
        .then(r => r.json())
        .then(d => {
          if (signal.aborted) return;
          if (loading) loading.style.display = 'none';
          if (infLoading) infLoading.style.display = 'none';
          grid.style.opacity = '1';
          kopIsLoading = false;

          const mapped = (d.results || []).map(r => ({
            id: r.id,
            title: r.title || r.name,
            original_title: r.original_title || r.original_name,
            poster: r.poster_path ? `https://image.tmdb.org/t/p/w500${r.poster_path}` : '',
            year: (r.release_date || r.first_air_date || '').substring(0, 4),
            rating: Number((r.vote_average || 0).toFixed(1)),
            overview: r.overview || '',
            type: tType
          }));

          const newItems = [];
          mapped.forEach(it => {
            const uKey = `${it.type || 'm'}_${it.id}`;
            if (!kopLoadedIds.has(uKey)) {
              kopLoadedIds.add(uKey);
              newItems.push(it);
            }
          });

          if (!isAppend) {
            renderKopGrid(newItems, false);
          } else if (newItems.length > 0) {
            renderKopGrid(newItems, true);
          }

          if (mapped.length < 8) {
            kopHasMore = false;
          }
          setupKopInfiniteObserver();
        })
        .catch(err2 => {
          if (err2 && err2.name === 'AbortError') return;
          if (loading) loading.style.display = 'none';
          if (infLoading) infLoading.style.display = 'none';
          grid.style.opacity = '1';
          kopIsLoading = false;
          kopHasMore = false;
        });
    });
}

function renderKopGrid(items, append = false) {
  const grid = document.getElementById("kop-grid");
  if (!grid) return;

  if (!append && (!items || items.length === 0)) {
    grid.innerHTML = '<div style="grid-column:1/-1; text-align:center; padding:60px 20px; color:#94a3b8; font-size:0.92rem;">No se encontraron títulos para esta categoría.</div>';
    return;
  }

  let pbMap = null;
  if (kopState.catalog === "continue" && typeof kopGetLocalPlaybackMap === "function") {
    try { pbMap = kopGetLocalPlaybackMap(); } catch (e) { pbMap = null; }
  }

  let html = "";
  items.forEach(it => {
    const rawTitle = it.title || "";
    const safeAttr = kopEscapeHtml(rawTitle);
    const safeId = kopEscapeHtml(it.id);
    const safeType = kopEscapeHtml(it.type);
    const posterImg = kopEscapeHtml((it.poster||"").replace("/w500/","/w342/")) || "https://placehold.co/300x450/111827/475569?text=Sin+Poster";
    const isList = (kopState.catalog === "watchlist" || kopState.catalog === "continue"); const ratingHtml = isList ? `<div class="kop-card-badge" onclick="event.stopPropagation();window.kopRemoveFromList('${kopState.catalog}','${safeAttr.replace(/'/g,"")}')" style="background:#ef4444;color:#fff;pointer-events:auto;padding:3px 7px;">✕</div>` : (it.rating > 0 ? `<div class="kop-card-badge">★ ${kopEscapeHtml(it.rating)}</div>` : "");
    const isNowPlaying = (kopState.catalog === "now_playing");
    const badgeTagHtml = isNowPlaying ? `<div class="kop-card-tag">EN CINES</div>` : "";

    let cwBarHtml = "";
    let metaLine = kopEscapeHtml(it.year || "");
    if (kopState.catalog === "continue" && pbMap) {
      let bestRec = null;
      const tidStr = String(it.id || "").trim();
      const tLow = rawTitle.toLowerCase().trim();
      Object.keys(pbMap).forEach(k => {
        const r = pbMap[k];
        if (!r || !(r.position_sec > 5)) return;
        const matchId = tidStr && tidStr !== "0" && (String(r.tmdb_id || "") === tidStr || k.indexOf(":" + tidStr) !== -1);
        const matchTitle = tLow && String(r.title || "").toLowerCase().trim() === tLow;
        if (matchId || matchTitle) {
          if (!bestRec || (r.updated_at || 0) > (bestRec.updated_at || 0)) bestRec = r;
        }
      });
      if (bestRec) {
        const pos = Number(bestRec.position_sec || 0);
        const dur = Number(bestRec.duration_sec || 0);
        const pct = dur > 30 ? Math.max(4, Math.min(98, Math.round((pos / dur) * 100))) : 15;
        cwBarHtml = `<div class="kop-cw-prog-track"><div class="kop-cw-prog-fill" style="width:${pct}%"></div></div>`;
        const remMin = dur > pos ? Math.max(1, Math.round((dur - pos) / 60)) : 0;
        const epTag = (bestRec.season > 0 && bestRec.episode > 0)
          ? (`S${String(bestRec.season).padStart(2,'0')}E${String(bestRec.episode).padStart(2,'0')}`)
          : "";
        const infoParts = [];
        if (epTag) infoParts.push(epTag);
        if (remMin > 0) infoParts.push(remMin + "m rest.");
        else infoParts.push(pct + "%");
        metaLine = `<span class="kop-cw-meta">${kopEscapeHtml(infoParts.join(" · "))}</span>`;
      }
    }

    html += `
      <div class="kop-card"
           data-id="${safeId}"
           data-type="${safeType}"
           data-title="${safeAttr}">
        <img src="${posterImg}" alt="${safeAttr}" loading="lazy" decoding="async" draggable="false" style="pointer-events:none;-webkit-user-drag:none;user-select:none;" />
        ${badgeTagHtml}
        ${ratingHtml}
        ${cwBarHtml}
        <div class="kop-card-overlay">
          <div class="kop-card-title">${safeAttr}</div>
          <div class="kop-card-meta">${metaLine}</div>
        </div>
      </div>
    `;
  });

  if (append) {
    grid.insertAdjacentHTML("beforeend", html);
  } else {
    grid.innerHTML = html;
  }

  initKopGridInteractions();
}

function initKopGridInteractions() {
  const grid = document.getElementById("kop-grid");
  if (!grid || grid.dataset.interactionsInited) return;
  grid.dataset.interactionsInited = "true";

  // Evitar menú contextual nativo de Android Chrome al mantener presionado
  grid.addEventListener("contextmenu", (e) => {
    const card = e.target.closest(".kop-card");
    if (card) {
      e.preventDefault();
      return false;
    }
  });

  // Inicio de toque (Móvil)
  grid.addEventListener("touchstart", (e) => {
    const card = e.target.closest(".kop-card");
    if (!card) return;

    kopPressTriggered = false;
    if (kopPressTimer) clearTimeout(kopPressTimer);

    if (e.touches && e.touches[0]) {
      kopTouchStartX = e.touches[0].clientX;
      kopTouchStartY = e.touches[0].clientY;
    }

    const id = card.dataset.id;
    const type = card.dataset.type;
    const title = card.dataset.title;

    // Temporizador de pulsación prolongada (460ms)
    kopPressTimer = setTimeout(() => {
      kopPressTriggered = true;
      try { if (navigator.vibrate) navigator.vibrate(45); } catch(ve) {}
      openKopPreview(id, type, title);
    }, 460);
  }, { passive: true });

  // Movimiento de toque: si desliza más de 20px, está scrolleando el catálogo -> cancelar
  grid.addEventListener("touchmove", (e) => {
    if (!kopPressTimer) return;
    if (e.touches && e.touches[0]) {
      const diffX = Math.abs(e.touches[0].clientX - kopTouchStartX);
      const diffY = Math.abs(e.touches[0].clientY - kopTouchStartY);
      if (diffX > 20 || diffY > 20) {
        clearTimeout(kopPressTimer);
        kopPressTimer = null;
      }
    }
  }, { passive: true });

  grid.addEventListener("touchend", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  grid.addEventListener("touchcancel", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  // Ratón (PC / Desktop)
  grid.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const card = e.target.closest(".kop-card");
    if (!card) return;

    kopPressTriggered = false;
    if (kopPressTimer) clearTimeout(kopPressTimer);

    const id = card.dataset.id;
    const type = card.dataset.type;
    const title = card.dataset.title;

    kopPressTimer = setTimeout(() => {
      kopPressTriggered = true;
      openKopPreview(id, type, title);
    }, 460);
  });

  grid.addEventListener("mouseup", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  grid.addEventListener("mouseleave", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  // Clic (Toque simple o clic de ratón = Búsqueda directa de Torrents)
  grid.addEventListener("click", (e) => {
    const card = e.target.closest(".kop-card");
    if (!card) return;

    // Si fue una pulsación prolongada que abrió la interfaz del tráiler, evitar buscar
    if (kopPressTriggered) {
      kopPressTriggered = false;
      e.preventDefault();
      e.stopPropagation();
      return;
    }

    const title = card.dataset.title;
    if (title) {
      window.kopLoadingMeta = {
        poster: card.querySelector('img')?.src || '',
        year: card.querySelector('.kop-card-meta')?.textContent || '',
        rating: card.querySelector('.kop-card-badge')?.textContent || ''
      };
      executeKopSearch(title);
    }
  });
}

function openKopPreview(id, type, title) {
  if (kopPressTimer) clearTimeout(kopPressTimer);
  kopPressTimer = null;
  kopCurrentPreviewTitle = title; window.kopTargetType = (type === 'tv' || type === 'anime' || type === 'kdrama') ? 'tv' : 'movie'; window.kopTargetId = id || '';
  const p = document.getElementById("kop-preview");
  const tEl = document.getElementById("kop-preview-title");
  const rEl = document.getElementById("kop-preview-rating");
  const yEl = document.getElementById("kop-preview-year");
  const gEl = document.getElementById("kop-preview-genres");
  const sEl = document.getElementById("kop-preview-synopsis");
  const vBox = document.getElementById("kop-preview-video-box");

  if (tEl) tEl.textContent = title;
  if (rEl) rEl.textContent = "⭐ Cargando...";
  if (yEl) yEl.textContent = "...";
  if (gEl) gEl.textContent = "";
  if (sEl) sEl.textContent = "Buscando tráiler oficial...";
  if (vBox) vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#94a3b8;font-size:0.85rem;">Cargando tráiler...</div>';
  if (p) p.classList.add("open");

  const mType = (type === 'tv' || type === 'anime' || type === 'kdrama') ? 'tv' : 'movie';
  const tmdbKey = '15d2ea6d0dc1d476efbca3eba2b9bbfb';

  function applyPreview(d) {
    if (tEl) tEl.textContent = d.title || title;
    const score = (d.rating && d.rating > 0) ? (d.rating + ' / 10') : 'N/A';
    if (rEl) rEl.textContent = '⭐ ' + score + ' (IMDb/TMDB)';
    if (yEl) yEl.textContent = d.year || '';
    if (gEl) gEl.textContent = d.genres || '';
    if (sEl) { let extra = ''; if (d.cast && d.cast.length) { extra += '<div style="display:flex;gap:6px;overflow-x:auto;margin-top:10px;padding-bottom:4px;">' + d.cast.map(c => `<a href="/actor/${c.id}" style="display:flex;align-items:center;gap:5px;background:#161f33;border:1px solid #263554;border-radius:16px;padding:3px 8px 3px 3px;color:#e2e8f0;font-size:0.7rem;text-decoration:none;white-space:nowrap;flex-shrink:0;">${c.photo ? `<img src="${c.photo}" style="width:22px;height:22px;border-radius:50%;object-fit:cover;">` : ''}<span>${c.name}</span></a>`).join('') + '</div>'; } if (d.saga && d.saga.length) { extra += '<div style="display:flex;gap:5px;overflow-x:auto;margin-top:6px;">' + d.saga.map(sg => `<a href="/?q=${encodeURIComponent(sg.title)}" style="background:rgba(230,26,56,0.16);border:1px solid rgba(230,26,56,0.35);color:#fecdd3;border-radius:6px;padding:3px 7px;font-size:0.68rem;text-decoration:none;white-space:nowrap;">🎞️ ${sg.title}</a>`).join('') + '</div>'; } extra += `<button type="button" onclick="this.textContent=window.kopToggleWatchlistItem({id:${d.id||0},title:'${(d.title||title).replace(/'/g,'')}',poster:'${d.poster||''}',year:'${d.year||''}',rating:${d.rating||0},type:'${mType}'})?'💖 Guardado en Mi Lista':'❤️ Guardar en Mi Lista'" style="margin-top:8px;width:100%;padding:8px;border-radius:10px;background:#1e293b;border:1px solid #334155;color:#f8fafc;font-weight:700;font-size:0.78rem;cursor:pointer;">❤️ Guardar en Mi Lista</button>`; sEl.innerHTML = kopEscapeHtml(d.overview || 'Sin sinopsis disponible.') + extra; }
    if (vBox) {
      if (d.trailer_key) {
        const ytHtml = '<iframe src="https://www.youtube.com/embed/' + d.trailer_key + '?autoplay=1&rel=0" allowfullscreen style="width:100%;height:100%;border:none;"></iframe><a href="https://www.youtube.com/watch?v=' + d.trailer_key + '" target="_blank" style="position:absolute;bottom:6px;right:6px;background:rgba(0,0,0,0.85);color:#ff2a4b;font-size:0.72rem;font-weight:700;padding:4px 8px;border-radius:6px;text-decoration:none;border:1px solid rgba(255,42,75,0.4);">▶ YouTube</a>';
        vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#fde68a;font-size:0.82rem;font-weight:700;">🎬 Abriendo tráiler...</div>';
        setTimeout(() => {
          const pv = document.getElementById("kop-preview");
          if (pv && pv.classList.contains("open")) vBox.innerHTML = ytHtml;
        }, 220);
      } else if (d.backdrop || d.poster) {
        vBox.innerHTML = '<img src="' + (d.backdrop || d.poster) + '" style="width:100%;height:100%;object-fit:cover;" /><div style="position:absolute;bottom:8px;right:8px;background:rgba(0,0,0,0.8);padding:4px 10px;border-radius:6px;font-size:0.75rem;color:#f8fafc;">Tráiler no disponible</div>';
      } else {
        vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#64748b;">No hay tráiler</div>';
      }
    }
  }

  fetch('/api/kop/details?id=' + id + '&type=' + mType)
    .then(r => { if (!r.ok) throw new Error('err'); return r.json(); })
    .then(d => applyPreview(d))
    .catch(() => {
      fetch('https://api.themoviedb.org/3/' + mType + '/' + id + '?api_key=' + tmdbKey + '&language=es-MX&append_to_response=videos')
        .then(r => r.json())
        .then(async td => {
          let ytKey = '';
          const vids = (td.videos && td.videos.results) || [];
          for (let v of vids) {
            if (v.site === 'YouTube' && (v.type === 'Trailer' || !ytKey)) { ytKey = v.key; if (v.type === 'Trailer') break; }
          }
          if (!ytKey) {
            try {
              const vr = await fetch('https://api.themoviedb.org/3/' + mType + '/' + id + '/videos?api_key=' + tmdbKey);
              const vd = await vr.json();
              for (let v of (vd.results || [])) {
                if (v.site === 'YouTube' && (v.type === 'Trailer' || !ytKey)) { ytKey = v.key; if (v.type === 'Trailer') break; }
              }
            } catch(e){}
          }
          applyPreview({
            title: td.title || td.name || title,
            year: (td.release_date || td.first_air_date || '').substring(0, 4),
            rating: Number((td.vote_average || 0).toFixed(1)),
            overview: td.overview || 'Sin sinopsis',
            genres: (td.genres || []).map(g => g.name).slice(0, 3).join(' • '),
            trailer_key: ytKey,
            backdrop: td.backdrop_path ? ('https://image.tmdb.org/t/p/w780' + td.backdrop_path) : '',
            poster: td.poster_path ? ('https://image.tmdb.org/t/p/w500' + td.poster_path) : ''
          });
        }).catch(() => {
          if (sEl) sEl.textContent = 'Error al cargar';
          if (vBox) vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#64748b;">Tráiler no disponible</div>';
        });
    });
}

function closeKopPreview() {
  const p = document.getElementById("kop-preview");
  if (p) p.classList.remove("open");
  const vBox = document.getElementById("kop-preview-video-box");
  if (vBox) vBox.innerHTML = "";
}

function executeKopSearchFromPreview() {
  const title = kopCurrentPreviewTitle;
  closeKopPreview();
  if (title) {
    executeKopSearch(title);
  }
}
function applyKopAdvancedFilters() {
  kopState.year_from = (document.getElementById('kop-adv-yfrom')?.value || '').trim();
  kopState.year_to = (document.getElementById('kop-adv-yto')?.value || '').trim();
  kopState.min_rating = (document.getElementById('kop-adv-rating')?.value || '').trim();
  kopState.sort = (document.getElementById('kop-adv-sort')?.value || '').trim();
  kopState.person = (document.getElementById('kop-adv-person')?.value || '').trim();
  const hasAny = !!(kopState.year_from || kopState.year_to || kopState.min_rating || kopState.sort || kopState.person);
  const btn = document.getElementById('kop-btn-advanced');
  const lbl = document.getElementById('kop-label-advanced');
  if (btn) btn.classList.toggle('active', hasAny);
  if (lbl) {
    const parts = [];
    if (kopState.year_from || kopState.year_to) parts.push((kopState.year_from || '…') + '-' + (kopState.year_to || '…'));
    if (kopState.min_rating) parts.push('★' + kopState.min_rating + '+');
    if (kopState.person) parts.push(kopState.person);
    if (kopState.sort === 'year_desc') parts.push('Más recientes');
    else if (kopState.sort === 'rating_desc') parts.push('Mejor nota');
    lbl.textContent = parts.length ? ('🎯 ' + parts.join(' · ')) : '🎯 Año / Nota / Actor';
  }
  closeKopSheet();
  loadKopCatalog(false);
}
function clearKopAdvancedFilters() {
  kopState.year_from = ''; kopState.year_to = ''; kopState.min_rating = ''; kopState.sort = ''; kopState.person = '';
  const btn = document.getElementById('kop-btn-advanced');
  const lbl = document.getElementById('kop-label-advanced');
  if (btn) btn.classList.remove('active');
  if (lbl) lbl.textContent = '🎯 Año / Nota / Actor';
  closeKopSheet();
  loadKopCatalog(false);
}
function openKopSheet(filterKey) {
  kopSheetActive = filterKey;
  const sheet = document.getElementById('kop-sheet');
  const titleEl = document.getElementById('kop-sheet-title');
  const listEl = document.getElementById('kop-sheet-list');
  if (!sheet) return;

  if (filterKey === 'advanced') {
    if (titleEl) titleEl.innerHTML = '<span>🎯 Filtros Avanzados</span>';
    if (listEl) {
      listEl.innerHTML = `
        <div style="padding:8px 4px;">
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div class="kop-adv-field"><label>Año desde</label><input id="kop-adv-yfrom" type="number" inputmode="numeric" placeholder="ej: 2015" value="${kopEscapeHtml(kopState.year_from)}" /></div>
            <div class="kop-adv-field"><label>Año hasta</label><input id="kop-adv-yto" type="number" inputmode="numeric" placeholder="ej: 2026" value="${kopEscapeHtml(kopState.year_to)}" /></div>
          </div>
          <div class="kop-adv-field"><label>Valoración mínima (TMDB)</label>
            <select id="kop-adv-rating">
              <option value="" ${!kopState.min_rating ? 'selected' : ''}>Cualquiera</option>
              <option value="6" ${kopState.min_rating === '6' ? 'selected' : ''}>★ 6.0+</option>
              <option value="7" ${kopState.min_rating === '7' ? 'selected' : ''}>★ 7.0+</option>
              <option value="7.5" ${kopState.min_rating === '7.5' ? 'selected' : ''}>★ 7.5+</option>
              <option value="8" ${kopState.min_rating === '8' ? 'selected' : ''}>★ 8.0+</option>
            </select>
          </div>
          <div class="kop-adv-field"><label>Ordenar resultados por</label>
            <select id="kop-adv-sort">
              <option value="" ${!kopState.sort ? 'selected' : ''}>Por defecto del catálogo</option>
              <option value="year_desc" ${kopState.sort === 'year_desc' ? 'selected' : ''}>📅 Más recientes primero</option>
              <option value="year_asc" ${kopState.sort === 'year_asc' ? 'selected' : ''}>🏛️ Más antiguos primero</option>
              <option value="rating_desc" ${kopState.sort === 'rating_desc' ? 'selected' : ''}>🏆 Mayor valoración</option>
            </select>
          </div>
          <div class="kop-adv-field"><label>Actor o Director</label><input id="kop-adv-person" type="text" placeholder="ej: Nolan, DiCaprio, Villeneuve..." value="${kopEscapeHtml(kopState.person)}" /></div>
          <div style="display:flex;gap:8px;margin-top:12px;">
            <button type="button" class="kv-btn-search" style="min-height:46px;" onclick="applyKopAdvancedFilters()">✅ Aplicar Filtros</button>
            <button type="button" class="kv-btn-trailer" style="min-height:46px;" onclick="clearKopAdvancedFilters()">🧹 Limpiar</button>
          </div>
        </div>
      `;
      listEl.scrollTop = 0;
    }
    sheet.classList.add('open');
    return;
  }

  const cfg = KOP_OPTIONS[filterKey];
  if (!cfg) return;

  if (titleEl) {
    titleEl.innerHTML = `<span>${cfg.title}</span> <span style="font-size:0.74rem; color:#a1a1aa; background:rgba(255,255,255,0.06); padding:3px 9px; border-radius:999px; font-weight:600;">${cfg.items.length} opciones</span>`;
  }

  let html = '';
  const curVal = kopState[filterKey];
  cfg.items.forEach(it => {
    const isSelected = curVal === it.id;
    html += `
      <div class="kop-sheet-item ${isSelected ? 'selected' : ''}" onclick="selectKopFilter('${filterKey}', '${it.id}', '${it.label.replace(/'/g, "\'")}')">
        <span>${it.label}</span>
        ${isSelected ? '<span class="kop-sheet-check">✓</span>' : ''}
      </div>
    `;
  });
  if (listEl) {
    listEl.innerHTML = html;
    listEl.scrollTop = 0;
  }
  sheet.classList.add('open');
}

function closeKopSheet() {
  const sheet = document.getElementById('kop-sheet');
  if (sheet) sheet.classList.remove('open');
  kopSheetActive = null;
}

function selectKopFilter(filterKey, id, label) {
  kopState[filterKey] = id;
  const lblEl = document.getElementById('kop-label-' + filterKey);
  if (lblEl) {
    if (filterKey === 'genre' && id === 'all') {
      lblEl.textContent = 'Por Defecto';
    } else if (filterKey === 'provider' && id === 'all') {
      lblEl.textContent = 'Plataformas';
    } else {
      const cleanLabel = label.replace(/^[^\w\s\u00C0-\u017F\+]+/, '').trim();
      lblEl.textContent = cleanLabel || label;
    }
  }
  const btnEl = document.getElementById('kop-btn-' + filterKey);
  if (btnEl) {
    if (id !== 'all' && !(id === 'movie' && filterKey === 'type') && !(id === 'popular' && filterKey === 'catalog')) {
      btnEl.classList.add('active');
    } else {
      btnEl.classList.remove('active');
    }
  }
  closeKopSheet();

  kopCurrentPage = 1;
  kopHasMore = true;
  kopLoadedIds.clear();
  const m = document.getElementById('kop-modal');
  if (m) m.scrollTop = 0;
  loadKopCatalog(false);
}

function handleKopBackNav() { window.location.href = "/"; }

document.addEventListener('DOMContentLoaded', () => {
  setupSuggest();
  initKopScrollListeners();
  initKopGridInteractions();
  const urlParams = new URLSearchParams(window.location.search);
  const q = urlParams.get('q');
  if (!q || !q.trim()) {
    if (typeof loadKopCatalog === 'function') { try { loadKopCatalog(false); } catch(e){} }
    setTimeout(openKopModal, 3200);
  }
});

/* === KOP JS BLOCK 2 === */
(function(){
  var el = document.getElementById('kop-nf-intro');
  var box = document.getElementById('knf-beams-box');
  if(!el || !box) return;
  if(location.search.indexOf('q=') !== -1){ el.style.display = 'none'; return; }

  // Pre-construir 30 rayos GPU una sola vez antes de arrancar (0 lag durante la animación)
  var cols = ['#e11d48','#fbbf24','#fffbeb','#f59e0b','#d97706','#fb7185','#fde68a','#b45309'];
  var frag = document.createDocumentFragment();
  for(var i=0; i<30; i++){
    var d = document.createElement('div');
    d.className = 'knf-beam';
    var side = (i % 2 === 0) ? 1 : -1;
    var norm = (Math.floor(i / 2) + 0.5) / 15; // de 0.03 a 0.97
    var x0 = (side * norm * 18).toFixed(1) + 'vw';
    var x1 = (side * norm * 28).toFixed(1) + 'vw';
    var x2 = (side * Math.pow(norm, 0.85) * 48).toFixed(1) + 'vw';
    var x3 = (side * (12 + Math.pow(norm, 0.8) * 68)).toFixed(1) + 'vw';
    var sw = (0.45 + (i % 4) * 0.35).toFixed(2);
    var op = (0.65 + (i % 3) * 0.15).toFixed(2);
    var bd = ((norm * 0.14)).toFixed(3) + 's';
    var c = cols[i % cols.length];
    d.style.cssText = '--x0:' + x0 + ';--x1:' + x1 + ';--x2:' + x2 + ';--x3:' + x3 + ';--sw:' + sw + ';--op:' + op + ';--bd:' + bd + ';background:linear-gradient(180deg,transparent 0%,' + c + ' 22%,#fffbeb 50%,' + c + ' 78%,transparent 100%);';
    frag.appendChild(d);
  }
  box.appendChild(frag);

  var audio = new Audio("/tudum.mp3");
  var started = false, tFade = null, tEnd = null, vInterval = null, unlockFn = null;

  window.endKopIntro = function(e){
    if(e) e.stopPropagation();
    clearTimeout(tFade); clearTimeout(tEnd); clearInterval(vInterval);
    if(unlockFn){ document.removeEventListener('touchstart', unlockFn); document.removeEventListener('click', unlockFn); unlockFn = null; }
    try { audio.pause(); } catch(err){}
    if(el){
      el.classList.add('knf-fadeout');
      setTimeout(function(){ el.style.display = 'none'; }, 600);
    }
  };

  function runGpuShow(){
    if(started) return;
    started = true;
    el.classList.remove('knf-fadeout', 'knf-run');
    void el.offsetWidth;
    el.classList.add('knf-run');

    vInterval = setInterval(function(){
      if(audio && !audio.paused && audio.currentTime >= 2.65){
        var r = Math.max(0, (3.80 - audio.currentTime) / 1.15);
        audio.volume = Math.min(1, Math.max(0, r * r));
      }
    }, 50);

    tFade = setTimeout(function(){ el.classList.add('knf-fadeout'); }, 3180);
    tEnd = setTimeout(function(){ window.endKopIntro(); }, 3800);
  }

  document.addEventListener('DOMContentLoaded', function(){
    audio.currentTime = 0; audio.volume = 1.0;
    var p = audio.play();
    if(p && p.then){
      p.then(runGpuShow).catch(function(){
        runGpuShow();
        unlockFn = function(){
          if(el && el.style.display === 'none') return;
          audio.play().catch(function(){});
          document.removeEventListener('touchstart', unlockFn);
          document.removeEventListener('click', unlockFn);
          unlockFn = null;
        };
        document.addEventListener('touchstart', unlockFn, {once:true, passive:true});
        document.addEventListener('click', unlockFn, {once:true});
      });
    } else { runGpuShow(); }
  });
})();

/* === KOP JS BLOCK 3 === */
async function pasteAndOpenPortalMagnet() {
  const inp = document.getElementById('portal-magnet-inp');
  const clr = document.getElementById('portal-magnet-clear');
  try {
    const txt = (await navigator.clipboard.readText() || '').trim();
    if (txt && inp) {
      inp.value = txt;
      if (clr) clr.style.display = 'block';
      openPortalMagnetBar();
      return;
    }
  } catch(e) {}
  if (inp) inp.focus();
  const t = document.getElementById('toast');
  if (t) { t.innerText = '📋 Mantén presionado el campo para pegar tu magnet'; t.style.display = 'block'; setTimeout(() => { t.style.display = 'none'; }, 3000); }
}
function openPortalMagnetBar(e) {
  if (e && e.preventDefault) { e.preventDefault(); e.stopPropagation(); }
  const inp = document.getElementById('portal-magnet-inp');
  const val = (inp ? inp.value : '').trim();
  if (/manifest\.json|^stremio:\/\/|addonlatam|latinobrid|stremx\.net|lat-add|lzid\.me/i.test(val)) {
    fetch('/api/kop/save_addon', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({url:val})})
      .then(r=>r.json()).then(d=>{
        const t = document.getElementById('toast');
        if (t) { t.innerText = d.ok ? ('✅ ' + d.name + ' actualizado. Recargando...') : ('⚠️ ' + d.msg); t.style.display = 'block'; }
        if (d.ok) setTimeout(()=>location.reload(), 1200);
      });
    return false;
  }
  if (!/^magnet:[?]/i.test(val)) {
    const t = document.getElementById('toast');
    if (t) {
      t.innerText = '⚠️ Pega un enlace magnet:? válido';
      t.style.display = 'block';
      setTimeout(() => { t.style.display = 'none'; }, 3000);
    }
    return false;
  }
  let mag = val + '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce';
  let title = 'Enlace Magnet Directo';
  try {
    const dn = new URLSearchParams(mag.split('?')[1] || '').get('dn');
    if (dn) title = decodeURIComponent(dn.replace(/[+]/g, ' '));
  } catch(err) {}
  openStreamMenu(mag, title, false, true);
  return false;
}

/* === KOP JS BLOCK 5 === */
let streamMagnet = '';
let streamUseRD = false;
let streamFileIdx = -1;
function kopLoadRdFiles() { const b = document.getElementById('rd-files-box'); if (!b) return; if (b.style.display === 'block') { b.style.display = 'none'; return; } b.style.display = 'block'; b.innerHTML = '<div style="color:#94a3b8;font-size:0.74rem;padding:6px;">Cargando archivos...</div>'; fetch('/rd_stream?list=1&magnet=' + encodeURIComponent(streamMagnet)).then(r=>r.json()).then(d=>{ if (!d.files || !d.files.length) { b.innerHTML = '<div style="color:#94a3b8;font-size:0.74rem;padding:6px;">1 solo archivo.</div>'; return; } b.innerHTML = d.files.map(f => `<div onclick="streamFileIdx=${f.idx};document.querySelectorAll('.rdf-it').forEach(x=>x.style.background='#131b2e');this.style.background='#1e3a8a';" class="rdf-it"><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">🎬 ${f.name}</span><span style="color:#38bdf8;flex-shrink:0;">${f.size}</span></div>`).join(''); }).catch(()=>{ b.innerHTML = 'Error.'; }); }
function renderFavStars() {
  const fav = localStorage.getItem('kop_fav_player') || '';
  ['mpv', 'just', 'vlc', 'mx'].forEach(p => {
    const el = document.getElementById('fav-p-' + p);
    if (el) {
      const isFav = (fav === p);
      el.textContent = isFav ? '★' : '☆';
      el.classList.toggle('is-active', isFav);
      el.style.color = isFav ? '#f5c542' : '#78716c';
      const tile = el.closest('.kop-player-tile');
      if (tile) tile.classList.toggle('is-fav', isFav);
    }
  });
}
function toggleFavPlayer(p, ev) {
  if (ev) { ev.preventDefault(); ev.stopPropagation(); }
  const cur = localStorage.getItem('kop_fav_player') || '';
  localStorage.setItem('kop_fav_player', cur === p ? '' : p);
  renderFavStars();
}
var kopTvSourceMeta = { magnet: '', useRD: true, fileIdx: -1, streamTitle: '' };
var _kopLastPbSyncTs = 0;
window._kopSavedPlayback = null;
window._kopRestoreSubActive = false;
window._kopRestoreAudioLock = false;

/* === v50.18: PERFIL MULTI-DISPOSITIVO (LAN/TV = owner | kopcinema.dpdns.org = dispositivo aislado) === */
function kopIsLocalLanHost() {
  var h = String(location.hostname || '').toLowerCase();
  if (!h || h === 'localhost' || h === '127.0.0.1' || h === '::1' || h.endsWith('.local')) return true;
  if (/^192\.168\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
  if (/^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
  if (/^172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}$/.test(h)) return true;
  return false;
}

function kopGetOrCreateDeviceId() {
  try {
    var id = localStorage.getItem('kop_device_id');
    if (id && /^dev_[a-zA-Z0-9_-]{6,32}$/.test(id)) return id;
    var rnd = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10)).replace(/[^a-z0-9]/gi, '').slice(0, 12);
    id = 'dev_' + rnd;
    localStorage.setItem('kop_device_id', id);
    return id;
  } catch(e) {
    return 'dev_local';
  }
}

window.kopGetProfileId = function() {
  try {
    var override = localStorage.getItem('kop_profile_mode') || '';
    if (override === 'owner') return 'owner';
    if (override === 'device') return kopGetOrCreateDeviceId();
  } catch(e) {}
  return kopIsLocalLanHost() ? 'owner' : kopGetOrCreateDeviceId();
};

window.kopProfileHeaders = function(extra) {
  var h = Object.assign({ 'X-Kop-Profile': window.kopGetProfileId() }, extra || {});
  return h;
};

function kopProfileStorageKey(baseKey) {
  var pid = window.kopGetProfileId();
  return (pid === 'owner') ? baseKey : (baseKey + '_' + pid);
}

function kopBuildPlaybackKey() {
  if (kopTvSourceMeta && kopTvSourceMeta.itemKey) return String(kopTvSourceMeta.itemKey);
  var pg = window.__KOP_PAGE__ || {};
  var mt = String((kopTvSourceMeta && kopTvSourceMeta.mediaType) || pg.media_type || 'movie').toLowerCase();
  var tid = String((kopTvSourceMeta && kopTvSourceMeta.tmdbId) || pg.tmdb_id || '').trim();
  var sNum = parseInt((kopTvSourceMeta && kopTvSourceMeta.season) || pg.season || 0, 10) || 0;
  var eNum = parseInt((kopTvSourceMeta && kopTvSourceMeta.episode) || pg.episode || 0, 10) || 0;
  if (!sNum && !eNum) {
    var epM = String((kopTvSourceMeta && kopTvSourceMeta.query) || pg.query || location.search || '').match(/S(\d+)E(\d+)/i);
    if (epM) { sNum = parseInt(epM[1], 10); eNum = parseInt(epM[2], 10); }
  }
  var epSuffix = (sNum > 0 && eNum > 0) ? (':s' + sNum + 'e' + eNum) : '';
  if (tid && tid !== '0') return mt + ':' + tid + epSuffix;
  var base = String((kopTvSourceMeta && kopTvSourceMeta.query) || pg.query || pg.title || (document.querySelector('.hero-title') && document.querySelector('.hero-title').textContent) || '').trim().toLowerCase().slice(0, 100);
  return base ? ('q:' + base) : '';
}

function kopGetLocalPlaybackMap() {
  try { return JSON.parse(localStorage.getItem(kopProfileStorageKey('kop_playback_sessions')) || '{}'); } catch(e) { return {}; }
}

function kopPutLocalPlayback(key, rec) {
  if (!key || !rec) return;
  try {
    var m = kopGetLocalPlaybackMap();
    m[key] = rec;
    var ks = Object.keys(m);
    if (ks.length > 80) {
      ks.sort(function(a, b){ return (m[a].updated_at || 0) - (m[b].updated_at || 0); });
      delete m[ks[0]];
    }
    localStorage.setItem(kopProfileStorageKey('kop_playback_sessions'), JSON.stringify(m));
  } catch(e) {}
}

window.kopRefreshSmartPlayBtn = function(rec) {
  var btn = document.querySelector('.hc-btn-primary[onclick*="kopSmartPlay"]');
  if (!btn) return;
  if (rec && rec.stream_magnet && (rec.position_sec || 0) >= 5) {
    var posTxt = kopFmtTime(rec.position_sec);
    var subHint = rec.sub_mode === 'mkv' ? ' · Sub MKV' : (rec.sub_mode === 'ext' ? ' · Sub .SRT' : '');
    btn.textContent = '⚡ Continuar ' + posTxt;
    btn.title = 'Reanudar justo donde quedaste (' + posTxt + subHint + ')';
    btn.classList.add('kop-smart-resume');
  } else {
    btn.textContent = '⚡ Smart Play';
    btn.title = 'Reproducir la mejor opción disponible';
    btn.classList.remove('kop-smart-resume');
  }
};

window.kopSavePlaybackState = function(forceSync) {
  var m = document.getElementById('kop-tv-modal');
  var v = document.getElementById('kop-tv-video');
  if (!v || !kopTvSourceMeta || !kopTvSourceMeta.magnet) return;
  if (!forceSync && (!m || m.style.display === 'none')) return;
  var key = kopBuildPlaybackKey();
  if (!key) return;
  var pg = window.__KOP_PAGE__ || {};
  var realPos = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
  var realDur = (kopTvTotalDur > 0) ? kopTvTotalDur : (isFinite(v.duration) ? v.duration : 0);
  if (realPos < 1 && !forceSync) return;
  var nowTs = Math.floor(Date.now() / 1000);
  var sNum = parseInt((kopTvSourceMeta && kopTvSourceMeta.season) || pg.season || 0, 10) || 0;
  var eNum = parseInt((kopTvSourceMeta && kopTvSourceMeta.episode) || pg.episode || 0, 10) || 0;
  if (!sNum && !eNum) {
    var epM = String((kopTvSourceMeta && kopTvSourceMeta.streamTitle) || pg.query || location.search || '').match(/S(\d+)E(\d+)/i);
    if (epM) { sNum = parseInt(epM[1], 10); eNum = parseInt(epM[2], 10); }
  }
  var mType = String((kopTvSourceMeta && kopTvSourceMeta.mediaType) || (sNum ? 'tv' : (pg.media_type || 'movie'))).toLowerCase();
  var posterUrl = String((kopTvSourceMeta && kopTvSourceMeta.poster) || (document.querySelector('.movie-hero img') && document.querySelector('.movie-hero img').src) || pg.poster || '').trim();
  var yearVal = String((kopTvSourceMeta && kopTvSourceMeta.year) || (document.querySelector('.hero-year') && document.querySelector('.hero-year').textContent) || '').trim();
  var titleVal = String((kopTvSourceMeta && kopTvSourceMeta.title) || pg.title || (document.querySelector('.hero-title') && document.querySelector('.hero-title').textContent) || kopTvSourceMeta.streamTitle || '').trim();
  var queryVal = String((kopTvSourceMeta && kopTvSourceMeta.query) || pg.query || titleVal).trim();
  var tmdbVal = String((kopTvSourceMeta && kopTvSourceMeta.tmdbId) || pg.tmdb_id || '').trim();
  var rec = {
    item_key: key,
    profile_id: window.kopGetProfileId(),
    title: titleVal,
    query: queryVal,
    poster: posterUrl,
    media_type: mType,
    tmdb_id: tmdbVal,
    year: yearVal,
    season: sNum,
    episode: eNum,
    stream_magnet: kopTvSourceMeta.magnet,
    stream_title: kopTvSourceMeta.streamTitle || (document.getElementById('kop-tv-title') && document.getElementById('kop-tv-title').textContent) || '',
    use_rd: kopTvSourceMeta.useRD ? 1 : 0,
    file_idx: typeof kopTvSourceMeta.fileIdx === 'number' ? kopTvSourceMeta.fileIdx : -1,
    position_sec: Math.floor(realPos),
    duration_sec: Math.floor(realDur || 0),
    remux_mode: kopTvRemux ? 1 : 0,
    audio_idx: Math.max(0, parseInt(kopTvAudio || 0, 10)),
    sub_mode: (window.kopActiveSubMode === 'mkv' || window.kopActiveSubMode === 'ext') ? window.kopActiveSubMode : 'none',
    sub_mkv_idx: (window.kopActiveSubMode === 'mkv' && typeof window.kopActiveMkvIdx === 'number') ? window.kopActiveMkvIdx : -1,
    sub_ext_url: (window.kopActiveSubMode === 'ext' && window.kopActiveExtUrl) ? window.kopActiveExtUrl : '',
    sub_delay: Math.round((window.kopSubDelay || 0) * 10) / 10,
    sub_style_idx: parseInt(window.kopSubStyleIdx || 0, 10) || 0,
    playback_rate: +(v.playbackRate || 1.0).toFixed(2),
    updated_at: nowTs
  };
  kopPutLocalPlayback(key, rec);
  window._kopSavedPlayback = rec;
  window.kopRefreshSmartPlayBtn(rec);

  var nowMs = Date.now();
  if (!forceSync && (nowMs - _kopLastPbSyncTs) < 5500) return;
  _kopLastPbSyncTs = nowMs;
  try {
    fetch('/api/kop/playback', {
      method: 'POST',
      headers: window.kopProfileHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(rec),
      keepalive: true
    }).catch(function(){});
  } catch(e) {}
};

window.kopLoadSavedPlayback = async function() {
  var key = kopBuildPlaybackKey();
  if (!key) return null;
  var localRec = kopGetLocalPlaybackMap()[key] || null;
  if (localRec) {
    window._kopSavedPlayback = localRec;
    window.kopRefreshSmartPlayBtn(localRec);
  }
  try {
    var pg = window.__KOP_PAGE__ || {};
    var qs = 'key=' + encodeURIComponent(key) + '&q=' + encodeURIComponent(pg.query || '') + '&title=' + encodeURIComponent(pg.title || '') + '&profile=' + encodeURIComponent(window.kopGetProfileId());
    var r = await fetch('/api/kop/playback?' + qs, { headers: window.kopProfileHeaders() });
    var d = await r.json();
    if (d && d.ok && d.item && d.item.stream_magnet) {
      var srv = d.item;
      if (!localRec || (srv.updated_at || 0) >= (localRec.updated_at || 0)) {
        kopPutLocalPlayback(key, srv);
        window._kopSavedPlayback = srv;
        window.kopRefreshSmartPlayBtn(srv);
        return srv;
      }
    }
  } catch(e) {}
  return window._kopSavedPlayback || localRec;
};

async function kopSmartPlay() {
  var btn = document.querySelector('.hc-btn-primary[onclick*="kopSmartPlay"]');
  var saved = window._kopSavedPlayback;
  if (!saved || !saved.stream_magnet) {
    saved = await window.kopLoadSavedPlayback();
  }
  if (saved && saved.stream_magnet) {
    var prevTxt = btn ? btn.textContent : '⚡ Smart Play';
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Reanudando ' + kopFmtTime(saved.position_sec || 0) + '...'; }
    kopTvToast('⚡ Reanudando justo donde quedaste (' + kopFmtTime(saved.position_sec || 0) + ')...', 2800);
    try {
      var mag = saved.stream_magnet;
      var sTitle = saved.stream_title || saved.title || (window.__KOP_PAGE__ && window.__KOP_PAGE__.title) || 'The Kop Cinema';
      var useRD = saved.use_rd !== 0;
      var fIdx = (typeof saved.file_idx === 'number') ? saved.file_idx : -1;
      kopTvSourceMeta = { magnet: mag, useRD: useRD, fileIdx: fIdx, streamTitle: sTitle };
      if (/^https?:\/\//i.test(mag)) {
        kopOpenTvPlayer(mag, sTitle, mag, saved);
        return;
      }
      var epM = (window.location.search + ' ' + sTitle + ' ' + (saved.query || '')).match(/S\d+E\d+/i);
      var epParam = (epM ? ('&ep=' + encodeURIComponent(epM[0])) : '') + (fIdx >= 0 ? ('&f_idx=' + fIdx) : '');
      var resp = await fetch((useRD ? '/rd_stream?magnet=' : '/stream/start?magnet=') + encodeURIComponent(mag) + epParam);
      var d = await resp.json();
      if (d && d.url && !d.error) {
        kopOpenTvPlayer(d.url, sTitle, d.direct_url || d.url, saved);
        return;
      }
      kopTvToast('⚠️ ' + ((d && d.error) || 'No se pudo reanudar este enlace; abriendo mejor opción...'), 3200);
    } catch(err) {
      kopTvToast('⚠️ Error al reconectar; abriendo mejor opción...', 2600);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = prevTxt; }
    }
  }
  const cardBtn = document.querySelector('.torrent-card[data-instant="true"] .btn-play-stream') || document.querySelector('.torrent-card .btn-play-stream');
  if (cardBtn) cardBtn.click();
  else alert('No hay torrents disponibles para reproducir.');
}
function openStreamMenu(m, t, useRD, forceMenu) {
  if (!m) { alert('Sin enlace'); return; }
  streamMagnet = m;
  streamUseRD = !!useRD;
  streamFileIdx = -1;
  const rfb = document.getElementById('rd-files-btn'), rfx = document.getElementById('rd-files-box');
  if (rfb) rfb.style.display = useRD ? 'block' : 'none';
  if (rfx) { rfx.style.display = 'none'; rfx.innerHTML = ''; }
  document.getElementById('stream-modal-movie').textContent = t || '';
  document.getElementById('stream-modal-status').textContent = '';
  document.getElementById('stream-modal').style.display = 'flex';
  try { history.pushState({kopModal:'stream'}, ''); } catch(e){}
  if (window.kopSaveContinue) window.kopSaveContinue(t);
  renderFavStars();
  (function() {
    const tvSub = document.getElementById('kop-cast-tv-sub');
    if (!tvSub) return;
    fetch('/api/status').then(r => r.json()).then(d => {
      if (!d) return;
      tvSub.textContent = d.tv_connected
        ? ('🟢 Samsung TV conectada · Envío instantáneo')
        : ('Abre ' + (d.tv_url || 'http://IP:5000/tv') + ' en tu TV');
    }).catch(() => {});
  })();
  const fav = localStorage.getItem('kop_fav_player') || '';
  if (fav && !forceMenu) { startStreamAndOpen(fav); return; }
  // v21: Zero premature RD/Node pre-warming! Wait until user explicitly chooses a player.
}
var kopTvRawUrl = '', kopTvExtUrl = '', kopTvHdrType = '', kopTvHdrDismissed = false, kopTvRemux = true, kopTvAudio = 0, kopTvOffset = 0, kopTvTotalDur = 0, kopTvDragging = false, kopTvAudioCount = 1, kopTvTracks = [], kopTvHistoryPushed = false;
var kopTvVcodec = '', kopTvFormatName = '', kopTvDirectCompat = true, kopTvLoadSeq = 0, kopTvSeekTimer = null, kopTvPendingSeek = null, kopTvTriedMkvFallback = false, kopTvProbeDone = false;
var kopTvRemuxGen = 0, kopTvSyncedGen = 0;
var kopDirectAuxAudio = null, kopDirectAudioBase = 0, kopDirectAudioStartSs = 0, kopDirectSyncLock = false, kopDirectAuxSeq = 0, kopDirectSeeking = false, kopLastSyncCheck = 0, kopNextEpPrefetched = false, kopLastSavedSec = -1;
var KOP_TV_SID = 'tab_' + Math.random().toString(36).slice(2, 10);
window.KOP_TV_SID = KOP_TV_SID;
window._kopRemuxHasSub = false;

function kopLog() {}

function kopTvToast(msg, ms) {
  var t = document.getElementById('toast');
  if (!t) return;
  t.innerText = msg;
  t.style.display = 'block';
  clearTimeout(window._kopToastTmr);
  window._kopToastTmr = setTimeout(function(){ t.style.display = 'none'; }, ms || 2600);
}

function kopTvSetLoading(show, txt) {
  var el = document.getElementById('kop-tv-loading');
  var lb = document.getElementById('kop-tv-loading-txt');
  if (lb && txt) lb.textContent = txt;
  if (el) el.style.display = show ? 'flex' : 'none';
}

var kopHlsInst = null, kopHlsLibLoading = false, kopHlsLibCbs = [];
function kopIsHlsUrl(u) {
  if (!u) return false;
  var s = String(u);
  if (/\/rd_proxy\/|\.(mkv|mp4|avi|webm)($|\?)/i.test(s)) return false;
  return /\.m3u8($|\?)/i.test(s) || /[?&](format|type)=m3u8\b/i.test(s);
}
function kopDestroyHls() {
  if (kopHlsInst) {
    try { kopHlsInst.destroy(); } catch(e){}
    kopHlsInst = null;
  }
}
function kopEnsureHlsLib(cb) {
  if (typeof window.Hls !== 'undefined') { cb(true); return; }
  kopHlsLibCbs.push(cb);
  if (kopHlsLibLoading) return;
  kopHlsLibLoading = true;
  var urls = [
    'https://cdn.jsdelivr.net/npm/hls.js@1.5.18/dist/hls.min.js',
    'https://unpkg.com/hls.js@1.5.18/dist/hls.min.js'
  ];
  var finish = function(ok) {
    kopHlsLibLoading = false;
    var q = kopHlsLibCbs.slice();
    kopHlsLibCbs = [];
    q.forEach(function(fn){ try { fn(ok); } catch(e){} });
  };
  var tryLoad = function(i) {
    if (i >= urls.length) { finish(false); return; }
    var sc = document.createElement('script');
    sc.src = urls[i];
    sc.async = true;
    sc.onload = function() { finish(typeof window.Hls !== 'undefined'); };
    sc.onerror = function() { tryLoad(i + 1); };
    document.head.appendChild(sc);
  };
  tryLoad(0);
}
/* === v50.23: PRIORIDAD ESTRICTA DE AUDIO (1. Latino -> 2. Castellano -> 3. Inglés) === */
window.kopScoreAudioTrack = function(tr) {
  if (!tr) return 99;
  if (typeof tr.prio === 'number' && isFinite(tr.prio)) return tr.prio;
  var raw = String((tr.lang || '') + ' ' + (tr.name || '') + ' ' + (tr.title || '')).toLowerCase();
  var norm = raw.replace(/[\-_./()\[\],:|]+/g, ' ');
  var isCom = /\b(commentary|comentarios?|director'?s?\s+commentary|audio\s+description|descripci[oó]n\s+de\s+audio|visually\s+impaired|descriptive)\b/.test(norm);
  var pen = isCom ? 10 : 0;
  var isCast = /\b(castellano|castilian|cast|espa[nñ]a|spain|ib[eé]rico|european\s+spanish|es\s+es|spa\s+es)\b/.test(norm);
  var isLat = !isCast && /\b(lat|latino|latam|latinoam[eé]rica|latinoamericano|latin\s+america|latin|419|mx|mex|m[eé]xico|mexico|es\s+419|es\s+mx|es\s+la|es\s+lat|es\s+ar|es\s+co|es\s+cl|es\s+pe|es\s+us|spa\s+lat|spa\s+mx|spa\s+419|hispano)\b/.test(norm);
  var isSpa = !isCast && /\b(spa|esn|esp|es|spanish|espa[nñ]ol)\b/.test(norm);
  var isEng = /\b(eng|en|english|ingl[eé]s|en\s+us|en\s+gb|us\s+english|uk\s+english)\b/.test(norm);
  if (isLat) return 0 + pen;
  if (isCast) return 1 + pen;
  if (isSpa) return 2 + pen;
  if (isEng) return 3 + pen;
  return 4 + pen;
};

window.kopPickPreferredAudioIdx = function(tracks) {
  if (!Array.isArray(tracks) || tracks.length === 0) return 0;
  if (tracks.length === 1) return (typeof tracks[0].idx === 'number') ? tracks[0].idx : 0;
  var bestIdx = (typeof tracks[0].idx === 'number') ? tracks[0].idx : 0;
  var bestPrio = window.kopScoreAudioTrack(tracks[0]);
  for (var i = 0; i < tracks.length; i++) {
    var pr = window.kopScoreAudioTrack(tracks[i]);
    var trIdx = (typeof tracks[i].idx === 'number') ? tracks[i].idx : i;
    if (pr <= 3 && pr < bestPrio) {
      bestPrio = pr;
      bestIdx = trIdx;
    } else if (bestPrio >= 10 && pr < bestPrio) {
      bestPrio = pr;
      bestIdx = trIdx;
    }
  }
  return bestIdx;
};

function kopSyncHlsAudioTracks(hls) {
  if (!hls || !hls.audioTracks || !hls.audioTracks.length) return;
  kopTvTracks = hls.audioTracks.map(function(tr, idx) {
    var nm = tr.name || tr.lang || ('Audio ' + (idx + 1));
    var lg = (tr.lang && tr.name && tr.name.toLowerCase().indexOf(tr.lang.toLowerCase()) === -1)
      ? (tr.name + ' (' + tr.lang.toUpperCase() + ')')
      : nm;
    var pr = window.kopScoreAudioTrack({ lang: lg, name: tr.name || '', title: tr.lang || '' });
    return { idx: idx, lang: lg, native_ok: true, prio: pr, is_latino: pr <= 2 };
  });
  kopTvAudioCount = kopTvTracks.length;
  if (!window._kopRestoreAudioLock && kopTvTracks.length > 1) {
    kopTvAudio = window.kopPickPreferredAudioIdx(kopTvTracks);
  }
  if (kopTvAudio >= 0 && kopTvAudio < kopTvTracks.length && hls.audioTrack !== kopTvAudio) {
    try { hls.audioTrack = kopTvAudio; } catch(e){}
  } else if (hls.audioTrack >= 0) {
    kopTvAudio = hls.audioTrack;
  }
  kopUpdateAudBtn();
  var pk = document.getElementById('kop-aud-picker');
  if (pk && pk.classList.contains('open') && typeof window.kopRenderAudioPicker === 'function') {
    window.kopRenderAudioPicker();
  }
}

function kopNeedsAuxAudioInDirect() {
  if (kopTvRemux) return false;
  if (kopHlsInst || kopIsHlsUrl(kopTvRawUrl)) return false;
  var tr = (kopTvTracks && kopTvTracks[kopTvAudio]) ? kopTvTracks[kopTvAudio] : null;
  if (kopTvAudio > 0) return true;
  if (tr && typeof tr.native_ok === 'boolean') return !tr.native_ok;
  if (/\.mp4($|\?)/i.test(kopTvRawUrl) || /mp4|mov/i.test(kopTvFormatName || '')) return false;
  return true;
}

function kopBuildDirectUrl(rawUrl) {
  if (!rawUrl) return '';
  if (rawUrl.indexOf('/rd_proxy/') >= 0 || rawUrl.indexOf('/tv_direct?') >= 0) return rawUrl;
  if (/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//i.test(rawUrl)) return rawUrl;
  if (rawUrl.indexOf(location.origin) === 0) return rawUrl;
  return '/tv_direct?u=' + encodeURIComponent(rawUrl);
}

function kopStopAuxAudio() {
  kopDirectAuxSeq++;
  kopDirectSyncLock = false;
  if (kopDirectAuxAudio) {
    try {
      kopDirectAuxAudio.oncanplay = null;
      kopDirectAuxAudio.onplaying = null;
      kopDirectAuxAudio.onerror = null;
      kopDirectAuxAudio.pause();
      kopDirectAuxAudio.removeAttribute('src');
      kopDirectAuxAudio.load();
    } catch(e){}
  }
}

function kopSyncAuxAudio(forceReload, explicitSs) {
  var v = document.getElementById('kop-tv-video');
  if (!v || !kopNeedsAuxAudioInDirect()) {
    kopStopAuxAudio();
    if (v) v.muted = false;
    return;
  }
  if (!kopDirectAuxAudio) {
    kopDirectAuxAudio = new Audio();
    kopDirectAuxAudio.preload = 'auto';
  }
  var vTime = (typeof explicitSs === 'number' && isFinite(explicitSs)) ? Math.max(0, explicitSs) : (v.currentTime || 0);
  var hasSrc = !!(kopDirectAuxAudio.getAttribute && kopDirectAuxAudio.getAttribute('src'));
  var aTime = kopDirectAudioStartSs + (kopDirectAuxAudio.currentTime || 0);
  var drift = vTime - aTime;

  if (!forceReload && hasSrc && Math.abs(drift) <= 0.75) {
    v.muted = true;
    kopDirectAuxAudio.playbackRate = v.playbackRate || 1.0;
    if (!v.paused && kopDirectAuxAudio.paused && !kopDirectSyncLock) {
      var rp = kopDirectAuxAudio.play();
      if (rp && rp.catch) rp.catch(function(){});
    }
    return;
  }

  var myAuxSeq = ++kopDirectAuxSeq;
  var shouldResume = !v.paused || kopDirectSyncLock;
  kopDirectSyncLock = true;
  kopDirectAudioStartSs = vTime;
  kopDirectAudioBase = vTime;
  v.muted = true;
  try { v.pause(); } catch(e){}
  kopTvSetLoading(true, 'Sincronizando audio...');

  var safetyTmr = setTimeout(function() {
    if (myAuxSeq !== kopDirectAuxSeq) return;
    kopDirectSyncLock = false;
    kopTvSetLoading(false);
    if (shouldResume) {
      try { v.play().catch(function(){}); } catch(e){}
    }
  }, 6500);

  var startBoth = function() {
    if (myAuxSeq !== kopDirectAuxSeq) return;
    clearTimeout(safetyTmr);
    kopDirectAuxAudio.oncanplay = null;
    kopDirectAuxAudio.onerror = null;
    kopDirectSyncLock = false;
    kopTvSetLoading(false);
    v.muted = true;
    kopDirectAuxAudio.playbackRate = v.playbackRate || 1.0;
    var exactStart = kopDirectAudioStartSs + (kopDirectAuxAudio.currentTime || 0);
    if (Math.abs((v.currentTime || 0) - exactStart) > 0.08) {
      try { v.currentTime = exactStart; } catch(e){}
    }
    if (shouldResume) {
      var pa = kopDirectAuxAudio.play();
      if (pa && pa.catch) pa.catch(function(){});
      var pv = v.play();
      if (pv && pv.catch) pv.catch(function(){});
    }
  };

  kopDirectAuxAudio.oncanplay = startBoth;
  kopDirectAuxAudio.onerror = function() {
    if (myAuxSeq !== kopDirectAuxSeq) return;
    clearTimeout(safetyTmr);
    kopDirectSyncLock = false;
    kopTvSetLoading(false);
    v.muted = false;
    if (shouldResume) { try { v.play().catch(function(){}); } catch(e){} }
  };
  kopDirectAuxAudio.src = '/tv_audio?sid=' + encodeURIComponent(KOP_TV_SID) + '&u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + vTime.toFixed(3) + '&t=' + Date.now();
  kopDirectAuxAudio.load();
}

function kopFetchRemuxSync() {
  if (!kopTvRemux) return;
  fetch('/tv_live_state?sid=' + encodeURIComponent(KOP_TV_SID))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (!d || typeof window.kopApplyProbeData !== 'function') return;
      var prevAudio = kopTvAudio;
      var v = document.getElementById('kop-tv-video');
      var canAuto = !window._kopAutoAudioApplied && !window._kopRestoreAudioLock
        && Array.isArray(d.tracks) && d.tracks.length > 1
        && (!v || (v.currentTime || 0) < 20);
      window.kopApplyProbeData(d, canAuto);
      if (canAuto) {
        window._kopAutoAudioApplied = true;
        if (kopTvAudio !== prevAudio) {
          var audLbl = (kopTvTracks[kopTvAudio] && kopTvTracks[kopTvAudio].lang) || 'Audio preferido';
          kopTvReloadVideo('Cambiando a ' + audLbl + '...');
        }
      }
    })
    .catch(function(){});
}

function kopFmtTime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h > 0 ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (s < 10 ? '0' : '') + s;
}

function kopUpdateAudBtn() {
  var ab = document.getElementById('kop-tv-aud-btn');
  if (!ab) return;
  var total = (kopTvTracks && kopTvTracks.length) ? kopTvTracks.length : Math.max(kopTvAudioCount || 1, 1);
  var curIdx = (kopTvAudio || 0) + 1;
  var trackInfo = (kopTvTracks && kopTvTracks[kopTvAudio]) ? kopTvTracks[kopTvAudio].lang : '';
  var shortInfo = trackInfo ? trackInfo.replace(/\s*\([^)]*\)\s*$/, '').slice(0, 18) : ('Audio ' + curIdx);
  ab.textContent = '🔊 ' + shortInfo + ' (' + curIdx + '/' + total + ')';
}

window.kopShowHdrPill = function(hdrLabel) {
  if (!hdrLabel || kopTvHdrDismissed) return;
  var pill = document.getElementById('kop-hdr-pill');
  var txt = document.getElementById('kop-hdr-pill-txt');
  if (!pill) return;
  if (txt) {
    if (hdrLabel === 'DV') txt.textContent = 'Dolby Vision · Si ves colores raros usa VLC/Just';
    else txt.textContent = hdrLabel + ' Nativo (HW)';
  }
  pill.classList.add('show');
};
window.kopDismissHdrPill = function(ev) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  kopTvHdrDismissed = true;
  var pill = document.getElementById('kop-hdr-pill');
  if (pill) pill.classList.remove('show');
};

window.kopUpdateSliderFill = function(val, maxVal) {
  var sl = document.getElementById('kop-tv-slider');
  if (!sl) return;
  var mx = (typeof maxVal === 'number' && maxVal > 0) ? maxVal : (parseFloat(sl.max) || 0);
  var cur = (typeof val === 'number' && isFinite(val)) ? val : (parseFloat(sl.value) || 0);
  var pct = mx > 0 ? Math.max(0, Math.min(100, (cur / mx) * 100)) : 0;
  sl.style.setProperty('--kop-prog', pct.toFixed(2) + '%');
};

window.kopApplyProbeData = function(d, allowAutoAudio) {
  if (!d) return;
  if (d.duration > 0 && d.duration !== kopTvTotalDur) {
    kopTvTotalDur = Math.floor(d.duration);
    var sl = document.getElementById('kop-tv-slider'), dl = document.getElementById('kop-tv-dur-lbl');
    if (sl) { sl.max = kopTvTotalDur; window.kopUpdateSliderFill(parseFloat(sl.value) || kopTvOffset, kopTvTotalDur); }
    if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
  }
  if (d.ext_url) kopTvExtUrl = d.ext_url;
  if (d.vcodec) kopTvVcodec = d.vcodec;
  if (d.hdr_type && !kopTvHdrType) {
    kopTvHdrType = d.hdr_type;
    window.kopTvHdrType = kopTvHdrType;
    window.kopShowHdrPill(kopTvHdrType);
    if (typeof window.kopFxRefresh === 'function') window.kopFxRefresh(false);
  }
  if (d.format_name) kopTvFormatName = d.format_name;
  if (typeof d.direct_compat === 'boolean') kopTvDirectCompat = d.direct_compat;

  // Lock exact keyframe start timestamp from FFmpeg so clock, subtitles, and mode switching stay 0ms-synced
  if (kopTvRemux && typeof d.remux_gen === 'number' && d.remux_gen > 0 && typeof d.remux_ss === 'number' && d.remux_ss >= 0) {
    if (d.remux_gen !== kopTvSyncedGen) {
      kopTvSyncedGen = d.remux_gen;
      kopTvRemuxGen = d.remux_gen;
      if (Math.abs(kopTvOffset - d.remux_ss) > 0.08 && Math.abs(kopTvOffset - d.remux_ss) < 35) {
        kopTvOffset = d.remux_ss;
      }
    }
  }

  var tracksChanged = false;
  if (Array.isArray(d.tracks) && d.tracks.length > 0) {
    if (d.tracks.length >= kopTvTracks.length || d.probed_by === 'ffprobe') {
      kopTvTracks = d.tracks;
      kopTvAudioCount = d.tracks.length;
      tracksChanged = true;
    }
    if (allowAutoAudio && !window._kopRestoreAudioLock && kopTvTracks.length > 1) {
      var prefIdx = window.kopPickPreferredAudioIdx(kopTvTracks);
      if (prefIdx >= 0 && prefIdx < kopTvTracks.length) {
        kopTvAudio = prefIdx;
      }
    }
  } else if (d.audios > 0 && kopTvTracks.length === 0) {
    kopTvAudioCount = d.audios;
  }

  if (Array.isArray(d.mkv_subs) && d.mkv_subs.length > 0) {
    var prevSubLen = (window.kopMkvSubs || []).length;
    if (d.mkv_subs.length >= prevSubLen || d.probed_by === 'ffprobe') {
      window.kopMkvSubs = d.mkv_subs;
      if (prevSubLen === 0 && window.kopAutoStartSub) window.kopAutoStartSub();
      var spk = document.getElementById('kop-sub-picker');
      if (spk && spk.classList.contains('open') && window.kopRenderSubPicker) window.kopRenderSubPicker();
    }
  }
  kopUpdateAudBtn();
  if (tracksChanged) {
    var apk = document.getElementById('kop-aud-picker');
    if (apk && apk.classList.contains('open')) window.kopRenderAudioPicker();
  }
};

var kopResumeKey = '';
function kopGetResumeMap() { try { return JSON.parse(localStorage.getItem('kop_resume_times') || '{}'); } catch(e) { return {}; } }
function kopGetCanonicalResumeKey(title, rawUrl) {
  var pbKey = (typeof kopBuildPlaybackKey === 'function') ? kopBuildPlaybackKey() : '';
  if (pbKey) return pbKey;
  return String(title || rawUrl || '').trim().toLowerCase().slice(0, 120);
}
function kopIsCompletedPos(sec, dur) {
  return (dur > 120 && (sec / dur) >= 0.95 && (dur - sec) < 90);
}
function kopLookupCrossTorrentResume(canonKey, rawFallbackKey) {
  var bestSec = 0;
  var bestTs = -1;
  var consider = function(sec, dur, ts) {
    sec = Math.floor(Number(sec) || 0);
    dur = Math.floor(Number(dur) || 0);
    ts = Number(ts) || 0;
    if (sec <= 15 || kopIsCompletedPos(sec, dur)) return;
    if (ts > bestTs || (ts === bestTs && sec > bestSec)) {
      bestTs = ts;
      bestSec = sec;
    }
  };
  try {
    // 1. Active in-memory saved playback for this movie/episode
    var sp = window._kopSavedPlayback;
    if (sp && canonKey && sp.item_key === canonKey) {
      consider(sp.position_sec, sp.duration_sec, (sp.updated_at || 0) * 1000);
    }
    // 2. Local playback sessions map keyed by movie/episode (shared across all addons/torrents)
    if (canonKey && typeof kopGetLocalPlaybackMap === 'function') {
      var lp = kopGetLocalPlaybackMap()[canonKey];
      if (lp) consider(lp.position_sec, lp.duration_sec, (lp.updated_at || 0) * 1000);
    }
    // 3. Resume times map (canonical key + raw torrent fallback)
    var rmap = kopGetResumeMap();
    if (canonKey && rmap[canonKey]) {
      consider(rmap[canonKey].sec, rmap[canonKey].dur || 0, rmap[canonKey].ts || 0);
    }
    if (rawFallbackKey && rawFallbackKey !== canonKey && rmap[rawFallbackKey]) {
      consider(rmap[rawFallbackKey].sec, rmap[rawFallbackKey].dur || 0, rmap[rawFallbackKey].ts || 0);
    }
    // 4. Synced SQLite continue-watching cache in localStorage
    var pg = window.__KOP_PAGE__ || {};
    var pgTmdb = String((kopTvSourceMeta && kopTvSourceMeta.tmdbId) || pg.tmdb_id || '').trim();
    var pgType = String((kopTvSourceMeta && kopTvSourceMeta.mediaType) || pg.media_type || 'movie').toLowerCase();
    var pgS = parseInt((kopTvSourceMeta && kopTvSourceMeta.season) || pg.season || 0, 10) || 0;
    var pgE = parseInt((kopTvSourceMeta && kopTvSourceMeta.episode) || pg.episode || 0, 10) || 0;
    var contKey = (typeof kopProfileStorageKey === 'function') ? kopProfileStorageKey('kop_continue') : 'kop_continue';
    var contList = JSON.parse(localStorage.getItem(contKey) || '[]');
    if (Array.isArray(contList)) {
      for (var i = 0; i < contList.length; i++) {
        var it = contList[i];
        if (!it) continue;
        var matchKey = canonKey && it.item_key && it.item_key === canonKey;
        var matchTmdb = pgTmdb && pgTmdb !== '0' && String(it.tmdb_id || '') === pgTmdb
          && String(it.type || 'movie').toLowerCase() === pgType
          && (parseInt(it.season || 0, 10) || 0) === pgS
          && (parseInt(it.episode || 0, 10) || 0) === pgE;
        if (matchKey || matchTmdb) {
          consider(it.pos || it.position_sec, it.dur || it.duration_sec, (it.updated_at || 0) * 1000);
        }
      }
    }
  } catch(e) {}
  return bestSec;
}
function kopSaveResumePos(sec) {
  if (!kopResumeKey || sec < 15) return;
  try {
    var m = kopGetResumeMap();
    m[kopResumeKey] = { sec: Math.floor(sec), dur: Math.floor(kopTvTotalDur || 0), ts: Date.now() };
    var keys = Object.keys(m);
    if (keys.length > 80) {
      keys.sort(function(a, b){ return ((m[a] && m[a].ts) || 0) - ((m[b] && m[b].ts) || 0); });
      delete m[keys[0]];
    }
    localStorage.setItem('kop_resume_times', JSON.stringify(m));
  } catch(e) {}
}

function kopTvGoEpisode(dir) {
  var pg = window.__KOP_PAGE__ || {};
  var url = dir === 'prev' ? (pg.prev_ep_url || pg.prevEpUrl) : (pg.next_ep_url || pg.nextEpUrl);
  var lbl = dir === 'prev' ? (pg.prev_ep_label || pg.prevEpLabel) : (pg.next_ep_label || pg.nextEpLabel);
  if (!url) return;
  kopTvClose(false);
  if (window.triggerSearchLoading) window.triggerSearchLoading(lbl || 'Episodio');
  window.location.href = url;
}

function kopOpenTvPlayer(rawUrl, title, extUrl, restoreState) {
  closeStreamModal();
  kopDestroyHls();
  kopStopAuxAudio();
  clearTimeout(kopTvSeekTimer);
  kopTvPendingSeek = null;
  kopNextEpPrefetched = false;
  kopTvTriedMkvFallback = false;
  kopTvProbeDone = false;
  kopTvSyncedGen = 0;
  window._kopRemuxHasSub = false;
  window._kopRestoreSubActive = false;
  window._kopRestoreAudioLock = false;
  window._kopAutoAudioApplied = false;
  window._kopSuppressAutoSub = true;
  if (window.kopMarkCurrentEpisodeWatched) window.kopMarkCurrentEpisodeWatched();
  var rawFallbackKey = String(title || rawUrl || '').trim().toLowerCase().slice(0, 120);
  kopResumeKey = kopGetCanonicalResumeKey(title, rawUrl);
  var savedResume = kopLookupCrossTorrentResume(kopResumeKey, rawFallbackKey);
  var rs = (restoreState && typeof restoreState === 'object') ? restoreState : null;
  kopTvRawUrl = rawUrl;
  kopTvExtUrl = extUrl || rawUrl || '';
  kopTvHdrType = '';
  kopTvHdrDismissed = false;
  var hdrPill = document.getElementById('kop-hdr-pill');
  if (hdrPill) hdrPill.classList.remove('show');
  var titleStr = String(title || '');
  if (/(?:^|[\s.\-_\[\(])(dv|dovi)(?:$|[\s.\-_\]\)])|dolby[\s.\-_]*vision/i.test(titleStr)) kopTvHdrType = 'DV';
  else if (/hdr10\+|hdr10plus/i.test(titleStr)) kopTvHdrType = 'HDR10+';
  else if (/(?:^|[\s.\-_\[\(])(hdr10|hdr|hlg)(?:$|[\s.\-_\]\)])/i.test(titleStr)) kopTvHdrType = 'HDR';
  window.kopTvHdrType = kopTvHdrType;

  kopTvAudio = (rs && typeof rs.audio_idx === 'number' && rs.audio_idx >= 0) ? rs.audio_idx : 0;
  if (rs && typeof rs.audio_idx === 'number' && rs.audio_idx > 0) window._kopRestoreAudioLock = true;
  var rsPos = (rs && typeof rs.position_sec === 'number' && rs.position_sec > 5) ? Math.floor(rs.position_sec) : 0;
  kopTvOffset = rsPos > 0 ? rsPos : (savedResume > 15 ? savedResume : 0);
  kopTvTotalDur = (rs && rs.duration_sec > 0) ? Math.floor(rs.duration_sec) : 0;
  kopTvTracks = [];
  kopTvAudioCount = 1;
  kopTvVcodec = '';
  kopTvFormatName = '';
  kopTvDirectCompat = true;
  window.kopMkvSubs = [];
  window.kopActiveSubMode = 'none';
  window.kopActiveMkvIdx = -1;
  window.kopActiveExtUrl = '';
  window.kopSubCues = [];

  kopLastSavedSec = -1;
  var vEl = document.getElementById('kop-tv-video');
  var rsRate = (rs && rs.playback_rate && rs.playback_rate >= 0.5 && rs.playback_rate <= 2.5) ? rs.playback_rate : 1.0;
  if (vEl) {
    vEl.playbackRate = rsRate;
    vEl.classList.remove('kop-bright-adj');
    vEl.style.removeProperty('--kop-vid-bright');
  }
  var spBtn = document.getElementById('kop-tv-speed-btn');
  if (spBtn) spBtn.textContent = '⏩ ' + rsRate + 'x';
  var sbDefaultBtn = document.getElementById('kop-tv-sub-btn');
  if (sbDefaultBtn) sbDefaultBtn.textContent = '💬 Sub: OFF';

  if (rs) {
    if (typeof window.kopSetSubDelay === 'function') window.kopSetSubDelay(rs.sub_delay || 0);
    if (typeof window.kopSetSubStyle === 'function') window.kopSetSubStyle(rs.sub_style_idx || 0);
    if (rs.sub_mode === 'ext' && rs.sub_ext_url && typeof window.kopActivateExtSub === 'function') {
      window._kopRestoreSubActive = true;
      window._kopSuppressAutoSub = false;
      window.kopActivateExtSub(rs.sub_ext_url);
    } else if (rs.sub_mode === 'mkv' && typeof rs.sub_mkv_idx === 'number' && rs.sub_mkv_idx >= 0) {
      window._kopRestoreSubActive = true;
      window._kopSuppressAutoSub = false;
      window.kopActiveSubMode = 'mkv';
      window.kopActiveMkvIdx = rs.sub_mkv_idx;
      var sbBtn = document.getElementById('kop-tv-sub-btn');
      if (sbBtn) sbBtn.textContent = '💬 Sub #' + (rs.sub_mkv_idx + 1);
    } else if (rs.sub_mode === 'none') {
      window._kopSuppressAutoSub = true;
      var sbOff = document.getElementById('kop-tv-sub-btn');
      if (sbOff) sbOff.textContent = '💬 Sub: OFF';
    }
  }

  if (kopTvOffset > 0 && !rs) {
    kopTvToast('⏪ Reanudando en ' + kopFmtTime(kopTvOffset), 2800);
  }
  var isHls = kopIsHlsUrl(rawUrl);
  var isLocalP2p = (/:\d{4,5}\//.test(rawUrl) && rawUrl.indexOf(':5000/') === -1);
  kopTvRemux = (rs && (rs.remux_mode === 0 || rs.remux_mode === 1))
    ? (rs.remux_mode === 1)
    : (isHls ? false : (!(/\.mp4($|\?)/i.test(rawUrl)) || isLocalP2p));
  var m = document.getElementById('kop-tv-modal'), t = document.getElementById('kop-tv-title');
  if (t) t.textContent = title || 'The Kop Cinema';
  if (m) m.style.display = 'flex';
  if (kopTvHdrType) window.kopShowHdrPill(kopTvHdrType);
  if (typeof window.kopFxRefresh === 'function') window.kopFxRefresh(true);
  var apk = document.getElementById('kop-aud-picker'); if (apk) apk.classList.remove('open');
  var spk = document.getElementById('kop-sub-picker'); if (spk) spk.classList.remove('open');
  var pg = window.__KOP_PAGE__ || {};
  var pBtn = document.getElementById('kop-tv-prev-ep-btn');
  var nBtn = document.getElementById('kop-tv-next-ep-btn');
  if (pBtn) pBtn.style.display = (pg.prev_ep_url || pg.prevEpUrl) ? 'inline-flex' : 'none';
  if (nBtn) nBtn.style.display = (pg.next_ep_url || pg.nextEpUrl) ? 'inline-flex' : 'none';
  if (!kopTvHistoryPushed) {
    try { history.pushState({kopPlayerOpen: true}, ''); kopTvHistoryPushed = true; } catch(e){}
  }
  var dl = document.getElementById('kop-tv-dur-lbl'), cl = document.getElementById('kop-tv-cur-lbl'), slInit = document.getElementById('kop-tv-slider');
  if (dl) dl.textContent = kopTvTotalDur > 0 ? kopFmtTime(kopTvTotalDur) : 'Cargando...';
  if (cl) cl.textContent = kopFmtTime(kopTvOffset);
  if (slInit) {
    if (kopTvTotalDur > 0) slInit.max = kopTvTotalDur;
    slInit.value = kopTvOffset;
    window.kopUpdateSliderFill(kopTvOffset, kopTvTotalDur > 0 ? kopTvTotalDur : (parseFloat(slInit.max) || 7200));
  }
  kopUpdateAudBtn();
  kopTvBindVideoEvents();
  kopTvSetLoading(true, rs ? ('Reanudando en ' + kopFmtTime(kopTvOffset) + '...') : (isHls ? 'Cargando stream HLS...' : 'Analizando pistas y cargando...'));

  var openSeq = ++kopTvLoadSeq;
  var started = false;
  var launchOnce = function() {
    if (started || openSeq !== kopTvLoadSeq) return;
    started = true;
    kopTvReloadVideo();
  };

  if (isHls && !kopTvRemux) {
    kopTvProbeDone = true;
    launchOnce();
    return;
  }

  var probeTimer = setTimeout(launchOnce, 2200);
  fetch('/tv_probe?sid=' + encodeURIComponent(KOP_TV_SID) + '&u=' + encodeURIComponent(rawUrl))
    .then(function(r){ return r.json(); })
    .then(function(d){
      clearTimeout(probeTimer);
      kopTvProbeDone = true;
      if (openSeq !== kopTvLoadSeq) return;
      var prevAudio = kopTvAudio;
      var v = document.getElementById('kop-tv-video');
      var canAutoSwitch = !window._kopRestoreAudioLock && (!started || !v || (v.currentTime || 0) < 20);
      window.kopApplyProbeData(d, canAutoSwitch);
      if (canAutoSwitch && d && Array.isArray(d.tracks) && d.tracks.length > 0) {
        window._kopAutoAudioApplied = true;
      }
      if (!started) {
        // Auto-promote to zero-CPU Direct mode when container+vcodec+selected track 0 are 100% browser-native
        var forcedRemux = !!(rs && rs.remux_mode === 1);
        var tr0 = (kopTvTracks && kopTvTracks[0]) ? kopTvTracks[0] : null;
        if (kopTvRemux && !forcedRemux && !isLocalP2p && d && d.direct_compat === true && kopTvAudio === 0 && tr0 && tr0.native_ok === true) {
          kopTvRemux = false;
        }
        launchOnce();
      } else if (canAutoSwitch && kopTvAudio !== prevAudio) {
        var audLbl = (kopTvTracks[kopTvAudio] && kopTvTracks[kopTvAudio].lang) || 'Audio preferido';
        if (kopTvRemux) {
          kopTvReloadVideo('Cambiando a ' + audLbl + '...');
        } else {
          kopTvToast('🔊 Audio: ' + audLbl, 2200);
          kopSyncAuxAudio(true);
        }
      }
    })
    .catch(function(){
      clearTimeout(probeTimer);
      launchOnce();
    });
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
    v.muted = !kopTvRemux && kopNeedsAuxAudioInDirect();
    v.volume = 1.0;
    if (kopTvRemux) {
      kopFetchRemuxSync();
    } else if (v.duration && isFinite(v.duration) && v.duration > 30) {
      kopTvTotalDur = Math.floor(v.duration);
      var sl = document.getElementById('kop-tv-slider'), dl = document.getElementById('kop-tv-dur-lbl');
      if (sl) { sl.max = kopTvTotalDur; window.kopUpdateSliderFill(parseFloat(sl.value) || kopTvOffset, kopTvTotalDur); }
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
    }
  });
  v.addEventListener('canplay', function() {
    if (!kopDirectSyncLock) kopTvSetLoading(false);
  });
  v.addEventListener('playing', function() {
    if (!kopDirectSyncLock) kopTvSetLoading(false);
    var pb = document.getElementById('kop-tv-play-btn');
    if (pb) pb.textContent = '⏸️ Pausa';
    if (kopTvRemux) {
      kopFetchRemuxSync();
    } else if (kopNeedsAuxAudioInDirect() && !kopDirectSyncLock) {
      kopSyncAuxAudio(false);
    }
  });
  v.addEventListener('play', function() {
    if (!kopTvRemux && kopNeedsAuxAudioInDirect() && !kopDirectSyncLock) {
      kopSyncAuxAudio(false);
    }
  });
  v.addEventListener('pause', function() {
    if (!kopDirectSyncLock && kopDirectAuxAudio) {
      try { kopDirectAuxAudio.pause(); } catch(e){}
    }
    if (typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  });
  v.addEventListener('seeking', function() {
    kopDirectSeeking = true;
    if (!kopDirectSyncLock) kopTvSetLoading(true, 'Saltando...');
    if (kopDirectAuxAudio && !kopDirectSyncLock) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });
  v.addEventListener('seeked', function() {
    kopDirectSeeking = false;
    if (!kopDirectSyncLock) kopTvSetLoading(false);
    if (!kopTvRemux) {
      var curPos = v.currentTime || 0;
      if (kopNeedsAuxAudioInDirect() && !kopDirectSyncLock) {
        setTimeout(function() {
          if (!kopDirectSeeking && !kopDirectSyncLock) kopSyncAuxAudio(true, v.currentTime || curPos);
        }, 120);
      }
      if (window.kopActiveSubMode === 'mkv' && typeof window.kopActiveMkvIdx === 'number' && window.kopActiveMkvIdx >= 0) {
        if (Math.abs(curPos - (window.kopLiveSubSs || 0)) > 8 || curPos < (window.kopLiveSubSs || 0)) {
          if (typeof window.kopActivateMkvSub === 'function') window.kopActivateMkvSub(window.kopActiveMkvIdx, curPos);
        }
      }
    }
  });
  v.addEventListener('waiting', function() {
    if (v.getAttribute('src')) kopTvSetLoading(true, 'Cargando buffer...');
    if (kopDirectAuxAudio && !kopDirectSyncLock) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });
  v.addEventListener('error', function() {
    if (!v.getAttribute('src')) return;
    var m = document.getElementById('kop-tv-modal');
    if (!m || m.style.display === 'none') return;
    if (!kopTvRemux) {
      kopTvToast('⚠️ Este archivo no se puede reproducir en Directo — cambiando a FFmpeg...', 3200);
      kopTvRemux = true;
      kopTvReloadVideo('Cambiando a FFmpeg...');
    } else if (!kopTvTriedMkvFallback) {
      kopTvTriedMkvFallback = true;
      var uaStr = navigator.userAgent || '';
      var prefersMkv = /Chrome|Chromium|Edg|SamsungBrowser/i.test(uaStr) && !/iPhone|iPad|iPod|CriOS|Firefox/i.test(uaStr);
      kopTvToast('🔄 Reintentando stream en formato alternativo...', 2400);
      kopTvReloadVideo('Reintentando...', prefersMkv ? 'mp4' : 'mkv');
    } else {
      kopTvSetLoading(false);
      kopTvToast('⚠️ Error cargando video. Prueba otro enlace o abrir en VLC/Just.', 3800);
    }
  });
  window.kopSyncHudClock = function() {
    var vid = document.getElementById('kop-tv-video');
    if (!vid || kopTvDragging || kopTvPendingSeek !== null) return;
    var realPos = kopTvRemux ? (kopTvOffset + (vid.currentTime || 0)) : (vid.currentTime || 0);
    var secNow = Math.floor(realPos);
    var cl = document.getElementById('kop-tv-cur-lbl'), sl = document.getElementById('kop-tv-slider');
    if (cl) cl.textContent = kopFmtTime(realPos);
    if (sl && kopTvTotalDur > 0) {
      var clampedPos = Math.min(kopTvTotalDur, secNow);
      if (Number(sl.value) !== clampedPos) {
        sl.value = clampedPos;
        window.kopUpdateSliderFill(clampedPos, kopTvTotalDur);
      }
    }
  };
  v.addEventListener('timeupdate', function() {
    if (!v.paused && v.currentTime > 0.1 && !kopDirectSyncLock) kopTvSetLoading(false);
    if (kopTvDragging || kopTvPendingSeek !== null) return;
    var realPos = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
    var secNow = Math.floor(realPos);
    if (!v.paused && secNow >= 5 && secNow !== kopLastSavedSec && secNow % 5 === 0) {
      kopLastSavedSec = secNow;
      kopSaveResumePos(realPos);
      if (typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(false);
    }
    var mModal = document.getElementById('kop-tv-modal');
    if (!mModal || !mModal.classList.contains('kop-fs-idle')) {
      var cl = document.getElementById('kop-tv-cur-lbl'), sl = document.getElementById('kop-tv-slider');
      if (cl) cl.textContent = kopFmtTime(realPos);
      if (sl && kopTvTotalDur > 0) {
        var clampedPos = Math.min(kopTvTotalDur, secNow);
        if (Number(sl.value) !== clampedPos) {
          sl.value = clampedPos;
          window.kopUpdateSliderFill(clampedPos, kopTvTotalDur);
        }
      }
    }

    if (!kopNextEpPrefetched && kopTvTotalDur > 120 && (realPos / kopTvTotalDur) >= 0.85) {
      var pg = window.__KOP_PAGE__ || {};
      var nextUrl = pg.next_ep_url || pg.nextEpUrl || '';
      if (nextUrl) {
        kopNextEpPrefetched = true;
        var apiPrefetch = nextUrl.replace(/^\/\?/, '/api/search?');
        fetch(apiPrefetch, { headers: { 'X-Kop-Prefetch': '1' } }).catch(function(){});
      }
    }

    // Precision Direct-mode aux audio drift correction (smooth micro-rate catch-up, zero restarts)
    var now = Date.now();
    if (!kopTvRemux && !kopDirectSeeking && !kopDirectSyncLock && kopDirectAuxAudio && !v.paused && !kopDirectAuxAudio.paused && (now - kopLastSyncCheck > 1200) && kopNeedsAuxAudioInDirect()) {
      kopLastSyncCheck = now;
      var aPos = kopDirectAudioStartSs + (kopDirectAuxAudio.currentTime || 0);
      var drift = (v.currentTime || 0) - aPos;
      var baseRate = v.playbackRate || 1.0;
      if (Math.abs(drift) > 1.35) {
        try { v.currentTime = aPos; } catch(e){}
        kopDirectAuxAudio.playbackRate = baseRate;
      } else if (Math.abs(drift) > 0.22) {
        kopDirectAuxAudio.playbackRate = +(baseRate * (drift > 0 ? 1.015 : 0.985)).toFixed(3);
      } else {
        if (kopDirectAuxAudio.playbackRate !== baseRate) kopDirectAuxAudio.playbackRate = baseRate;
      }
    }
  });
}

function kopTvSliderInput(val) {
  kopTvDragging = true;
  var cl = document.getElementById('kop-tv-cur-lbl');
  if (cl) cl.textContent = kopFmtTime(val);
  window.kopUpdateSliderFill(parseFloat(val) || 0, kopTvTotalDur > 0 ? kopTvTotalDur : undefined);
}

function kopTvSliderCommit(val) {
  kopTvDragging = false;
  clearTimeout(kopTvSeekTimer);
  kopTvPendingSeek = null;
  var target = Math.max(0, parseInt(val || 0, 10));
  window.kopUpdateSliderFill(target, kopTvTotalDur > 0 ? kopTvTotalDur : undefined);
  var v = document.getElementById('kop-tv-video');
  if (!kopTvRemux && v) {
    kopTvOffset = target;
    try { v.currentTime = target; } catch(e){}
  } else {
    kopTvOffset = target;
    kopTvReloadVideo('Saltando a ' + kopFmtTime(target) + '...');
  }
}

function kopTvReloadVideo(loadingMsg, forceFmt) {
  var v = document.getElementById('kop-tv-video'), mb = document.getElementById('kop-tv-mode-btn');
  if (!v) return;
  var mySeq = ++kopTvLoadSeq;
  kopStopAuxAudio();
  if (!forceFmt) kopTvTriedMkvFallback = false;
  if (mb) mb.textContent = kopTvRemux ? '🔧 FFmpeg (AAC)' : '⚡ Directo';
  kopUpdateAudBtn();
  kopTvSetLoading(true, loadingMsg || (kopTvRemux ? ('Cargando en ' + kopFmtTime(kopTvOffset) + '...') : (kopIsHlsUrl(kopTvRawUrl) ? 'Cargando stream HLS...' : 'Cargando modo Directo...')));

  kopDestroyHls();
  v.pause();
  v.removeAttribute('src');
  v.load();

  var subParam = '';
  window._kopRemuxHasSub = false;
  if (kopTvRemux && window.kopActiveSubMode === 'mkv' && typeof window.kopActiveMkvIdx === 'number' && window.kopActiveMkvIdx >= 0) {
    var activeSubObj = (window.kopMkvSubs || []).find(function(x){ return x.idx === window.kopActiveMkvIdx; });
    if (!activeSubObj || !activeSubObj.is_image) {
      subParam = '&s=' + window.kopActiveMkvIdx;
      window._kopRemuxHasSub = true;
      window.kopSubCues = [];
      window.kopLiveSubSs = Math.floor(kopTvOffset);
      window.kopSubAbs = true;
    }
  }

  var fmtParam = forceFmt ? ('&fmt=' + encodeURIComponent(forceFmt)) : '';
  var src = kopTvRemux
    ? ('/tv_remux?sid=' + encodeURIComponent(KOP_TV_SID) + '&u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + subParam + fmtParam + '&ss=' + Math.floor(kopTvOffset) + '&t=' + Date.now())
    : kopBuildDirectUrl(kopTvRawUrl);

  v.innerHTML = '';
  v.controls = false;
  v.removeAttribute('controls');

  setTimeout(function() {
    if (mySeq !== kopTvLoadSeq) return;
    if (!kopTvRemux && kopIsHlsUrl(kopTvRawUrl)) {
      var hlsTargetTime = kopTvOffset;
      v.muted = false;
      v.volume = 1.0;
      kopEnsureHlsLib(function(libOk) {
        if (mySeq !== kopTvLoadSeq) return;
        if (libOk && window.Hls && window.Hls.isSupported()) {
          kopDestroyHls();
          var hls = new window.Hls({
            enableWorker: true,
            lowLatencyMode: false,
            backBufferLength: 60,
            maxBufferLength: 35,
            maxMaxBufferLength: 90,
            startPosition: hlsTargetTime > 0 ? hlsTargetTime : -1
          });
          kopHlsInst = hls;
          var netRetries = 0, medRetries = 0;
          hls.on(window.Hls.Events.MANIFEST_PARSED, function() {
            if (mySeq !== kopTvLoadSeq) return;
            kopSyncHlsAudioTracks(hls);
            if (hlsTargetTime > 0 && Math.abs((v.currentTime || 0) - hlsTargetTime) > 3) {
              try { v.currentTime = hlsTargetTime; } catch(e){}
            }
            kopTvSetLoading(false);
            var p = v.play();
            if (p && p.catch) p.catch(function(){});
          });
          hls.on(window.Hls.Events.AUDIO_TRACKS_UPDATED, function() {
            if (mySeq !== kopTvLoadSeq) return;
            kopSyncHlsAudioTracks(hls);
          });
          hls.on(window.Hls.Events.ERROR, function(ev, data) {
            if (mySeq !== kopTvLoadSeq || !data || !data.fatal) return;
            if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR && netRetries < 2) {
              netRetries++;
              try { hls.startLoad(); return; } catch(e){}
            }
            if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && medRetries < 2) {
              medRetries++;
              try { hls.recoverMediaError(); return; } catch(e){}
            }
            kopDestroyHls();
            kopTvRemux = true;
            kopTvReloadVideo('HLS no disponible en directo, usando FFmpeg...');
          });
          hls.loadSource(kopTvRawUrl);
          hls.attachMedia(v);
          return;
        }
        if (v.canPlayType('application/vnd.apple.mpegurl')) {
          v.src = kopTvRawUrl;
          v.load();
          if (hlsTargetTime > 0) {
            var setPos = function() {
              v.removeEventListener('loadedmetadata', setPos);
              try { v.currentTime = hlsTargetTime; } catch(e){}
            };
            v.addEventListener('loadedmetadata', setPos);
          }
          var pNat = v.play();
          if (pNat && pNat.catch) pNat.catch(function(){});
          return;
        }
        kopTvRemux = true;
        kopTvReloadVideo('Cargando HLS con FFmpeg...');
      });
      return;
    }

    var needsAux = !kopTvRemux && kopNeedsAuxAudioInDirect();
    v.muted = needsAux;
    v.volume = 1.0;
    if (!kopTvRemux) {
      var targetTime = kopTvOffset;
      var restored = false;
      var restorePos = function() {
        if (restored || mySeq !== kopTvLoadSeq) return;
        restored = true;
        v.removeEventListener('loadedmetadata', restorePos);
        v.removeEventListener('canplay', restorePos);
        if (targetTime > 0) {
          try {
            if (v.duration && isFinite(v.duration) && targetTime >= v.duration - 2) {
              targetTime = Math.max(0, v.duration - 5);
            }
            v.currentTime = targetTime;
          } catch(e){}
        }
        if (needsAux) {
          kopSyncAuxAudio(true, targetTime);
        }
        if (window.kopActiveSubMode === 'mkv' && typeof window.kopActiveMkvIdx === 'number' && window.kopActiveMkvIdx >= 0 && typeof window.kopActivateMkvSub === 'function') {
          window.kopActivateMkvSub(window.kopActiveMkvIdx, targetTime);
        }
      };
      v.addEventListener('loadedmetadata', restorePos);
      v.addEventListener('canplay', restorePos);
    }
    v.src = src;
    v.load();
    if (!needsAux) {
      var p = v.play();
      if (p && p.catch) p.catch(function(){});
    }
  }, 40);
}

function kopTvToggleMode() {
  clearTimeout(kopTvSeekTimer);
  kopTvPendingSeek = null;
  var v = document.getElementById('kop-tv-video');
  if (v) {
    var cur = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
    if (cur > 0) kopTvOffset = Math.floor(cur);
  }
  kopTvRemux = !kopTvRemux;
  if (typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  kopLog('player_toggle_mode', {new_mode: kopTvRemux ? 'ffmpeg' : 'direct', at_sec: kopTvOffset});
  if (!kopTvRemux) {
    fetch('/tv_stop?sid=' + encodeURIComponent(KOP_TV_SID), { method: 'POST' })
      .catch(function(){})
      .finally(function(){ kopTvReloadVideo(kopIsHlsUrl(kopTvRawUrl) ? 'Cambiando a HLS Directo...' : 'Cambiando a modo Directo...'); });
  } else {
    kopTvReloadVideo('Cambiando a FFmpeg (AAC)...');
  }
}

window.kopForceAudioProbe = function() {
  if (!kopTvRawUrl) return;
  if (!kopTvRemux && kopHlsInst && kopHlsInst.audioTracks && kopHlsInst.audioTracks.length) {
    kopSyncHlsAudioTracks(kopHlsInst);
    window.kopRenderAudioPicker();
    return;
  }
  var pk = document.getElementById('kop-aud-picker');
  if (pk) pk.innerHTML = '<div style="padding:14px;text-align:center;color:#fde68a;font-size:0.8rem;">⏳ Escaneando todas las pistas del archivo...</div>';
  fetch('/tv_probe?force=1&sid=' + encodeURIComponent(KOP_TV_SID) + '&u=' + encodeURIComponent(kopTvRawUrl))
    .then(function(r){ return r.json(); })
    .then(function(d){
      window.kopApplyProbeData(d, false);
      window.kopRenderAudioPicker();
    })
    .catch(function(){
      window.kopRenderAudioPicker();
    });
};

window.kopSelectAudioTrack = function(idx) {
  var pk = document.getElementById('kop-aud-picker');
  if (pk) pk.classList.remove('open');
  var v = document.getElementById('kop-tv-video');
  if (v) {
    var curPos = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0);
    if (curPos > 0) kopTvOffset = curPos;
  }
  kopTvAudio = Math.max(0, parseInt(idx || 0, 10));
  window._kopRestoreAudioLock = true;
  kopUpdateAudBtn();
  if (typeof window.kopSavePlaybackState === 'function') window.kopSavePlaybackState(true);
  var trackName = (kopTvTracks && kopTvTracks[kopTvAudio]) ? kopTvTracks[kopTvAudio].lang : ('Pista ' + (kopTvAudio + 1));
  kopTvToast('🔊 Audio: ' + trackName, 2400);
  if (!kopTvRemux && kopHlsInst && kopHlsInst.audioTracks && kopTvAudio < kopHlsInst.audioTracks.length) {
    try { kopHlsInst.audioTrack = kopTvAudio; } catch(e){}
    return;
  }
  if (!kopTvRemux) {
    kopSyncAuxAudio(true);
    return;
  }
  kopTvReloadVideo('Cambiando audio: ' + trackName + '...');
};

window.kopRenderAudioPicker = function() {
  var pk = document.getElementById('kop-aud-picker');
  if (!pk) return;
  var m = document.getElementById('kop-tv-modal');
  if (m && pk.parentElement !== m) m.appendChild(pk);
  var h = '<div style="font-size:0.8rem;font-weight:800;color:#fde68a;margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;"><span>🔊 Pistas de Audio (' + (kopTvTracks.length || kopTvAudioCount || 1) + ')</span><span onclick="event.stopPropagation();document.getElementById(\'kop-aud-picker\').classList.remove(\'open\')" style="cursor:pointer;padding:2px 7px;">✕</span></div>';
  if (kopTvTracks && kopTvTracks.length) {
    kopTvTracks.forEach(function(tr) {
      var act = (kopTvAudio === tr.idx) ? ' active' : '';
      var escLbl = String(tr.lang || ('Audio ' + (tr.idx + 1))).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
      h += '<div class="kop-sp-item' + act + '" onclick="event.stopPropagation();window.kopSelectAudioTrack(' + tr.idx + ')"><span>' + (kopTvAudio === tr.idx ? '✓ ' : '') + escLbl + '</span><span class="kop-sp-badge">#' + (tr.idx + 1) + '</span></div>';
    });
  } else {
    h += '<div class="kop-sp-item active" onclick="event.stopPropagation();window.kopSelectAudioTrack(0)"><span>Audio #1 (Detectando pistas...)</span><span class="kop-sp-badge">#1</span></div>';
  }
  h += '<div class="kop-sp-item" onclick="event.stopPropagation();window.kopForceAudioProbe()" style="border-style:dashed;color:#fde68a;"><span>🔄 Re-escanear todas las pistas del torrent</span><span>Probar</span></div>';
  pk.innerHTML = h;
};

function kopTvCycleAudio(ev) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  var spk = document.getElementById('kop-sub-picker');
  if (spk) spk.classList.remove('open');
  var st = document.getElementById('kop-sub-tools');
  if (st) st.classList.remove('open');
  var cfgb = document.getElementById('kop-tv-cfg-sub-btn');
  if (cfgb) cfgb.classList.remove('active');
  var pk = document.getElementById('kop-aud-picker');
  if (!pk) return;
  if (pk.classList.contains('open')) {
    pk.classList.remove('open');
    return;
  }
  window.kopRenderAudioPicker();
  pk.classList.add('open');
  fetch('/tv_live_state?sid=' + encodeURIComponent(KOP_TV_SID))
    .then(function(r){ return r.json(); })
    .then(function(d){
      window.kopApplyProbeData(d, false);
      if (!kopTvTracks.length) window.kopForceAudioProbe();
      else window.kopRenderAudioPicker();
    })
    .catch(function(){});
}

function kopTvSeek(sec) {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  if (!kopTvRemux) {
    var curDirect = Math.floor(v.currentTime || 0);
    var nextPos = Math.max(0, curDirect + sec);
    if (kopTvTotalDur > 0) nextPos = Math.min(kopTvTotalDur - 1, nextPos);
    kopTvOffset = nextPos;
    var slDir = document.getElementById('kop-tv-slider');
    if (slDir && kopTvTotalDur > 0) { slDir.value = nextPos; window.kopUpdateSliderFill(nextPos, kopTvTotalDur); }
    kopLog('player_seek_btn', {delta: sec, target_sec: nextPos, mode: 'direct'});
    try { v.currentTime = nextPos; } catch(e){}
  } else {
    var basePos = (kopTvPendingSeek !== null) ? kopTvPendingSeek : (kopTvOffset + Math.floor(v.currentTime || 0));
    var nextTarget = Math.max(0, basePos + sec);
    if (kopTvTotalDur > 0) nextTarget = Math.min(kopTvTotalDur - 1, nextTarget);
    kopTvPendingSeek = nextTarget;
    var cl = document.getElementById('kop-tv-cur-lbl'), sl = document.getElementById('kop-tv-slider');
    if (cl) cl.textContent = kopFmtTime(nextTarget);
    if (sl && kopTvTotalDur > 0) { sl.value = nextTarget; window.kopUpdateSliderFill(nextTarget, kopTvTotalDur); }
    kopTvSetLoading(true, 'Saltando a ' + kopFmtTime(nextTarget) + '...');
    clearTimeout(kopTvSeekTimer);
    kopTvSeekTimer = setTimeout(function() {
      var finalPos = kopTvPendingSeek;
      kopTvPendingSeek = null;
      if (finalPos === null) return;
      kopTvOffset = finalPos;
      kopLog('player_seek_btn', {delta: sec, target_sec: kopTvOffset, mode: 'ffmpeg'});
      kopTvReloadVideo('Saltando a ' + kopFmtTime(kopTvOffset) + '...');
    }, 380);
  }
}

var kopTvSubIdx = 0;
function kopTvCycleSub() {
  var apk = document.getElementById('kop-aud-picker'); if (apk) apk.classList.remove('open');
  var st = document.getElementById('kop-sub-tools'); if (st) st.classList.remove('open');
  var cfgb = document.getElementById('kop-tv-cfg-sub-btn'); if (cfgb) cfgb.classList.remove('active');
  var pk = document.getElementById('kop-sub-picker');
  if (pk && window.kopRenderSubPicker) {
    pk.classList.toggle('open');
    if (pk.classList.contains('open')) window.kopRenderSubPicker();
    return;
  }
}

function kopTvPiP() { var v = document.getElementById('kop-tv-video'); if (v && v.requestPictureInPicture) v.requestPictureInPicture().catch(function(){}); }
function kopTvFull() { var m = document.getElementById('kop-tv-modal'); if (!m) return; if (document.fullscreenElement || document.webkitFullscreenElement) { if (document.exitFullscreen) document.exitFullscreen(); else if (document.webkitExitFullscreen) document.webkitExitFullscreen(); } else { if (m.requestFullscreen) m.requestFullscreen(); else if (m.webkitRequestFullscreen) m.webkitRequestFullscreen(); } }

function kopTvClose(fromPop) {
  var vClose = document.getElementById('kop-tv-video');
  if (vClose) {
    var closePos = kopTvRemux ? (kopTvOffset + (vClose.currentTime || 0)) : (vClose.currentTime || 0);
    if (closePos >= 15) kopSaveResumePos(closePos);
  }
  if (typeof window.kopSavePlaybackState === 'function') {
    try { window.kopSavePlaybackState(true); } catch(e){}
  }
  kopLog('player_close', {from_back_btn: !!fromPop});
  clearTimeout(kopTvSeekTimer);
  kopTvPendingSeek = null;
  kopTvLoadSeq++;
  kopTvSetLoading(false);
  kopDestroyHls();
  kopStopAuxAudio();
  if (typeof window.kopFxStop === 'function') { try { window.kopFxStop(); } catch(e){} }
  var hdrPill = document.getElementById('kop-hdr-pill'); if (hdrPill) hdrPill.classList.remove('show');
  var apk = document.getElementById('kop-aud-picker'); if (apk) apk.classList.remove('open');
  var spk = document.getElementById('kop-sub-picker'); if (spk) spk.classList.remove('open');
  var st = document.getElementById('kop-sub-tools'); if (st) st.classList.remove('open');
  var cfgb = document.getElementById('kop-tv-cfg-sub-btn'); if (cfgb) cfgb.classList.remove('active');
  if (typeof window.kopExpandFromMini === 'function') { try { window.kopExpandFromMini(); } catch(e){} }
  fetch('/tv_stop?sid=' + encodeURIComponent(KOP_TV_SID), { method: 'POST', keepalive: true }).catch(function(){});
  var v = document.getElementById('kop-tv-video');
  if (v) { v.pause(); v.removeAttribute('src'); v.load(); }
  var m = document.getElementById('kop-tv-modal');
  if (m) { m.classList.remove('kop-locked'); m.style.display = 'none'; }
  if (typeof window.kopLoadContinueHome === 'function') {
    setTimeout(function(){ window.kopLoadContinueHome(true); }, 350);
  }
  if (!fromPop && kopTvHistoryPushed) {
    kopTvHistoryPushed = false;
    try { history.back(); } catch(e){}
  }
}

window.kopBuildPlayerIntent = function(player, rawUrl, title, posSec) {
  if (!rawUrl) return '';
  var fullUrl = rawUrl;
  if (!/^https?:\/\//i.test(fullUrl)) {
    try { fullUrl = new URL(fullUrl, location.origin).href; } catch(e) {}
  }
  var isHttps = /^https:\/\//i.test(fullUrl);
  var scheme = isHttps ? 'https' : 'http';
  var urlNoScheme = fullUrl.replace(/^https?:\/\//i, '');
  var safeTitle = encodeURIComponent(String(title || 'The Kop Cinema').trim().slice(0, 140));
  var low = fullUrl.toLowerCase();
  var exactMime = /\.mp4($|\?)/i.test(low) ? 'video/mp4' : (/\.m3u8($|\?)/i.test(low) ? 'application/x-mpegURL' : (/\.webm($|\?)/i.test(low) ? 'video/webm' : 'video/x-matroska'));
  var sb = (typeof window.kopGetSubIntent === 'function') ? window.kopGetSubIntent() : '';
  var posMs = (posSec && posSec > 5) ? Math.floor(posSec * 1000) : 0;

  if (player === 'mpv') {
    var mpvPos = posMs > 0 ? ('i.position=' + posMs + ';') : '';
    return 'intent://' + urlNoScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';' + mpvPos + 'package=is.xyz.mpv;end';
  }
  if (player === 'just') {
    var justPos = posMs > 0 ? ('i.position=' + posMs + ';') : '';
    return 'intent://' + urlNoScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';S.mime_type=' + exactMime + ';' + justPos + sb + 'package=com.brouken.player;end';
  }
  if (player === 'vlc') {
    var vlcPos = posMs > 0 ? ('l.position=' + posMs + ';') : '';
    return 'intent://' + urlNoScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';i.network-caching=6000;' + vlcPos + sb + 'package=org.videolan.vlc;end';
  }
  if (player === 'mx') {
    var mxPos = posMs > 0 ? ('i.position=' + posMs + ';') : '';
    return 'intent://' + urlNoScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';' + mxPos + sb + 'package=com.mxtech.videoplayer.ad;end';
  }
  return fullUrl;
};

window.kopTvOpenExternal = function(player) {
  var targetUrl = kopTvExtUrl || kopTvRawUrl;
  if (!targetUrl) { kopTvToast('Sin enlace activo para abrir', 2200); return; }
  var v = document.getElementById('kop-tv-video');
  var curSec = 0;
  if (v) {
    curSec = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
  }
  if (curSec > 10) kopSaveResumePos(curSec);
  var title = (document.getElementById('kop-tv-title') && document.getElementById('kop-tv-title').textContent) || 'The Kop Cinema';
  var labels = { mpv: 'MPV', just: 'Just Player', vlc: 'VLC', mx: 'MX Player' };
  kopTvToast('📲 Abriendo en ' + (labels[player] || player) + (curSec > 10 ? (' (' + kopFmtTime(curSec) + ')') : '') + '...', 2400);
  var it = window.kopBuildPlayerIntent(player, targetUrl, title, curSec);
  kopTvClose(false);
  setTimeout(function() {
    try { window.location.href = it; } catch(e) { window.location.href = targetUrl; }
  }, 120);
};

window.kopSendToSamsungTv = async function(rawUrl, title, opts) {
  opts = opts || {};
  const st = document.getElementById('stream-modal-status');
  const setMsg = (msg, col) => {
    if (st && document.getElementById('stream-modal')?.style.display !== 'none') {
      st.textContent = msg;
      if (col) st.style.color = col;
    }
    const t = document.getElementById('toast');
    if (t) {
      t.innerText = msg;
      t.style.display = 'block';
      clearTimeout(window._kopTvCastToastTmr);
      window._kopTvCastToastTmr = setTimeout(() => { t.style.display = 'none'; }, 4200);
    }
  };
  if (!rawUrl) { setMsg('Sin enlace de video para enviar', '#f87171'); return; }
  setMsg('📺 Enviando a tu Samsung TV...', '#fde68a');
  try {
    const body = {
      url: rawUrl,
      title: title || 'The Kop Cinema',
      sub_url: opts.sub_url !== undefined ? opts.sub_url : (window.kopSelectedSubUrl || ''),
      offset: Math.max(0, Math.floor(opts.offset || 0)),
      audio_idx: typeof opts.audio_idx === 'number' ? opts.audio_idx : -1,
    };
    const r = await fetch('/api/tv/cast', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await r.json();
    if (!d || !d.ok) {
      setMsg('Error enviando a TV: ' + ((d && d.error) || 'intenta de nuevo'), '#f87171');
      return;
    }
    if (d.tv_connected) {
      setMsg('📺 ¡Enviado a tu Samsung TV! Reproduciendo...', '#10b981');
      setTimeout(() => { try { closeStreamModal(); } catch(e) {} }, 1100);
    } else {
      setMsg('📺 Listo en cola — abre ' + (d.tv_url || 'http://IP:5000/tv') + ' en tu Samsung TV', '#fde68a');
    }
  } catch (e) {
    setMsg('Error conectando con /api/tv/cast: ' + e.message, '#f87171');
  }
};

window.kopTvCastToSamsung = function() {
  var targetUrl = kopTvExtUrl || kopTvRawUrl;
  if (!targetUrl) { kopTvToast('Sin enlace activo para enviar a TV', 2200); return; }
  var v = document.getElementById('kop-tv-video');
  var curSec = 0;
  if (v) {
    curSec = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
  }
  if (curSec > 10) kopSaveResumePos(curSec);
  var title = (document.getElementById('kop-tv-title') && document.getElementById('kop-tv-title').textContent) || 'The Kop Cinema';
  var audIdx = (typeof kopTvAudio === 'number' && kopTvAudio >= 0) ? kopTvAudio : -1;
  kopTvToast('📺 Enviando a Samsung TV' + (curSec > 10 ? (' (' + kopFmtTime(curSec) + ')') : '') + '...', 2800);
  kopTvClose(false);
  setTimeout(function() {
    window.kopSendToSamsungTv(targetUrl, title, {
      offset: Math.floor(curSec),
      audio_idx: audIdx,
      sub_url: window.kopSelectedSubUrl || '',
    });
  }, 150);
};

function closeStreamModal() { document.getElementById('stream-modal').style.display = 'none'; }
async function startStreamAndOpen(player) {
  const st = document.getElementById('stream-modal-status');
  const playerNames = { mpv: 'MPV', just: 'Just Player', vlc: 'VLC', mx: 'MX Player', tv: 'Samsung TV' };
  const pLabel = playerNames[player] || player;
  const movieTitle = document.getElementById('stream-modal-movie') ? document.getElementById('stream-modal-movie').textContent : '';
  const isDirectVideo = /\.(mkv|mp4|avi|m3u8)($|\?)|\/rd_proxy\/|addonlatam|lzid\.me|lat-add|real-debrid|debrid|pixeldrain|workers\.dev|cloudflare|:5000\//i.test(streamMagnet) || !(/dontorrent|grantorrent|mejortorrent|cinecalidad|mega-mkv/i.test(streamMagnet));

  if ((streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://')) && !isDirectVideo) {
    st.textContent = 'Extrayendo enlace magnet del portal...';
    st.style.color = '#f5c542';
    try {
      const r = await fetch('/api/extract_magnet?url=' + encodeURIComponent(streamMagnet));
      const d = await r.json();
      if (d && d.magnet && d.magnet.startsWith('magnet:')) {
        streamMagnet = d.magnet;
      } else {
        st.textContent = 'No se encontró magnet directo; abriendo página...';
        window.open(streamMagnet, '_blank');
        return;
      }
    } catch(e) {}
  }

  if (streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://')) {
    if (player === 'web') {
      kopTvSourceMeta = { magnet: streamMagnet, useRD: false, fileIdx: streamFileIdx, streamTitle: movieTitle };
      kopOpenTvPlayer(streamMagnet, movieTitle, streamMagnet);
      return;
    }
    if (player === 'tv') {
      if (window.kopMarkCurrentEpisodeWatched) window.kopMarkCurrentEpisodeWatched();
      window.kopSendToSamsungTv(streamMagnet, movieTitle, { offset: 0 });
      return;
    }
    if (window.kopMarkCurrentEpisodeWatched) window.kopMarkCurrentEpisodeWatched();
    st.textContent = 'Abriendo ' + pLabel + '...';
    st.style.color = '#10b981';

    const it = window.kopBuildPlayerIntent(player, streamMagnet, movieTitle, 0);
    setTimeout(function() {
      try { window.location.href = it; } catch(e) { window.location.href = streamMagnet; }
    }, 160);
    return;
  }

  st.textContent = streamUseRD ? 'Conectando con Real-Debrid...' : 'Conectando con peers... (puede tardar 1 minuto)';
  st.style.color = '#f5c542';
  const epM = (window.location.search + ' ' + (movieTitle || '')).match(/S\d+E\d+/i);
  const epParam = (epM ? ('&ep=' + encodeURIComponent(epM[0])) : '') + (streamFileIdx >= 0 ? ('&f_idx=' + streamFileIdx) : '');

  fetch((streamUseRD ? '/rd_stream?magnet=' : '/stream/start?magnet=') + encodeURIComponent(streamMagnet) + epParam).then(r => r.json())
    .then(async d => {
      if (d.error) { st.textContent = d.error; st.style.color = '#f87171'; return; }
      if (player === 'web') {
        kopTvSourceMeta = { magnet: streamMagnet, useRD: !!streamUseRD, fileIdx: streamFileIdx, streamTitle: movieTitle };
        kopOpenTvPlayer(d.url, movieTitle, d.direct_url || d.url);
        return;
      }
      if (player === 'tv') {
        if (window.kopMarkCurrentEpisodeWatched) window.kopMarkCurrentEpisodeWatched();
        window.kopSendToSamsungTv(d.url, movieTitle, { offset: 0 });
        return;
      }
      if (window.kopMarkCurrentEpisodeWatched) window.kopMarkCurrentEpisodeWatched();
      st.textContent = 'Preparando ' + pLabel + '...';
      setTimeout(function() {
        const rawT = d.direct_url || d.url;
        const it = window.kopBuildPlayerIntent(player, rawT, movieTitle, 0);
        st.textContent = 'Abriendo ' + pLabel + '...';
        st.style.color = '#10b981';
        try { window.location.href = it; } catch(e) { window.location.href = rawT; }
        setTimeout(function() {
          st.innerHTML = '¿No se abrió? <a href="' + rawT + '" target="_blank" style="color:#fde68a;text-decoration:underline;">Abrir enlace directo</a>';
        }, 3500);
      }, 80);
    })
    .catch(e => { st.textContent = 'Error: ' + e.message; st.style.color = '#f87171'; });
}
window.kopSelectedSubUrl = '';
window.kopSelectSub = function(url, btn) {
  window.kopSelectedSubUrl = url;
  document.querySelectorAll('button.sub-dl-btn').forEach(b => { b.textContent = '🎯 Usar en Video'; });
  if (btn) btn.textContent = '✅ Sub Activo';
  const modal = document.getElementById('kop-tv-modal');
  if (modal && modal.style.display !== 'none' && typeof window.kopActivateExtSub === 'function') {
    window.kopActivateExtSub(url);
  }
  const t = document.getElementById('toast');
  if (t) { t.innerText = '✅ Subtítulo seleccionado para el reproductor'; t.style.display = 'block'; setTimeout(() => { t.style.display = 'none'; }, 2500); }
};
window.kopGetSubIntent = function() {
  const raw = window.kopSelectedSubUrl || (document.querySelector('a.sub-dl-btn') ? document.querySelector('a.sub-dl-btn').getAttribute('href') : '');
  if (!raw) return '';
  const u = new URL(raw, location.origin).href;
  return 'S.subs=' + encodeURIComponent(u) + ';S.subtitles_location=' + encodeURIComponent(u) + ';';
};
window.kopRemoveFromList = function(cat, title) {
  const list = window.kopGetList("kop_" + cat);
  const target = list.find(x => x.title === title);
  const filtered = list.filter(x => x.title !== title);
  const storeKey = (cat === 'continue') ? kopProfileStorageKey('kop_continue') : ("kop_" + cat);
  localStorage.setItem(storeKey, JSON.stringify(filtered));
  if (cat === 'watchlist') {
    const key = target ? ((target.type || 'movie') + ':' + (target.id || String(title).toLowerCase())) : '';
    fetch('/api/kop/watchlist?key=' + encodeURIComponent(key) + '&title=' + encodeURIComponent(title), { method: 'DELETE' }).catch(() => {});
  } else if (cat === 'continue') {
    const key = target ? (target.item_key || ((target.type || 'movie') + ':' + (target.tmdb_id || target.id || String(title).toLowerCase()))) : String(title).toLowerCase();
    fetch('/api/kop/continue?key=' + encodeURIComponent(key) + '&title=' + encodeURIComponent(title) + '&profile=' + encodeURIComponent(window.kopGetProfileId()), { method: 'DELETE', headers: window.kopProfileHeaders() }).catch(() => {});
  }
  loadKopCatalog(false);
};
window._kopSectionSort = window._kopSectionSort || {};
window.kopSortCards = function(scId, mode) {
  const sc = document.getElementById(scId);
  if (!sc) return;
  const cards = Array.from(sc.querySelectorAll(".torrent-card"));
  if (!cards.length) return;
  const par = cards[0].parentNode;
  cards.sort((a, b) => {
    if (mode === "gb") {
      const ga = parseFloat(a.dataset.sizemb || "0") || 999999;
      const gb = parseFloat(b.dataset.sizemb || "0") || 999999;
      return ga - gb;
    }
    if (mode === "gb_desc") {
      const ga = parseFloat(a.dataset.sizemb || "0") || 0;
      const gb = parseFloat(b.dataset.sizemb || "0") || 0;
      return gb - ga;
    }
    const sa = parseInt(a.dataset.seeds || (a.dataset.instant === "true" ? "9999" : "0"), 10) || 0;
    const sb = parseInt(b.dataset.seeds || (b.dataset.instant === "true" ? "9999" : "0"), 10) || 0;
    return sb - sa;
  });
  cards.forEach(c => par.appendChild(c));
  window._kopSectionSort[scId] = mode;
  sc.querySelectorAll('.kop-sort-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.sort === mode);
  });
  if (window.updateFilterSummary) window.updateFilterSummary(scId);
};
window.kopGetList = function(k) {
  var rk = (k === 'kop_continue' && typeof kopProfileStorageKey === 'function') ? kopProfileStorageKey('kop_continue') : k;
  try { return JSON.parse(localStorage.getItem(rk) || '[]'); } catch(e) { return []; }
};
window.kopToggleWatchlistItem = function(item) {
  let list = window.kopGetList('kop_watchlist');
  const idx = list.findIndex(x => String(x.title).toLowerCase() === String(item.title).toLowerCase());
  const added = idx < 0;
  if (idx >= 0) list.splice(idx, 1);
  else list.unshift(item);
  localStorage.setItem('kop_watchlist', JSON.stringify(list.slice(0, 120)));
  if (item && item.title) {
    if (added) {
      fetch('/api/kop/watchlist', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          title: item.title,
          orig: item.orig || item.title,
          query: item.title,
          poster: item.poster || '',
          media_type: item.type || 'movie',
          tmdb_id: String(item.id || ''),
          year: String(item.year || ''),
          rating: String(item.rating || ''),
          cat: item.type === 'tv' ? 'series' : 'peliculas',
          sub: item.type === 'tv' ? '📺 Serie' : '🎬 Película'
        })
      }).catch(() => {});
    } else {
      const key = (item.type || 'movie') + ':' + (item.id || String(item.title).toLowerCase());
      fetch('/api/kop/watchlist?key=' + encodeURIComponent(key) + '&title=' + encodeURIComponent(item.title), { method: 'DELETE' }).catch(() => {});
    }
  }
  return added;
};
window.kopToggleHeroWatchlist = function() {
  const pg = window.__KOP_PAGE__ || {};
  const item = {
    id: pg.tmdb_id || Date.now(),
    title: document.querySelector('.hero-title')?.textContent || pg.title || '',
    poster: document.querySelector('.movie-hero img')?.src || pg.poster || '',
    year: document.querySelector('.hero-year')?.textContent || '',
    rating: 8.0,
    type: pg.media_type || 'movie'
  };
  const added = window.kopToggleWatchlistItem(item);
  const btn = document.getElementById('hero-wl-btn');
  if (btn) btn.textContent = added ? '💖 En Mi Lista' : '❤️ Guardar';
};
window.kopSaveContinue = function(epLabel, posSec, durSec) {
  const pg = window.__KOP_PAGE__ || {};
  const title = document.querySelector('.hero-title')?.textContent || pg.title || kopCurrentPreviewTitle || document.getElementById('search-inp')?.value || '';
  if (!title) return;
  const poster = document.querySelector('.movie-hero img')?.src || pg.poster || '';
  const epM = String(epLabel || location.search).match(/S(\d+)E(\d+)/i);
  const sNum = epM ? parseInt(epM[1], 10) : (pg.season || 0);
  const eNum = epM ? parseInt(epM[2], 10) : (pg.episode || 0);
  const tag = (sNum && eNum) ? (' [S' + String(sNum).padStart(2,'0') + 'E' + String(eNum).padStart(2,'0') + ']') : '';
  const mType = (sNum || pg.media_type === 'tv') ? 'tv' : 'movie';
  let list = window.kopGetList('kop_continue').filter(x => !String(x.title).toLowerCase().startsWith(title.toLowerCase()));
  list.unshift({
    id: pg.tmdb_id || Date.now(),
    tmdb_id: pg.tmdb_id || '',
    title: title + tag,
    query: pg.query || (title + tag),
    poster: poster,
    year: sNum ? ('T' + sNum + 'E' + eNum) : (document.querySelector('.hero-year')?.textContent || 'Visto'),
    rating: 0,
    type: mType,
    season: sNum,
    episode: eNum,
    pos: Math.floor(posSec || 0),
    dur: Math.floor(durSec || 0)
  });
  localStorage.setItem(kopProfileStorageKey('kop_continue'), JSON.stringify(list.slice(0, 60)));
  fetch('/api/kop/history', {
    method: 'POST',
    headers: window.kopProfileHeaders({'Content-Type': 'application/json'}),
    body: JSON.stringify({
      profile_id: window.kopGetProfileId(),
      title: title,
      query: pg.query || title,
      poster: poster,
      media_type: mType,
      tmdb_id: String(pg.tmdb_id || ''),
      season: sNum,
      episode: eNum,
      position_sec: Math.floor(posSec || 0),
      duration_sec: Math.floor(durSec || 0)
    })
  }).catch(() => {});
};
window.addEventListener('popstate', () => {
  const sm = document.getElementById('stream-modal');
  if (sm && sm.style.display === 'flex') { closeStreamModal(); return; }
  const pv = document.getElementById('kop-preview');
  if (pv && pv.classList.contains('open')) { closeKopPreview(); return; }
  const sh = document.getElementById('kop-sheet');
  if (sh && sh.classList.contains('open')) { closeKopSheet(); return; }
});
document.addEventListener('DOMContentLoaded', () => {
  [['kop-preview', '.kop-preview-dialog', closeKopPreview]].forEach(([bId, pSel, fn]) => {
    const el = document.querySelector(pSel);
    if (!el) return;
    let sy = 0;
    el.addEventListener('touchstart', e => { sy = e.touches[0].clientY; }, {passive:true});
    el.addEventListener('touchend', e => { if (e.changedTouches[0].clientY - sy > 85 && el.scrollTop <= 5) fn(); }, {passive:true});
  });
});
window.initPlayBtns = () => {
  document.querySelectorAll('.torrent-card').forEach(card => {
    let m = '';
    const allLinks = card.querySelectorAll('a.btn-open, a[href^="magnet:"], a[href*="/rd_download"], a[href*="/play?url="]');
    allLinks.forEach(lk => {
      const h = lk.getAttribute('href') || '';
      if (h && !m && !h.startsWith('#') && !h.startsWith('javascript:')) {
        if (h.startsWith('magnet:')) m = h;
        else if (h.includes('/rd_download?')) {
          try { m = new URLSearchParams(new URL(h, location.origin).search).get('magnet') || ''; } catch(e){}
        } else if (h.includes('/play?url=')) {
          try { m = new URLSearchParams(new URL(h, location.origin).search).get('url') || ''; } catch(e){}
        } else if (h.startsWith('http://') || h.startsWith('https://')) {
          m = h;
        }
      }
    });
    if (!m) return;
    const row = card.querySelector('.actions-row');
    if (!row || row.querySelector('.btn-play-stream')) return;
    const tt = card.querySelector('.torrent-title');
    const t = tt ? tt.textContent.trim() : '';
    const isStremioCard = card.classList.contains('kop-stremio-card');
    const isDMM = m.startsWith('magnet:') && (
      card.dataset.instant === 'true' ||
      /Debrid Media Manager|Torrentio RD|Instant RD/i.test(card.dataset.source || '') ||
      Array.from(card.querySelectorAll('.badge')).some(function(b){ return /Debrid Media Manager|Torrentio RD|Instant RD/i.test(b.textContent); })
    );

    const bindPlayTrigger = (el) => {
      if (!el || el.dataset.kopPlayBound) return;
      el.dataset.kopPlayBound = '1';
      let lp = null, lpt = false;
      el.addEventListener("touchstart", () => { lpt = false; lp = setTimeout(() => { lpt = true; openStreamMenu(m, t, isDMM, true); }, 420); }, {passive:true});
      el.addEventListener("touchend", () => clearTimeout(lp));
      el.oncontextmenu = e => { e.preventDefault(); openStreamMenu(m, t, isDMM, true); };
      el.onclick = e => { e.preventDefault(); e.stopPropagation(); if (lpt) { lpt = false; return; } openStreamMenu(m, t, isDMM); };
    };

    const headEl = card.querySelector('.kop-sc-head');
    if (headEl) bindPlayTrigger(headEl);

    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn-play-stream';
    b.textContent = '▶ Ver';
    if (!isStremioCard) {
      b.style.cssText = 'background:linear-gradient(135deg,#e61a38,#b91c1c);color:#fff;padding:8px 12px;border-radius:7px;font-weight:bold;font-size:0.82rem;cursor:pointer;border:none;';
    }
    bindPlayTrigger(b);
    row.insertBefore(b, row.firstChild);

    if (!row.querySelector('.btn-copy-magnet')) {
      const cb = document.createElement('button');
      cb.type = 'button';
      cb.className = 'btn-copy-magnet';
      const isDirectHttpCard = card.dataset.direct === 'true' || ((m.startsWith('http://') || m.startsWith('https://')) && !(/dontorrent|grantorrent|mejortorrent|cinecalidad|mega-mkv/i.test(m)));
      const copyDefaultLbl = isStremioCard ? '📋 Copiar' : (isDirectHttpCard ? '📋 Copiar Link' : '📋 Copiar Magnet');
      cb.textContent = copyDefaultLbl;
      if (!isStremioCard) {
        cb.style.cssText = 'background:#1e293b;color:#38bdf8;padding:8px 12px;border-radius:7px;font-weight:bold;font-size:0.82rem;cursor:pointer;border:1px solid #38bdf8;';
      }
      cb.onclick = async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        let targetMag = m;
        if (!targetMag.startsWith('magnet:') && !isDirectHttpCard) {
          cb.textContent = '⏳...';
          try {
            const r = await fetch('/api/extract_magnet?url=' + encodeURIComponent(targetMag));
            const d = await r.json();
            if (d && d.magnet) targetMag = d.magnet;
          } catch(err) {}
        }
        if (!targetMag || (!targetMag.startsWith('magnet:') && !targetMag.startsWith('http'))) {
          cb.textContent = copyDefaultLbl;
          const tEl = document.getElementById('toast');
          if (tEl) { tEl.innerText = '⚠️ No se encontró enlace'; tEl.style.display = 'block'; setTimeout(() => { tEl.style.display = 'none'; }, 2500); }
          return;
        }
        let copiedOk = false;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          try { await navigator.clipboard.writeText(targetMag); copiedOk = true; } catch(err) {}
        }
        if (!copiedOk) {
          const ta = document.createElement('textarea');
          ta.value = targetMag;
          ta.style.cssText = 'position:fixed;left:-9999px;top:0;';
          document.body.appendChild(ta);
          ta.focus();
          ta.select();
          try { document.execCommand('copy'); copiedOk = true; } catch(err) {}
          document.body.removeChild(ta);
        }
        cb.textContent = '✅ Copiado';
        setTimeout(() => { cb.textContent = copyDefaultLbl; }, 1600);
        const tEl = document.getElementById('toast');
        if (tEl) {
          tEl.innerText = isDirectHttpCard ? '📋 Enlace directo copiado' : '📋 Magnet copiado al portapapeles';
          tEl.style.display = 'block';
          setTimeout(() => { tEl.style.display = 'none'; }, 2800);
        }
      };
      const openBtns = row.querySelectorAll('.btn-open');
      const afterEl = openBtns.length ? openBtns[openBtns.length - 1] : b;
      afterEl.insertAdjacentElement('afterend', cb);
    }
  });
};
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', window.initPlayBtns);
} else {
  window.initPlayBtns();
}
/* initPlayBtns runs on load & progressive updates */

/* === KOP JS BLOCK 8 === */
(function(){
  function initSmoothUX(){
    var modal = document.getElementById('kop-modal');
    var hdr = document.querySelector('.kop-modal-header');
    var fBar = document.querySelector('.kop-filters-bar');
    var sInp = document.getElementById('search-inp');
    if(!modal || !hdr || !fBar) return;

    // Acoplar fBar dentro de hdr para que position:absolute; top:100% funcione sin saltos
    if(fBar.parentElement !== hdr){
      hdr.appendChild(fBar);
    }

    // Sincronizar padding-top del catálogo a la altura exacta de fBar (evita solapamientos)
    var syncCatalogTop = function(){
      var cat = document.querySelector('.kop-catalog-container');
      if(cat && fBar && fBar.offsetHeight > 40){
        cat.style.setProperty('padding-top', (fBar.offsetHeight + 10) + 'px', 'important');
      }
    };
    syncCatalogTop();
    setTimeout(syncCatalogTop, 180);
    window.addEventListener('resize', syncCatalogTop);

    // Cuando tocas el buscador para escribir, esconder los filtros automáticamente
    if(sInp){
      sInp.addEventListener('focus', function(){
        fBar.classList.add('kop-filters-hidden');
      });
      sInp.addEventListener('blur', function(){
        setTimeout(function(){
          var sBox = document.getElementById('suggest-box');
          var boxOpen = sBox && sBox.style.display === 'block';
          if(!boxOpen && modal.scrollTop <= 15){
            fBar.classList.remove('kop-filters-hidden');
          }
        }, 180);
      });
    }

    var origOpen = window.openKopSheet;
    if(typeof origOpen === 'function' && !origOpen._v3){
      window.openKopSheet = function(key){
        document.querySelectorAll('.kop-filter-chip').forEach(function(c){ c.classList.remove('sheet-open'); });
        var btn = document.getElementById('kop-btn-' + key);
        if(btn) btn.classList.add('sheet-open');
        origOpen(key);
      };
      window.openKopSheet._v3 = true;
    }

    var origClose = window.closeKopSheet;
    if(typeof origClose === 'function' && !origClose._v3){
      window.closeKopSheet = function(){
        document.querySelectorAll('.kop-filter-chip').forEach(function(c){ c.classList.remove('sheet-open'); });
        origClose();
      };
      window.closeKopSheet._v3 = true;
    }
  }

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', initSmoothUX);
  } else {
    initSmoothUX();
  }
})();

/* === KOP JS BLOCK 9 (v23 STREMIO ADDON TABS + CATEGORIZED FILTER ACCORDION) === */
(function() {
  window._kopSectionFilters = window._kopSectionFilters || {};
  window._kopActiveAddon = window._kopActiveAddon || {};
  window._kopSectionSort = window._kopSectionSort || {};

  const FILTER_LABELS = {
    instant_rd: 'Instant RD',
    '1080': '1080p',
    '720': '720p',
    '4k': '4K/HDR',
    sdr: 'SDR',
    under5gb: '<5 GB',
    multi: 'Multi',
    latino: 'Latino',
    hevc: 'HEVC',
    av1: 'AV1',
    '10bit': '10bit',
    bluray: 'BluRay',
    hide0seeds: 'Sin 0 Seeds'
  };

  function saveFiltersToStorage() {
    try {
      const out = {};
      Object.keys(window._kopSectionFilters).forEach(k => {
        out[k] = Array.from(window._kopSectionFilters[k]);
      });
      localStorage.setItem('kop_saved_filters', JSON.stringify(out));
    } catch(e) {}
  }

  function loadFiltersFromStorage() {
    try {
      const raw = JSON.parse(localStorage.getItem('kop_saved_filters') || '{}');
      Object.keys(raw).forEach(k => {
        if (Array.isArray(raw[k])) {
          window._kopSectionFilters[k] = new Set(raw[k]);
        }
      });
    } catch(e) {}
  }

  window._kopAddonsCache = [];
  window._kopAllAddonsCache = [];
  window._kopLegacyAddons = null;
  window._kopAddonOrder = [];
  try {
    const _savedOrd = JSON.parse(localStorage.getItem('kop_addon_order_v25') || localStorage.getItem('kop_addon_order') || '[]');
    if (Array.isArray(_savedOrd)) window._kopAddonOrder = _savedOrd;
  } catch(e) {}

  function _normalizeAddonKey(name) {
    return String(name || '')
      .replace(/\s*[·•|]\s*TB\b/i, '')
      .replace(/\s+/g, ' ')
      .trim()
      .toLowerCase();
  }
  window._kopNormalizeAddonKey = _normalizeAddonKey;

  function _syncAddonOrderCache(addons, legacy, allAddons) {
    if (Array.isArray(addons)) {
      window._kopAddonsCache = addons.slice();
    }
    const unified = Array.isArray(allAddons) && allAddons.length ? allAddons.slice() : (Array.isArray(addons) ? addons.slice() : null);
    if (unified) {
      window._kopAllAddonsCache = unified;
      window._kopAddonOrder = unified.map(a => ({
        id: a.id,
        name: a.name,
        key: _normalizeAddonKey(a.name),
        match_keys: Array.isArray(a.match_keys) && a.match_keys.length ? a.match_keys : [_normalizeAddonKey(a.name)],
        is_builtin: !!a.is_builtin,
        enabled: !!a.enabled
      }));
      try { localStorage.setItem('kop_addon_order_v25', JSON.stringify(window._kopAddonOrder)); } catch(e) {}
    }
    if (legacy) window._kopLegacyAddons = legacy;
  }
  window._kopSyncAddonOrderCache = _syncAddonOrderCache;

  function _getAddonRankBySource(sourceName, fallbackRank) {
    const raw = String(sourceName || '').trim().toLowerCase();
    const norm = _normalizeAddonKey(sourceName);
    const ord = Array.isArray(window._kopAddonOrder) ? window._kopAddonOrder : [];
    let bestRank = -1;
    let bestScore = -1;
    for (let i = 0; i < ord.length; i++) {
      const item = ord[i];
      if (!item) continue;
      const keys = (Array.isArray(item.match_keys) && item.match_keys.length) ? item.match_keys : [item.key || _normalizeAddonKey(item.name)];
      for (let j = 0; j < keys.length; j++) {
        const k = String(keys[j] || '').trim().toLowerCase();
        if (!k) continue;
        let score = -1;
        if (norm === k || raw === k) score = 1000 + k.length;
        else if (norm.indexOf(k + ' ') === 0 || norm.indexOf(k + '(') === 0 || raw.indexOf(k + ' ') === 0 || raw.indexOf(k + '(') === 0) score = 500 + k.length;
        else if (k.length >= 4 && (norm.indexOf(k) >= 0 || raw.indexOf(k) >= 0)) score = 100 + k.length;
        if (score > bestScore) {
          bestScore = score;
          bestRank = i;
        }
      }
    }
    if (bestRank >= 0) return bestRank;
    if (typeof fallbackRank === 'number' && !isNaN(fallbackRank) && fallbackRank < 900) return fallbackRank;
    if (raw.indexOf('latinobrid') >= 0 || raw === 'lat-add') return 900;
    if (raw.indexOf('addon latam') >= 0) return 901;
    return 950;
  }
  window._kopGetAddonRankBySource = _getAddonRankBySource;

  window.applyAddonPriorityToCards = function(scopeId) {
    const key = scopeId || 'section-direct';
    const sec = document.getElementById(key);
    if (!sec) return;
    if (window._kopSectionSort && window._kopSectionSort[key]) return;
    const list = (key === 'section-direct' ? document.getElementById('direct-cards-list') : null)
      || (key === 'section-dmm' ? document.getElementById('dmm-cards-list') : null)
      || (key === 'section-nyaa' ? document.getElementById('nyaa-cards-list') : null)
      || sec;
    const cards = Array.from(list.querySelectorAll(':scope > .torrent-card'));
    if (cards.length < 2) return;
    const indexed = cards.map((card, idx) => {
      const attrRank = parseInt(card.dataset.addonRank || '950', 10);
      const rank = _getAddonRankBySource(card.dataset.source || '', isNaN(attrRank) ? 950 : attrRank);
      card.dataset.addonRank = String(rank);
      return { card, rank, idx };
    });
    indexed.sort((a, b) => (a.rank !== b.rank ? a.rank - b.rank : a.idx - b.idx));
    const frag = document.createDocumentFragment();
    indexed.forEach(item => frag.appendChild(item.card));
    list.appendChild(frag);
  };

  window.applyAllAddonPriorities = function() {
    ['section-dmm', 'section-direct', 'section-nyaa'].forEach(function(id) {
      if (document.getElementById(id)) window.applyAddonPriorityToCards(id);
    });
    if (window.rebuildAllAddonTabs) window.rebuildAllAddonTabs();
  };

  window.toggleKopHdrMenu = function(ev) {
    if (ev) ev.stopPropagation();
    const pop = document.getElementById('kop-hdr-menu-pop');
    const btn = document.getElementById('kop-hdr-menu-btn');
    if (!pop || !btn) return;
    const next = !pop.classList.contains('open');
    pop.classList.toggle('open', next);
    btn.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (next) {
      if (window._kopAllAddonsCache && window._kopAllAddonsCache.length) {
        if (window.renderKopHdrQuickAddons) window.renderKopHdrQuickAddons(window._kopAllAddonsCache);
      }
      if (typeof window.refreshKopAddonsBadge === 'function') window.refreshKopAddonsBadge();
    }
  };

  window.toggleKopHdrQuickList = function(ev) {
    if (ev) ev.stopPropagation();
    const list = document.getElementById('kop-hdr-addons-quick');
    const tog = document.getElementById('kop-hdr-quick-toggle');
    if (!list || !tog) return;
    const isOpen = list.classList.toggle('is-open');
    tog.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    if (isOpen && (!window._kopAllAddonsCache || !window._kopAllAddonsCache.length)) {
      refreshKopAddonsBadge();
    }
  };

  window.closeKopHdrMenu = function() {
    const pop = document.getElementById('kop-hdr-menu-pop');
    const btn = document.getElementById('kop-hdr-menu-btn');
    const list = document.getElementById('kop-hdr-addons-quick');
    const tog = document.getElementById('kop-hdr-quick-toggle');
    if (pop) pop.classList.remove('open');
    if (btn) btn.setAttribute('aria-expanded', 'false');
    if (list) list.classList.remove('is-open');
    if (tog) tog.setAttribute('aria-expanded', 'false');
  };

  document.addEventListener('click', function(ev) {
    const wrap = document.querySelector('.kop-hdr-menu-wrap');
    if (wrap && !wrap.contains(ev.target)) window.closeKopHdrMenu();
  });
  document.addEventListener('keydown', function(ev) {
    if (ev.key === 'Escape') window.closeKopHdrMenu();
  });

  window.toggleFilterAccordion = function(scopeId, forceState) {
    const box = document.getElementById('facc-' + scopeId);
    if (!box) return;
    const next = typeof forceState === 'boolean' ? forceState : !box.classList.contains('open');
    box.classList.toggle('open', next);
    const tgl = box.querySelector('.kop-facc-toggle');
    if (tgl) tgl.setAttribute('aria-expanded', next ? 'true' : 'false');
  };

  window.updateFilterSummary = function(scopeId) {
    const key = scopeId || 'global';
    const active = window._kopSectionFilters[key] || new Set();
    const sortMode = window._kopSectionSort[key] || '';
    const parts = [];
    active.forEach(t => { if (FILTER_LABELS[t]) parts.push(FILTER_LABELS[t]); });
    if (sortMode === 'seeds') parts.push('Más Seeds');
    else if (sortMode === 'gb') parts.push('Menor GB');
    else if (sortMode === 'gb_desc') parts.push('Más GB');

    const box = document.getElementById('facc-' + key);
    const sumEl = document.getElementById('facc-sum-' + key);
    const clrEl = document.getElementById('facc-clr-' + key);
    const activeAddon = window._kopActiveAddon[key] || '__all__';
    const hasAny = parts.length > 0 || activeAddon !== '__all__';

    if (sumEl) sumEl.textContent = parts.length ? parts.join(' · ') : 'Sin filtros';
    if (clrEl) clrEl.style.display = hasAny ? 'inline-flex' : 'none';
    if (box) box.classList.toggle('has-active', parts.length > 0);
  };

  window.rebuildAddonTabs = function(scopeId) {
    const sec = document.getElementById(scopeId);
    if (!sec) return;
    const bar = sec.querySelector('.kop-addon-tabs');
    if (!bar) return;
    const cards = Array.from(sec.querySelectorAll('.torrent-card'));
    const counts = new Map();
    const directBoost = new Set();
    const rankMap = new Map();
    cards.forEach(c => {
      const src = (c.dataset.source || '').trim();
      if (!src) return;
      counts.set(src, (counts.get(src) || 0) + 1);
      if (c.dataset.direct === 'true') directBoost.add(src);
      const attrRank = parseInt(c.dataset.addonRank || '950', 10);
      const r = _getAddonRankBySource(src, isNaN(attrRank) ? 950 : attrRank);
      if (!rankMap.has(src) || r < rankMap.get(src)) rankMap.set(src, r);
    });

    if (counts.size <= 1) {
      bar.classList.remove('has-tabs');
      bar.innerHTML = '';
      window._kopActiveAddon[scopeId] = '__all__';
      return;
    }

    const current = window._kopActiveAddon[scopeId] || '__all__';
    if (current !== '__all__' && !counts.has(current)) {
      window._kopActiveAddon[scopeId] = '__all__';
    }
    const sel = window._kopActiveAddon[scopeId] || '__all__';

    const sources = Array.from(counts.entries()).sort((a, b) => {
      const ra = rankMap.has(a[0]) ? rankMap.get(a[0]) : 950;
      const rb = rankMap.has(b[0]) ? rankMap.get(b[0]) : 950;
      if (ra !== rb) return ra - rb;
      const da = directBoost.has(a[0]) ? 0 : 1;
      const db = directBoost.has(b[0]) ? 0 : 1;
      if (da !== db) return da - db;
      return b[1] - a[1];
    });

    bar.innerHTML = '';
    const mkTab = (label, key, cnt) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'kop-addon-tab' + (sel === key ? ' active' : '');
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', sel === key ? 'true' : 'false');
      b.dataset.addonKey = key;
      const spN = document.createElement('span');
      spN.textContent = label;
      const spC = document.createElement('span');
      spC.className = 'kop-at-cnt';
      spC.textContent = String(cnt);
      b.appendChild(spN);
      b.appendChild(spC);
      b.onclick = function() { window.selectAddonTab(scopeId, key); };
      return b;
    };

    let activeBtn = null;
    const allBtn = mkTab('Todos', '__all__', cards.length);
    if (sel === '__all__') activeBtn = allBtn;
    bar.appendChild(allBtn);
    sources.forEach(([src, cnt]) => {
      const tb = mkTab(src, src, cnt);
      if (sel === src) activeBtn = tb;
      bar.appendChild(tb);
    });
    bar.classList.add('has-tabs');
    if (activeBtn && sel !== '__all__') {
      requestAnimationFrame(function() {
        kopScrollAddonTabIntoView(bar, activeBtn, true);
      });
    }
  };

  function kopScrollAddonTabIntoView(bar, btn, instant) {
    if (!bar || !btn) return;
    const barW = bar.clientWidth || 0;
    const maxScroll = Math.max(0, bar.scrollWidth - barW);
    if (maxScroll <= 0) return;
    // Place selected tab ~26% from left so previous tab stays reachable and upcoming addons glide into view
    const anchor = Math.round(barW * 0.26);
    const target = Math.max(0, Math.min(maxScroll, btn.offsetLeft - anchor));
    try {
      bar.scrollTo({ left: target, behavior: instant ? 'auto' : 'smooth' });
    } catch (e) {
      bar.scrollLeft = target;
    }
  }

  window.rebuildAllAddonTabs = function() {
    ['section-dmm', 'section-direct', 'section-nyaa'].forEach(function(id) {
      if (document.getElementById(id)) window.rebuildAddonTabs(id);
    });
  };

  window.selectAddonTab = function(scopeId, addonKey) {
    window._kopActiveAddon[scopeId] = addonKey || '__all__';
    const sec = document.getElementById(scopeId);
    if (sec) {
      const bar = sec.querySelector('.kop-addon-tabs');
      let activeBtn = null;
      sec.querySelectorAll('.kop-addon-tab').forEach(btn => {
        const on = btn.dataset.addonKey === window._kopActiveAddon[scopeId];
        btn.classList.toggle('active', on);
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
        if (on) activeBtn = btn;
      });
      if (bar && activeBtn) kopScrollAddonTabIntoView(bar, activeBtn, false);
    }
    window.applySectionFilters(scopeId);
  };

  window.resetSectionFilters = function(scopeId) {
    const key = scopeId || 'global';
    window._kopSectionFilters[key] = new Set();
    window._kopActiveAddon[key] = '__all__';
    window._kopSectionSort[key] = '';
    const sec = document.getElementById(key);
    if (sec) {
      sec.querySelectorAll('.kop-sort-btn').forEach(b => b.classList.remove('active'));
    }
    saveFiltersToStorage();
    if (window.applyAddonPriorityToCards) window.applyAddonPriorityToCards(key);
    window.rebuildAddonTabs(key);
    window.applySectionFilters(key);
  };

  window.applySectionFilters = function(scopeId) {
    const container = scopeId ? document.getElementById(scopeId) : document;
    if (!container) return;
    const key = scopeId || 'global';
    const active = window._kopSectionFilters[key] || new Set();
    const activeAddon = window._kopActiveAddon[key] || '__all__';

    container.querySelectorAll('.filter-btn:not(.kop-sort-btn)').forEach(b => b.classList.remove('active'));
    active.forEach(t => {
      const b = container.querySelector('.filter-btn-' + t);
      if (b) b.classList.add('active');
    });

    const cards = container.querySelectorAll('.torrent-card');
    const show4k = active.has('4k');
    let visibleCount = 0;

    cards.forEach(c => {
      if (activeAddon !== '__all__' && (c.dataset.source || '').trim() !== activeAddon) {
        c.style.display = 'none';
        return;
      }
      const is4k = c.dataset.is4k === 'true' || c.dataset.quality === '4K';
      if (is4k && !show4k) {
        c.style.display = 'none';
        return;
      }
      let ok = true;
      const codec = (c.dataset.codec || '').toLowerCase();
      const seeds = parseInt(c.dataset.seeds || (c.dataset.instant === 'true' ? '9999' : '0'), 10) || 0;
      if (active.has('instant_rd') && c.dataset.instant !== 'true') ok = false;
      if (active.has('1080') && c.dataset.quality !== '1080p') ok = false;
      if (active.has('720') && c.dataset.quality !== '720p') ok = false;
      if (active.has('multi') && c.dataset.multi !== 'true') ok = false;
      if (active.has('latino') && c.dataset.latino !== 'true') ok = false;
      if (active.has('hevc') && codec !== 'hevc' && !/x265|h\.?265|hevc/i.test(c.textContent || '')) ok = false;
      if (active.has('av1') && codec !== 'av1' && !/\bav1\b/i.test(c.textContent || '')) ok = false;
      if (active.has('hide0seeds') && c.dataset.instant !== 'true' && c.dataset.direct !== 'true' && seeds <= 0) ok = false;
      if (active.has('10bit') && !/10\s*-?bit|hi10/i.test(c.textContent || '')) ok = false;
      if (active.has('sdr')) {
        const titleTxt = (c.querySelector('.torrent-title')?.textContent || '');
        const specsTxt = (c.querySelector('.kop-sc-specs')?.textContent || '');
        const hdrHaystack = titleTxt + ' ' + (c.dataset.quality || '') + ' ' + specsTxt;
        const isHdr = /(?:^|[\s._\-\[\(\/|])(hdr10\+|hdr10plus|hdr10|hdr|dolby[\s._-]*vision|dovi|dv|hlg)(?:$|[\s._\-\]\)\/|])/i.test(hdrHaystack);
        if (isHdr) ok = false;
      }
      if (active.has('bluray') && !/blu-?ray|bdrip|bdremux|remux/i.test(c.textContent || '')) ok = false;
      if (active.has('under5gb')) {
        const mb = parseFloat(c.dataset.sizemb || '0');
        if (mb > 5120 || mb <= 0) ok = false;
      }
      c.style.display = ok ? 'block' : 'none';
      if (ok) visibleCount++;
    });

    const emptyEl = document.getElementById('empty-filter-' + key);
    if (emptyEl) {
      emptyEl.style.display = (cards.length > 0 && visibleCount === 0) ? 'flex' : 'none';
    }
    window.updateFilterSummary(key);
  };

  window.toggleFilter = function(type, scopeId) {
    const key = scopeId || 'global';
    if (!window._kopSectionFilters[key]) window._kopSectionFilters[key] = new Set();
    const set = window._kopSectionFilters[key];
    if (set.has(type)) set.delete(type);
    else set.add(type);
    saveFiltersToStorage();
    window.applySectionFilters(scopeId);
  };

  window.kopApplyAllSavedFilters = function() {
    ['section-dmm', 'section-direct', 'section-nyaa'].forEach(function(id) {
      if (document.getElementById(id)) {
        window.rebuildAddonTabs(id);
        window.applySectionFilters(id);
      }
    });
  };

  loadFiltersFromStorage();
  document.addEventListener('DOMContentLoaded', window.kopApplyAllSavedFilters);
})();

/* === KOP JS BLOCK 10 (CLEAN HOLD FEEDBACK — ZERO PROTOTYPE MONKEYPATCH) === */
(function(){
  var holdVisualTimer = null;
  var heldCard = null;

  function clearHoldVisual(){
    if(holdVisualTimer) { clearTimeout(holdVisualTimer); holdVisualTimer = null; }
    if(heldCard) { heldCard.classList.remove('kop-holding'); heldCard = null; }
  }

  document.addEventListener('touchstart', function(e){
    var card = e.target.closest('.kop-card');
    if(!card) return;
    clearHoldVisual();
    heldCard = card;
    holdVisualTimer = setTimeout(function(){
      if(heldCard) heldCard.classList.add('kop-holding');
    }, 85);
  }, {passive: true});

  document.addEventListener('touchmove', clearHoldVisual, {passive: true});
  document.addEventListener('touchend', clearHoldVisual, {passive: true});
  document.addEventListener('touchcancel', clearHoldVisual, {passive: true});
})();

/* === KOP JS BLOCK 11 === */
(function(){
 var vaultData = [];
 var filteredData = [];
 var renderedCount = 0;
 var PAGE_SIZE = 18;
 var currentCat = 'all';

 function escAttr(s){
  return String(s || '').split('&').join('&amp;').split('"').join('&quot;').split("'").join('&#39;').split('<').join('&lt;').split('>').join('&gt;');
 }

 function injectTopBtn(){
  var topRow = document.querySelector('.kop-modal-header-top');
  if(topRow && !document.getElementById('kop-vault-btn')){
   var btn = document.createElement('button');
   btn.type = 'button';
   btn.id = 'kop-vault-btn';
   btn.className = 'kop-vault-trigger-btn';
   btn.innerHTML = '🎥 Para Ver';
   btn.onclick = function(){ window.openKopVault(); };
   topRow.appendChild(btn);
  }
 }
 injectTopBtn();

 // Pre-cargar datos en segundo plano para que al tocar la pestaña abra en 0ms
 function prefetchVault(){
  if(vaultData.length > 0) return;
  fetch('/api/kop/vault').then(function(r){ return r.json(); }).then(function(d){
   vaultData = d.items || [];
   var tEl = document.getElementById('kv-main-title');
   if(tEl && vaultData.length) tEl.textContent = '🎥 PELÍCULAS PARA VER (' + vaultData.length + ')';
  }).catch(function(){});
 }
 document.addEventListener('DOMContentLoaded', function(){
  injectTopBtn();
  setTimeout(prefetchVault, 3500);
 });

 function buildCardHtml(it){
  var safeT = escAttr(it.title || '');
  var safeOrig = escAttr(it.orig || it.title || '');
  var safeSub = escAttr(it.sub || '');
  var safeSyn = escAttr(it.overview || '');
  var poster = it.poster || 'https://placehold.co/200x300/14100a/fde68a?text=Cine';
  return '<div class="kv-card">' +
   '<img class="kv-poster" src="' + poster + '" loading="lazy" decoding="async" />' +
   '<div class="kv-info">' +
    '<div>' +
     '<div class="kv-top-line"><div class="kv-item-title">' + safeT + '</div><button type="button" class="kv-btn-del" data-title="' + safeT + '" data-orig="' + safeOrig + '" title="Quitar de la lista">✕</button></div>' +
     '<div class="kv-badges">' +
      '<span class="kv-badge">' + safeSub + '</span>' +
      (it.year ? '<span class="kv-badge">' + it.year + '</span>' : '') +
      '<span class="kv-badge">★ ' + (it.rating || '8.0') + '</span>' +
     '</div>' +
     '<div class="kv-syn">' + safeSyn + '</div>' +
    '</div>' +
    '<div class="kv-actions">' +
     '<button type="button" class="kv-btn-trailer" data-id="' + (it.id || 0) + '" data-type="' + (it.type || 'movie') + '" data-title="' + safeT + '">▶️ Tráiler & Ficha</button>' +
     '<button type="button" class="kv-btn-search" data-id="' + (it.id || '') + '" data-type="' + (it.type || 'movie') + '" data-orig="' + safeOrig + '">🔍 Buscar</button>' +
    '</div>' +
   '</div>' +
  '</div>';
 }

 function appendNextBatch(){
  var listEl = document.getElementById('kop-vault-list');
  if(!listEl || renderedCount >= filteredData.length) return;
  var slice = filteredData.slice(renderedCount, renderedCount + PAGE_SIZE);
  renderedCount += slice.length;
  var html = '';
  for(var i = 0; i < slice.length; i++){
   html += buildCardHtml(slice[i]);
  }
  listEl.insertAdjacentHTML('beforeend', html);
 }

 function renderVaultList(){
  var listEl = document.getElementById('kop-vault-list');
  if(!listEl) return;
  var inp = document.getElementById('kv-search-inp');
  var qVal = (inp ? inp.value : '').toLowerCase().trim();
  filteredData = vaultData.filter(function(x){
   var mCat = (currentCat === 'all' || x.cat === currentCat);
   var mQ = !qVal || (x.title||'').toLowerCase().indexOf(qVal) !== -1 || (x.orig||'').toLowerCase().indexOf(qVal) !== -1 || (x.sub||'').toLowerCase().indexOf(qVal) !== -1;
   return mCat && mQ;
  });
  renderedCount = 0;
  listEl.scrollTop = 0;
  if(filteredData.length === 0){
   listEl.innerHTML = '<div style="text-align:center;padding:30px;color:#9ca3af;">No se encontraron resultados.</div>';
   return;
  }
  listEl.innerHTML = '';
  appendNextBatch();
 }

 // Scroll infinito ligero dentro del menú lateral (carga de 18 en 18 sin lag)
 var listBox = document.getElementById('kop-vault-list');
 if(listBox){
  var scrollTick = false;
  listBox.addEventListener('scroll', function(){
   if(!scrollTick){
    window.requestAnimationFrame(function(){
     if(listBox.scrollTop + listBox.clientHeight >= listBox.scrollHeight - 320){
      appendNextBatch();
     }
     scrollTick = false;
    });
    scrollTick = true;
   }
  }, {passive: true});
 }

 window.openKopVault = function(){
  var vb = document.getElementById('kop-vault-backdrop');
  if(!vb) return;
  vb.classList.add('open');
  var listEl = document.getElementById('kop-vault-list');
  if(vaultData.length > 0){
   if(listEl && listEl.children.length === 0){
    setTimeout(renderVaultList, 180);
   }
   return;
  }
  if(listEl) listEl.innerHTML = '<div style="text-align:center;padding:35px;color:#fde68a;">⏳ Cargando colección...</div>';
  fetch('/api/kop/vault').then(function(r){ return r.json(); }).then(function(d){
   vaultData = d.items || [];
   setTimeout(renderVaultList, 120);
  }).catch(function(){});
 };

 window.closeKopVault = function(){
  var vb = document.getElementById('kop-vault-backdrop');
  if(vb) vb.classList.remove('open');
 };

 window.filterKopVaultSearch = function(){ renderVaultList(); };

 window.filterKopVault = function(cat, btnEl){
  currentCat = cat;
  document.querySelectorAll('.kv-tab').forEach(function(t){ t.classList.remove('active'); });
  if(btnEl) btnEl.classList.add('active');
  renderVaultList();
 };

 window.kopReloadVaultList = function(items){
  var applyItems = function(arr){
   vaultData = Array.isArray(arr) ? arr : [];
   var tEl = document.getElementById('kv-main-title');
   if(tEl) tEl.textContent = '🎥 PELÍCULAS PARA VER (' + vaultData.length + ')';
   renderVaultList();
  };
  if(Array.isArray(items)){
   applyItems(items);
   return;
  }
  fetch('/api/kop/vault').then(function(r){ return r.json(); }).then(function(d){
   applyItems((d && d.items) ? d.items : []);
  }).catch(function(){});
 };

 document.addEventListener('click', function(e){
  var dBtn = e.target.closest('.kv-btn-del');
  if(dBtn){
   e.preventDefault(); e.stopPropagation();
   var tDel = (dBtn.getAttribute('data-title') || '').toLowerCase();
   var oDel = (dBtn.getAttribute('data-orig') || '').toLowerCase();
   var cardEl = dBtn.closest('.kv-card');
   if(cardEl){
    cardEl.style.transition = 'transform 0.2s ease, opacity 0.2s ease';
    cardEl.style.transform = 'translate3d(45px, 0, 0)';
    cardEl.style.opacity = '0';
    setTimeout(function(){ cardEl.remove(); appendNextBatch(); }, 200);
   }
   vaultData = vaultData.filter(function(x){
    return (x.title||'').toLowerCase() !== tDel && (x.orig||'').toLowerCase() !== oDel;
   });
   filteredData = filteredData.filter(function(x){
    return (x.title||'').toLowerCase() !== tDel && (x.orig||'').toLowerCase() !== oDel;
   });
   var tEl = document.getElementById('kv-main-title');
   if(tEl) tEl.textContent = '🎥 PELÍCULAS PARA VER (' + vaultData.length + ')';
   fetch('/api/kop/vault/remove', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({title: tDel, orig: oDel})
   }).catch(function(){});
   return;
  }
  var tBtn = e.target.closest('.kv-btn-trailer');
  if(tBtn){
   e.preventDefault(); e.stopPropagation();
   openKopPreview(tBtn.getAttribute('data-id') || 0, tBtn.getAttribute('data-type') || 'movie', tBtn.getAttribute('data-title') || '');
   return;
  }
  var sBtn = e.target.closest('.kv-btn-search');
  if(sBtn){
   e.preventDefault(); e.stopPropagation();
   window.closeKopVault();
   window.kopTargetType = sBtn.getAttribute('data-type') || 'movie';
   window.kopTargetId = sBtn.getAttribute('data-id') || '';
   executeKopSearch(sBtn.getAttribute('data-orig') || '');
   return;
  }
 });
})();

/* === KOP JS BLOCK 12 === */
(function(){
 var safetyTimer = null;
 var progressInterval = null;

 function dismissLoader(){
  clearTimeout(safetyTimer);
  clearInterval(progressInterval);
  var skel = document.getElementById('search-skeleton-container');
  if(skel){
   skel.classList.remove('vip-active');
   skel.style.display = 'none';
  }
  var main = document.getElementById('main-search-content');
  if(main) main.style.display = 'block';
  var aiBar = document.querySelector('.search-view-ai-bar');
  if(aiBar) aiBar.style.display = 'block';
 }
 window.dismissSearchLoader = dismissLoader;

 function initGlobalVipLoader(){
  var skel = document.getElementById('search-skeleton-container');
  if(skel){
   // Si ya hay resultados en pantalla, asegurar que el loader esté oculto
   var hasResults = document.querySelectorAll('.torrent-card').length > 0;
   if(hasResults || location.search.indexOf('q=') !== -1){
    dismissLoader();
   }
   if(skel.parentElement !== document.body){
    document.body.appendChild(skel);
   }
   // Agregar botón cancelar si no lo tiene
   var heroCard = skel.querySelector('.kop-vip-hero-card');
   if(heroCard && !heroCard.querySelector('.vip-cancel-btn')){
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'vip-cancel-btn';
    btn.textContent = '✕ Cancelar espera';
    btn.onclick = dismissLoader;
    heroCard.appendChild(btn);
   }
  }
 }

 // Si el navegador vuelve desde memoria (Atrás/Adelante), cerrar el loader al instante
 window.addEventListener('pageshow', dismissLoader);
 document.addEventListener('DOMContentLoaded', initGlobalVipLoader);

 window.triggerSearchLoading = function(targetText){
  var inp = document.getElementById('search-inp');
  var rawQ = (targetText || (inp ? inp.value : '') || '').trim();
  if(/^magnet:[?]/i.test(rawQ)) return false;
  var qVal = rawQ || 'Película';

  var meta = window.kopLoadingMeta || {};
  if(!meta.poster && typeof currentSuggestions !== 'undefined' && currentSuggestions.length > 0){
   var s0 = currentSuggestions[0];
   if(s0 && s0.poster){
    meta.poster = s0.poster.replace('/w92/', '/w500/');
    meta.year = s0.year || '';
    meta.rating = s0.media_type || '';
   }
  }

  var tEl = document.getElementById('vip-load-title');
  if(tEl) tEl.textContent = qVal;

  var pBox = document.getElementById('vip-load-poster-box');
  var heroPoster = document.querySelector('.movie-hero img')?.src || '';
  var posterUrl = meta.poster || heroPoster || '';
  if(pBox){
   pBox.innerHTML = posterUrl
    ? '<img src="' + posterUrl + '" alt="Poster" />'
    : '<div class="kop-vip-poster-fallback">🎬</div>';
  }

  var yEl = document.getElementById('vip-load-year');
  if(yEl){
   if(meta.year){ yEl.textContent = meta.year; yEl.style.display = 'inline-block'; }
   else { yEl.style.display = 'none'; }
  }
  var rEl = document.getElementById('vip-load-rating');
  if(rEl){
   if(meta.rating){ rEl.textContent = meta.rating; rEl.style.display = 'inline-block'; }
   else { rEl.style.display = 'none'; }
  }

  var vBar = document.getElementById('vip-load-bar');
  if(vBar) vBar.style.width = '20%';

  function setStep(idx, state){
   var s = document.getElementById('vip-step-' + idx);
   var ic = document.getElementById('vip-ico-' + idx);
   if(!s || !ic) return;
   s.className = 'kop-vip-step ' + state;
   if(state === 'active') ic.innerHTML = '<span class="kop-step-spinner"></span>';
   else if(state === 'done') ic.innerHTML = '<span style="color:#fbbf24;">✓</span>';
   else ic.textContent = '⏳';
  }

  setStep(1, 'active'); setStep(2, ''); setStep(3, ''); setStep(4, '');
  setTimeout(function(){ setStep(1, 'done'); setStep(2, 'active'); if(vBar) vBar.style.width = '48%'; }, 400);
  setTimeout(function(){ setStep(2, 'done'); setStep(3, 'active'); if(vBar) vBar.style.width = '75%'; }, 900);
  setTimeout(function(){ setStep(3, 'done'); setStep(4, 'active'); if(vBar) vBar.style.width = '88%'; }, 1500);

  // Avanzar suavemente la barra hacia el 98% sin congelarse
  var curW = 88;
  clearInterval(progressInterval);
  progressInterval = setInterval(function(){
   if(curW < 98 && vBar){
    curW += 1.5;
    vBar.style.width = curW + '%';
   }
  }, 350);

  var sBox = document.getElementById('suggest-box');
  if(sBox) sBox.style.display = 'none';

  var skel = document.getElementById('search-skeleton-container');
  if(skel){
   skel.style.display = 'flex';
   skel.classList.add('vip-active');
  }

  // Límite de seguridad: si pasan 7 segundos, ocultar el loader para no dejar la pantalla bloqueada
  clearTimeout(safetyTimer);
  safetyTimer = setTimeout(dismissLoader, 7000);
 };

 window.executeKopSearch = function(title){
  if(!title || !title.trim()) return;
  title = title.replace(/\[([sS]\d+[eE]\d+)\]/g, "$1").trim();
  try { closeKopPreview(); } catch(e){}
  try { closeKopSheet(); } catch(e){}
  try { closeKopModal(); } catch(e){}
  var searchInp = document.getElementById('search-inp');
  if(searchInp) searchInp.value = title;
  window.triggerSearchLoading(title);
  var u = '/?q=' + encodeURIComponent(title) + '&picked=1';
  if(window.kopTargetType === 'tv' || window.kopTargetType === 'anime' || window.kopTargetType === 'kdrama') u += '&type=tv';
  else if(window.kopTargetType === 'movie') u += '&type=movie';
  if(window.kopTargetId) u += '&tmdb_id=' + encodeURIComponent(window.kopTargetId);
  setTimeout(function(){ window.location.href = u; }, 40);
 };
})();

/* === KOP STREAM v21 TOUCH, VAULT TOOLS, DIAGNOSTICS & PROGRESSIVE SEARCH === */
(function() {
  let activePollTimer = null;
  function startProgressiveSearch(overrideSid) {
    if (activePollTimer) { clearInterval(activePollTimer); activePollTimer = null; }
    const pg = window.__KOP_PAGE__ || {};
    const sid = overrideSid || pg.pending_search_id || pg.pendingSearchId;
    if (!sid) return;
    let attempts = 0;
    activePollTimer = setInterval(function() {
      attempts++;
      fetch('/api/delayed_results?id=' + encodeURIComponent(sid))
        .then(function(r) { return r.json(); })
        .then(function(data) {
          if (data.dmm_html && data.dmm_html.trim()) {
            const dSec = document.getElementById('section-dmm');
            const dList = document.getElementById('dmm-cards-list') || dSec;
            const noDmm = document.getElementById('no-dmm-msg');
            if (noDmm) noDmm.remove();
            if (dList) {
              dList.insertAdjacentHTML('beforeend', data.dmm_html);
              if (window.applyAddonPriorityToCards) window.applyAddonPriorityToCards('section-dmm');
              if (window.rebuildAddonTabs) window.rebuildAddonTabs('section-dmm');
              if (window.applySectionFilters) window.applySectionFilters('section-dmm');
            }
            const dBadge = document.querySelector('#tab-btn-dmm .tab-count');
            if (dBadge && typeof data.dmm_count === 'number') dBadge.textContent = data.dmm_count;
            const dTitle = dSec ? dSec.querySelector('.section-title') : null;
            if (dTitle && typeof data.dmm_count === 'number') dTitle.textContent = '⚡ Debrid Media Manager (' + data.dmm_count + ')';
          }
          if (data.html && data.html.trim()) {
            const list = document.getElementById('direct-cards-list');
            const noMsg = document.getElementById('no-direct-msg');
            if (noMsg) noMsg.remove();
            if (list) {
              list.insertAdjacentHTML('beforeend', data.html);
              if (window.applyAddonPriorityToCards) window.applyAddonPriorityToCards('section-direct');
              if (window.rebuildAddonTabs) window.rebuildAddonTabs('section-direct');
              if (window.applySectionFilters) window.applySectionFilters('section-direct');
            }
            const tabBadge = document.getElementById('direct-tab-count');
            const titleBadge = document.getElementById('direct-section-title');
            if (tabBadge) tabBadge.textContent = data.total_count;
            const pollSpan = document.getElementById('bg-poll-indicator');
            const pollHtml = pollSpan ? pollSpan.outerHTML : '';
            if (titleBadge) titleBadge.innerHTML = '⚡ Torrents Directos (' + data.total_count + ') ' + (data.done ? '' : pollHtml);
          }
          if (data.nyaa_html && data.nyaa_html.trim()) {
            const nSec = document.getElementById('section-nyaa');
            const nList = document.getElementById('nyaa-cards-list') || nSec;
            const noNyaa = document.getElementById('no-nyaa-msg');
            if (noNyaa) noNyaa.remove();
            if (nList) {
              nList.insertAdjacentHTML('beforeend', data.nyaa_html);
              if (window.applyAddonPriorityToCards) window.applyAddonPriorityToCards('section-nyaa');
              if (window.rebuildAddonTabs) window.rebuildAddonTabs('section-nyaa');
              if (window.applySectionFilters) window.applySectionFilters('section-nyaa');
            }
            const nBadge = document.querySelector('#tab-btn-nyaa .tab-count');
            if (nBadge && typeof data.nyaa_count === 'number') nBadge.textContent = data.nyaa_count;
          }
          if (Array.isArray(data.subtitles) && data.subtitles.length) {
            const escH = function(s) { return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); };
            const buildMenu = function(uid) {
              const itemsHtml = data.subtitles.map(function(s) {
                const dl = '/sub_dl?url=' + encodeURIComponent(s.link || '');
                return '<div class="sub-item-card"><div class="sub-item-header"><span class="sub-item-uploader">Uploader: ' + escH(s.uploader || 'YIFY') + '</span>' +
                  '<div style="display:flex;gap:5px;"><button type="button" class="sub-dl-btn" style="border:none;cursor:pointer;background:#e5b828;color:#0a0907;" onclick="kopSelectSub(\'' + dl + '\', this)">🎯 Usar en Video</button>' +
                  '<a class="sub-dl-btn" href="' + dl + '" title="Descarga directa de subtítulo .SRT">Descargar .SRT</a></div></div>' +
                  '<div class="sub-item-version">' + escH(s.version || '') + '</div></div>';
              }).join('');
              return '<div id="subs-' + uid + '" class="sub-vertical-menu"><div style="font-size:0.75rem; color:#fde68a; margin-bottom:8px; font-weight:bold;">Subtítulos en Español disponibles:</div>' + itemsHtml + '</div>';
            };
            document.querySelectorAll('.torrent-card').forEach(function(card, idx) {
              if (card.querySelector('.sub-vertical-menu')) return;
              const acts = card.querySelector('.actions-row') || card.querySelector('.actions') || card.querySelector('.kop-sc-actions');
              if (!acts) return;
              const sec = card.closest('#section-dmm') ? 'dmm' : (card.closest('#section-nyaa') ? 'nyaa' : 'direct');
              const uid = sec + '-late-' + (idx + 1);
              const btn = document.createElement('button');
              btn.type = 'button';
              btn.className = 'btn-sub-toggle kop-act-sec';
              btn.textContent = '🌩️ Yify (' + data.subtitles.length + ')';
              btn.onclick = function() { if (window.toggleSubs) window.toggleSubs(uid); };
              const subDivxBtn = acts.querySelector('.btn-subdivx');
              if (subDivxBtn) acts.insertBefore(btn, subDivxBtn); else acts.appendChild(btn);
              card.insertAdjacentHTML('beforeend', buildMenu(uid));
            });
          }
          if (window.initPlayBtns) window.initPlayBtns();
          if (data.done || attempts >= 22) {
            clearInterval(activePollTimer);
            activePollTimer = null;
            const ind = document.getElementById('bg-poll-indicator');
            if (ind) ind.remove();
          }
        })
        .catch(function() {
          if (attempts >= 22) { clearInterval(activePollTimer); activePollTimer = null; }
        });
    }, 850);
  }
  window.kopStartProgressiveSearch = startProgressiveSearch;

  function syncTermuxUserStore() {
    var contKey = kopProfileStorageKey('kop_continue');
    fetch('/api/kop/continue?limit=40&profile=' + encodeURIComponent(window.kopGetProfileId()), { headers: window.kopProfileHeaders() })
      .then(function(r) { return r.json(); })
      .then(function(data) {
        if (!data || !Array.isArray(data.items)) return;
        const merged = data.items.map(function(it) {
          var s = parseInt(it.season || 0, 10) || 0;
          var e = parseInt(it.episode || 0, 10) || 0;
          return {
            id: it.tmdb_id || it.item_key,
            item_key: it.item_key || '',
            tmdb_id: it.tmdb_id || '',
            title: it.title,
            query: it.query || it.title,
            poster: it.poster || '',
            year: (s > 0 && e > 0) ? ('T' + s + 'E' + e) : (it.year || 'Visto'),
            rating: 0,
            type: it.media_type || 'movie',
            season: s,
            episode: e,
            pos: Math.floor(it.position_sec || 0),
            dur: Math.floor(it.duration_sec || 0),
            stream_magnet: it.stream_magnet || '',
            audio_idx: it.audio_idx || 0,
            sub_mode: it.sub_mode || 'none',
            sub_mkv_idx: (typeof it.sub_mkv_idx === 'number') ? it.sub_mkv_idx : -1,
            sub_ext_url: it.sub_ext_url || '',
            sub_delay: it.sub_delay || 0,
            sub_style_idx: it.sub_style_idx || 0,
            remux_mode: (it.remux_mode === 0 || it.remux_mode === 1) ? it.remux_mode : 1,
            playback_rate: it.playback_rate || 1.0,
            use_rd: it.use_rd !== 0 ? 1 : 0,
            file_idx: (typeof it.file_idx === 'number') ? it.file_idx : -1,
            updated_at: it.updated_at || 0
          };
        });
        localStorage.setItem(contKey, JSON.stringify(merged.slice(0, 60)));
        if (typeof window.kopSetContinueHomeItems === 'function') {
          window.kopSetContinueHomeItems(data.items);
        }
      }).catch(function(){});

    fetch('/api/kop/watchlist')
      .then(function(r) { return r.json(); })
      .then(function(data) {
        if (!data || !Array.isArray(data.items) || !data.items.length) return;
        const local = JSON.parse(localStorage.getItem('kop_watchlist') || '[]');
        const seen = new Set(local.map(function(x) { return String(x.title || '').toLowerCase(); }));
        const merged = local.slice();
        data.items.forEach(function(it) {
          const k = String(it.title || '').toLowerCase();
          if (!seen.has(k)) {
            seen.add(k);
            merged.push({
              id: it.tmdb_id || it.item_key,
              title: it.title,
              poster: it.poster || '',
              year: it.year || '',
              rating: it.rating || 0,
              type: it.media_type || 'movie'
            });
          }
        });
        localStorage.setItem('kop_watchlist', JSON.stringify(merged.slice(0, 120)));
      }).catch(function(){});
  }

  function showKopToast(msg) {
    const t = document.getElementById('toast');
    if (t) {
      t.innerText = msg;
      t.style.display = 'block';
      setTimeout(function() { t.style.display = 'none'; }, 2800);
    }
  }

  window.toggleKopVaultAddForm = function() {
    const f = document.getElementById('kv-add-form');
    if (!f) return;
    f.style.display = f.style.display === 'none' ? 'flex' : 'none';
    if (f.style.display === 'flex') {
      const inp = document.getElementById('kv-add-title');
      if (inp) inp.focus();
    }
  };

  window.submitKopVaultAdd = function() {
    const tInp = document.getElementById('kv-add-title');
    const cSel = document.getElementById('kv-add-cat');
    const title = (tInp ? tInp.value : '').trim();
    const cat = cSel ? cSel.value : 'peliculas';
    if (!title) return;
    const subMap = { peliculas: '🎬 Película', series: '📺 Serie', novelas: '🌹 Novela', anime: '🎌 Anime' };
    fetch('/api/kop/vault/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: title,
        orig: title,
        cat: cat,
        sub: subMap[cat] || '🎬 Película',
        type: cat === 'peliculas' ? 'movie' : 'tv'
      })
    }).then(r => r.json()).then(d => {
      if (d && d.ok) {
        if (tInp) tInp.value = '';
        const f = document.getElementById('kv-add-form');
        if (f) f.style.display = 'none';
        showKopToast('✅ Guardado en Para Ver: ' + title);
        // Reload vault list cleanly in-place without full page reload
        fetch('/api/kop/vault').then(r => r.json()).then(vd => {
          const items = (vd && vd.items) ? vd.items : [];
          if (typeof window.kopReloadVaultList === 'function') {
            window.kopReloadVaultList(items);
          } else {
            const tEl = document.getElementById('kv-main-title');
            if (tEl) tEl.textContent = '🎥 PELÍCULAS PARA VER (' + items.length + ')';
          }
        }).catch(() => {});
      }
    }).catch(() => showKopToast('⚠️ Error guardando título'));
  };

  window.exportKopUserData = function() {
    fetch('/api/kop/user/export')
      .then(r => r.json())
      .then(data => {
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'kopstream_backup_' + new Date().toISOString().slice(0, 10) + '.json';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1500);
        showKopToast('⬇️ Backup JSON descargado');
      }).catch(() => showKopToast('⚠️ Error al exportar backup'));
  };

  window.importKopUserData = function(inputEl) {
    const file = inputEl && inputEl.files && inputEl.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = function() {
      try {
        const payload = JSON.parse(String(reader.result || '{}'));
        fetch('/api/kop/user/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        }).then(r => r.json()).then(d => {
          if (d && d.ok) {
            showKopToast(`✅ Importado: ${d.imported_watchlist || 0} lista · ${d.imported_history || 0} historial · ${d.imported_episodes || 0} eps`);
            setTimeout(() => location.reload(), 900);
          } else {
            showKopToast('⚠️ JSON no válido');
          }
        }).catch(() => showKopToast('⚠️ Error importando backup'));
      } catch(e) {
        showKopToast('⚠️ Archivo JSON dañado');
      }
    };
    reader.readAsText(file);
    inputEl.value = '';
  };

  window.openKopStatusModal = function() {
    const m = document.getElementById('kop-status-modal');
    if (m) m.style.display = 'flex';
    window.loadKopStatusData();
  };
  window.closeKopStatusModal = function() {
    const m = document.getElementById('kop-status-modal');
    if (m) m.style.display = 'none';
  };
  window.loadKopStatusData = function() {
    const body = document.getElementById('kop-status-body');
    if (!body) return;
    body.innerHTML = '<div style="text-align:center;padding:18px;color:#fde68a;">⏳ Consultando estado de fuentes...</div>';
    fetch('/api/status')
      .then(r => r.json())
      .then(d => {
        let html = '';
        html += `<div class="kop-status-row"><span><b>Versión</b></span><span style="color:#fde68a;font-weight:800;">KopStream ${d.version || 'v23'}</span></div>`;
        html += `<div class="kop-status-row"><span><b>Claves activas</b></span><span>TMDB ${d.keys?.tmdb ? '🟢' : '🔴'} · RD ${d.keys?.real_debrid ? '🟢' : '🔴'} · Groq IA ${d.keys?.groq ? '🟢' : '🟡'}</span></div>`;
        html += `<div class="kop-status-row"><span><b>Addons Stremio / TB</b></span><span style="color:#6ee7b7;font-weight:800;">${d.custom_addons_count || 0} activos</span></div>`;
        html += `<div class="kop-status-row"><span><b>WebStreamr Local</b></span><span style="color:${d.webstreamr_local ? '#34d399' : '#94a3b8'};font-weight:700;">${d.webstreamr_local ? '🟢 Activo (127.0.0.1:51546)' : '⚪ Inactivo'}</span></div>`;
        const tvRep = d.tv_report || {};
        const tvLiveTxt = d.tv_connected
          ? ('🟢 Conectada' + (tvRep.state === 'playing' && tvRep.title ? (' · ▶ ' + String(tvRep.title).slice(0, 22)) : ''))
          : '⚪ En espera';
        html += `<div class="kop-status-row"><span><b>Samsung TV (/tv)</b></span><span style="color:${d.tv_connected ? '#10b981' : '#fde68a'};font-weight:700;font-size:0.75rem;">${tvLiveTxt} · ${d.tv_url || 'http://IP:5000/tv'}</span></div>`;
        html += `<div class="kop-status-row"><span><b>Mirror DonTorrent</b></span><span style="color:#7dd3fc;font-size:0.74rem;">${d.mirrors?.dontorrent || '-'}</span></div>`;
        html += `<div class="kop-status-row"><span><b>FFmpeg / Probe Caché</b></span><span>${d.caches?.ffmpeg_sessions || 0} ses. · ${d.caches?.probe_cache || 0} probes</span></div>`;
        const srcs = d.sources || {};
        const names = Object.keys(srcs);
        if (names.length) {
          html += '<div style="margin-top:6px;font-weight:800;color:#fde68a;font-size:0.78rem;">Latencia por Fuente (sesión actual):</div>';
          names.forEach(n => {
            const s = srcs[n];
            const dot = s.last_ok ? '🟢' : '🔴';
            html += `<div class="kop-status-row"><span>${dot} <b>${n}</b></span><span style="color:#cbd5e1;">${s.last_latency_ms} ms · ${s.last_count} res.</span></div>`;
          });
        } else {
          html += '<div class="kop-status-row"><span>ℹ️ Realiza una búsqueda para medir latencias en vivo de cada fuente.</span></div>';
        }
        body.innerHTML = html;
      })
      .catch(() => {
        body.innerHTML = '<div style="color:#fca5a5;">Error consultando /api/status</div>';
      });
  };

  // === v22/v23 Universal Stremio / TorBox Addons Manager ===
  function _escAddonHtml(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function _setAddonsMsg(txt, isErr) {
    const el = document.getElementById('kop-addons-msg');
    if (!el) return;
    if (!txt) { el.style.display = 'none'; return; }
    el.textContent = txt;
    el.style.display = 'block';
    el.style.background = isErr ? 'rgba(239,68,68,0.16)' : 'rgba(16,185,129,0.14)';
    el.style.borderColor = isErr ? 'rgba(248,113,113,0.4)' : 'rgba(52,211,153,0.35)';
    el.style.color = isErr ? '#fca5a5' : '#a7f3d0';
  }
  function _getUnifiedAddons(allAddons, addons) {
    if (Array.isArray(allAddons) && allAddons.length) return allAddons;
    if (Array.isArray(window._kopAllAddonsCache) && window._kopAllAddonsCache.length && !allAddons) return window._kopAllAddonsCache;
    return Array.isArray(addons) ? addons : [];
  }

  function _updateAddonCountBadges(addons, legacy, allAddons) {
    const unified = _getUnifiedAddons(allAddons, addons);
    if (typeof window._kopSyncAddonOrderCache === 'function') {
      window._kopSyncAddonOrderCache(addons, legacy, unified);
    }
    const active = unified.filter(a => a && a.enabled).length;
    document.querySelectorAll('.kop-addons-badge-cnt, .kop-addons-badge-cnt-txt').forEach(el => { el.textContent = String(active); });
    const pill = document.getElementById('kop-addons-modal-cnt');
    if (pill) pill.textContent = active + '/' + unified.length + ' activos';
    if (window.renderKopHdrQuickAddons) window.renderKopHdrQuickAddons(unified);
  }

  window.jumpToAddonFromMenu = function(addonName) {
    window.closeKopHdrMenu();
    const normFn = window._kopNormalizeAddonKey || (s => String(s || '').trim().toLowerCase());
    const targetNorm = normFn(addonName);
    const scopes = [
      { id: 'section-direct', tab: 'direct' },
      { id: 'section-dmm', tab: 'dmm' },
      { id: 'section-nyaa', tab: 'nyaa' }
    ];
    for (let i = 0; i < scopes.length; i++) {
      const sec = document.getElementById(scopes[i].id);
      if (!sec) continue;
      const tabs = Array.from(sec.querySelectorAll('.kop-addon-tab'));
      const match = tabs.find(t => {
        const k = t.dataset.addonKey || '';
        if (k === '__all__') return false;
        const kn = normFn(k);
        return kn === targetNorm || kn.indexOf(targetNorm) === 0 || k.toLowerCase().indexOf(targetNorm) === 0;
      });
      if (match) {
        if (typeof switchSectionTab === 'function') switchSectionTab(scopes[i].tab);
        window.selectAddonTab(scopes[i].id, match.dataset.addonKey);
        match.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
        return;
      }
    }
    window.openKopAddonsModal('order');
  };

  window.renderKopHdrQuickAddons = function(allAddons) {
    const box = document.getElementById('kop-hdr-addons-quick');
    if (!box) return;
    const list = Array.isArray(allAddons) ? allAddons : (window._kopAllAddonsCache || []);
    const enabledList = list.filter(a => a && a.enabled);
    if (!enabledList.length) {
      box.innerHTML = '<div class="kop-hdr-quick-empty">Sin addons activos</div>';
      return;
    }
    box.innerHTML = enabledList.map((a, idx) => {
      const safeId = _escAddonHtml(a.id);
      const safeName = _escAddonHtml(a.name);
      const isFirst = idx === 0;
      const isLast = idx === enabledList.length - 1;
      return `<div class="kop-hdr-quick-row ${idx === 0 ? 'is-top' : ''} ${a.is_builtin ? 'is-base' : ''}">
        <button type="button" class="kop-hdr-q-pick" onclick="jumpToAddonFromMenu('${safeName.replace(/'/g, "\\'")}')" title="Ver resultados de ${safeName}">
          <span class="kop-hdr-q-rank">#${idx + 1}</span>
          <span class="kop-hdr-q-name">${safeName}</span>
        </button>
        <button type="button" class="kop-hdr-q-mv" onclick="moveKopAddon('${safeId}','up',event,true)" ${isFirst ? 'disabled' : ''} aria-label="Subir ${safeName}" title="Subir prioridad">▲</button>
        <button type="button" class="kop-hdr-q-mv" onclick="moveKopAddon('${safeId}','down',event,true)" ${isLast ? 'disabled' : ''} aria-label="Bajar ${safeName}" title="Bajar prioridad">▼</button>
      </div>`;
    }).join('');
  };

  window._kopAddonsActiveTab = 'order';
  window.switchKopAddonsTab = function(tab) {
    const next = (tab === 'manage') ? 'manage' : 'order';
    window._kopAddonsActiveTab = next;
    const pOrd = document.getElementById('kop-addons-pane-order');
    const pMan = document.getElementById('kop-addons-pane-manage');
    const tOrd = document.getElementById('kop-addons-tab-order');
    const tMan = document.getElementById('kop-addons-tab-manage');
    if (pOrd) pOrd.style.display = (next === 'order') ? 'block' : 'none';
    if (pMan) pMan.style.display = (next === 'manage') ? 'block' : 'none';
    if (tOrd) { tOrd.classList.toggle('active', next === 'order'); tOrd.setAttribute('aria-selected', next === 'order' ? 'true' : 'false'); }
    if (tMan) { tMan.classList.toggle('active', next === 'manage'); tMan.setAttribute('aria-selected', next === 'manage' ? 'true' : 'false'); }
  };

  function _commitUnifiedOrder(newList, msgTxt) {
    const ids = newList.map(x => x.id);
    const customOnly = newList.filter(x => !x.is_builtin);
    _renderKopAddonsList(customOnly, window._kopLegacyAddons, newList);
    if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
    fetch('/api/kop/addons/reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ order: ids })
    })
      .then(r => r.json())
      .then(d => {
        if (d && d.ok) {
          _renderKopAddonsList(d.addons || customOnly, window._kopLegacyAddons, d.all_addons || newList);
          if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
          if (msgTxt) _setAddonsMsg(msgTxt, false);
        }
      })
      .catch(function(){});
  }

  function _bindKopOrderDrag(box) {
    if (!box || box.dataset.kopDragBound) return;
    box.dataset.kopDragBound = '1';
    let dragId = null;
    let dragRow = null;
    let dropTargetRow = null;
    let dropAfter = false;

    const clearDropMarks = () => {
      box.querySelectorAll('.kop-order-row').forEach(r => {
        r.classList.remove('is-dragging', 'is-drop-above', 'is-drop-below');
      });
    };

    box.addEventListener('pointerdown', function(ev) {
      const grip = ev.target.closest('.kop-ord-grip');
      if (!grip) return;
      const row = grip.closest('.kop-order-row');
      if (!row || !row.dataset.addonId) return;
      ev.preventDefault();
      dragId = row.dataset.addonId;
      dragRow = row;
      dropTargetRow = null;
      dropAfter = false;
      row.classList.add('is-dragging');
      try { grip.setPointerCapture(ev.pointerId); } catch(e) {}

      const onMove = (mv) => {
        if (!dragRow) return;
        mv.preventDefault();
        const y = mv.clientY;
        const rows = Array.from(box.querySelectorAll('.kop-order-row'));
        rows.forEach(r => r.classList.remove('is-drop-above', 'is-drop-below'));
        let best = null;
        let bestDist = Infinity;
        let after = false;
        for (let i = 0; i < rows.length; i++) {
          const r = rows[i];
          if (r === dragRow) continue;
          const rect = r.getBoundingClientRect();
          const mid = rect.top + rect.height / 2;
          const dist = Math.abs(y - mid);
          if (dist < bestDist) {
            bestDist = dist;
            best = r;
            after = y > mid;
          }
        }
        dropTargetRow = best;
        dropAfter = after;
        if (best) best.classList.add(after ? 'is-drop-below' : 'is-drop-above');
      };

      const onEnd = () => {
        window.removeEventListener('pointermove', onMove);
        window.removeEventListener('pointerup', onEnd);
        window.removeEventListener('pointercancel', onEnd);
        const curDragId = dragId;
        const targetId = dropTargetRow ? dropTargetRow.dataset.addonId : null;
        const putAfter = dropAfter;
        dragId = null;
        dragRow = null;
        dropTargetRow = null;
        clearDropMarks();
        if (!curDragId || !targetId || curDragId === targetId) return;
        const list = (window._kopAllAddonsCache || []).slice();
        const fromIdx = list.findIndex(x => x.id === curDragId);
        if (fromIdx < 0) return;
        const moved = list.splice(fromIdx, 1)[0];
        let toIdx = list.findIndex(x => x.id === targetId);
        if (toIdx < 0) return;
        if (putAfter) toIdx += 1;
        list.splice(toIdx, 0, moved);
        _commitUnifiedOrder(list, '✅ Orden actualizado.');
      };

      window.addEventListener('pointermove', onMove, { passive: false });
      window.addEventListener('pointerup', onEnd);
      window.addEventListener('pointercancel', onEnd);
    });
  }

  function _renderKopOrderList(allAddons) {
    const box = document.getElementById('kop-addons-order-list');
    if (!box) return;
    _bindKopOrderDrag(box);
    if (!allAddons || !allAddons.length) {
      box.innerHTML = '<div class="kop-status-row"><span>No hay addons cargados.</span></div>';
      return;
    }
    const total = allAddons.length;
    box.innerHTML = allAddons.map((a, idx) => {
      const on = !!a.enabled;
      const safeId = _escAddonHtml(a.id);
      const safeName = _escAddonHtml(a.name);
      const safeSub = _escAddonHtml(a.masked_url || '');
      const isFirst = idx === 0;
      const isLast = idx === total - 1;
      const tagCls = a.is_builtin ? 'is-page' : 'is-custom';
      const tagTxt = a.is_builtin ? 'Página' : 'Addon';
      return `<div class="kop-order-row ${on ? '' : 'is-off'} ${idx === 0 && on ? 'is-top' : ''}" data-addon-id="${safeId}">
        <span class="kop-ord-grip" title="Arrastra para reordenar" aria-hidden="true">⠿</span>
        <span class="kop-ord-rank">#${idx + 1}</span>
        <div class="kop-ord-main">
          <div class="kop-ord-name-line">
            <span class="kop-ord-name">${safeName}</span>
          </div>
          <div class="kop-ord-meta">
            <span class="kop-ord-tag ${tagCls}">${tagTxt}</span>
            <span class="kop-ord-sub">${safeSub}</span>
          </div>
        </div>
        <button type="button" class="kop-ord-toggle ${on ? 'on' : 'off'}" onclick="toggleKopAddon('${safeId}')" title="${on ? 'Pausar fuente' : 'Activar fuente'}">${on ? 'ON' : 'OFF'}</button>
        <div class="kop-ord-btns">
          <button type="button" class="kop-ord-mv" onclick="moveKopAddon('${safeId}','up',event)" ${isFirst ? 'disabled' : ''} aria-label="Subir ${safeName}" title="Subir">▲</button>
          <button type="button" class="kop-ord-mv" onclick="moveKopAddon('${safeId}','down',event)" ${isLast ? 'disabled' : ''} aria-label="Bajar ${safeName}" title="Bajar">▼</button>
          <button type="button" class="kop-ord-mv" onclick="moveKopAddon('${safeId}','top',event)" ${isFirst ? 'disabled' : ''} aria-label="Enviar ${safeName} al #1" title="Poner #1">⤒</button>
        </div>
      </div>`;
    }).join('');
  }

  function _renderKopAddonsList(addons, legacy, allAddons) {
    const unified = _getUnifiedAddons(allAddons, addons);
    _updateAddonCountBadges(addons, legacy, unified);
    _renderKopOrderList(unified);

    const box = document.getElementById('kop-addons-list');
    if (!box) return;
    const customList = Array.isArray(addons) ? addons : unified.filter(a => !a.is_builtin);
    if (!customList.length) {
      box.innerHTML = '<div class="kop-status-row"><span>Aún no tienes addons personalizados. Pega arriba tus enlaces Stremio / TorBox para añadirlos.</span></div>';
      return;
    }
    box.innerHTML = customList.map((a) => {
      const on = !!a.enabled;
      const safeId = _escAddonHtml(a.id);
      const safeName = _escAddonHtml(a.name);
      const prio = a.priority || 1;
      return `<div class="kop-addon-card ${on ? '' : 'is-off'} ${prio === 1 && on ? 'is-top' : ''}" id="kop-addon-card-${safeId}">
        <div class="kop-addon-top">
          <div style="min-width:0;flex:1;">
            <div class="kop-addon-name-row">
              <span class="kop-addon-rank">#${prio}</span>
              <div class="kop-addon-name">${on ? '🟢' : '⚪'} ${safeName}</div>
            </div>
            <div class="kop-addon-url">${_escAddonHtml(a.masked_url)}</div>
          </div>
        </div>
        <div class="kop-addon-actions">
          <button type="button" class="kop-addon-act ${on ? 'on' : 'off'}" onclick="toggleKopAddon('${safeId}')">${on ? 'ON ✓' : 'PAUSADO'}</button>
          <button type="button" class="kop-addon-act" onclick="testKopAddon('${safeId}', this)">⚡ Probar</button>
          <button type="button" class="kop-addon-act" onclick="openRenameKopAddon('${safeId}')">✏️ Nombre</button>
          <span class="kop-addon-ping" id="kop-addon-ping-${safeId}"></span>
          <button type="button" class="kop-addon-act del" onclick="deleteKopAddon('${safeId}')" aria-label="Eliminar ${safeName}">🗑️</button>
        </div>
        <div class="kop-addon-rename-row" id="kop-addon-rn-${safeId}" style="display:none;">
          <input type="text" id="kop-addon-rn-inp-${safeId}" value="${safeName}" placeholder="Nuevo nombre">
          <button type="button" class="kop-addon-act on" onclick="saveRenameKopAddon('${safeId}')">Guardar</button>
        </div>
      </div>`;
    }).join('');
  }

  window.moveKopAddon = async function(id, direction, ev, enabledOnly) {
    if (ev) ev.stopPropagation();
    const list = Array.isArray(window._kopAllAddonsCache) ? window._kopAllAddonsCache.slice() : [];
    const idx = list.findIndex(x => x.id === id);
    let payload = { id: id, direction: direction };
    if (idx >= 0) {
      if (enabledOnly && (direction === 'up' || direction === 'down')) {
        let targetIdx = -1;
        if (direction === 'up') {
          for (let j = idx - 1; j >= 0; j--) { if (list[j] && list[j].enabled) { targetIdx = j; break; } }
        } else {
          for (let j = idx + 1; j < list.length; j++) { if (list[j] && list[j].enabled) { targetIdx = j; break; } }
        }
        if (targetIdx >= 0) {
          const tmp = list[targetIdx]; list[targetIdx] = list[idx]; list[idx] = tmp;
          payload = { order: list.map(x => x.id) };
        } else {
          return;
        }
      } else if (direction === 'up' && idx > 0) {
        const tmp = list[idx - 1]; list[idx - 1] = list[idx]; list[idx] = tmp;
        payload = { order: list.map(x => x.id) };
      } else if (direction === 'down' && idx < list.length - 1) {
        const tmp = list[idx + 1]; list[idx + 1] = list[idx]; list[idx] = tmp;
        payload = { order: list.map(x => x.id) };
      } else if (direction === 'top' && idx > 0) {
        const item = list.splice(idx, 1)[0];
        list.unshift(item);
        payload = { order: list.map(x => x.id) };
      }
      const customOnly = list.filter(x => !x.is_builtin);
      _renderKopAddonsList(customOnly, window._kopLegacyAddons, list);
      if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
    }
    try {
      const r = await fetch('/api/kop/addons/reorder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const d = await r.json();
      if (d && d.ok && Array.isArray(d.all_addons || d.addons)) {
        _renderKopAddonsList(d.addons || [], window._kopLegacyAddons, d.all_addons || d.addons);
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        _setAddonsMsg('✅ Prioridad actualizada.', false);
      }
    } catch(e) {}
  };

  window.resetKopAddonOrder = async function() {
    try {
      const r = await fetch('/api/kop/addons/reorder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reset: true })
      });
      const d = await r.json();
      if (d && d.ok) {
        _renderKopAddonsList(d.addons || [], window._kopLegacyAddons, d.all_addons || d.addons);
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        _setAddonsMsg('↺ Orden restablecido al orden base.', false);
      }
    } catch(e) {}
  };

  window.openKopAddonsModal = function(tab) {
    const m = document.getElementById('kop-addons-modal');
    if (m) m.style.display = 'flex';
    _setAddonsMsg('');
    window.switchKopAddonsTab(tab === 'manage' ? 'manage' : 'order');
    window.loadKopAddonsList();
  };
  window.closeKopAddonsModal = function() {
    const m = document.getElementById('kop-addons-modal');
    if (m) m.style.display = 'none';
  };
  window.loadKopAddonsList = function() {
    const oBox = document.getElementById('kop-addons-order-list');
    if (oBox && (!window._kopAllAddonsCache || !window._kopAllAddonsCache.length)) {
      oBox.innerHTML = '<div style="text-align:center;padding:16px;color:#fde68a;">⏳ Cargando addons...</div>';
    }
    fetch('/api/kop/addons')
      .then(r => r.json())
      .then(d => {
        if (d && d.ok) {
          _renderKopAddonsList(d.addons || [], d.legacy || null, d.all_addons || d.addons || []);
          if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        }
      })
      .catch(() => {
        if (oBox) oBox.innerHTML = '<div style="color:#fca5a5;">Error cargando addons</div>';
      });
  };
  window.pasteKopAddonsClipboard = async function() {
    const ta = document.getElementById('kop-addons-bulk-inp');
    if (!ta) return;
    try {
      const txt = await navigator.clipboard.readText();
      if (txt && txt.trim()) {
        ta.value = ta.value.trim() ? (ta.value.trim() + '\n' + txt.trim()) : txt.trim();
        ta.focus();
        _setAddonsMsg('📋 Enlace(s) pegados. Pulsa "Añadir Addon(s)" para guardar.', false);
      } else {
        _setAddonsMsg('El portapapeles está vacío.', true);
      }
    } catch(e) {
      ta.focus();
      _setAddonsMsg('Mantén pulsado dentro del cuadro y elige "Pegar".', false);
    }
  };
  window.submitKopAddonsBulk = async function() {
    const ta = document.getElementById('kop-addons-bulk-inp');
    const nm = document.getElementById('kop-addons-name-inp');
    const btn = document.getElementById('kop-addons-submit-btn');
    const raw = (ta ? ta.value : '').trim();
    if (!raw) {
      _setAddonsMsg('Pega al menos un enlace manifest.json o stremio://', true);
      return;
    }
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Detectando...'; }
    _setAddonsMsg('Consultando manifest.json de tus addons...', false);
    try {
      const r = await fetch('/api/kop/addons', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ urls: raw, name: nm ? nm.value.trim() : '' })
      });
      const d = await r.json();
      if (d && d.ok) {
        if (ta) ta.value = '';
        if (nm) nm.value = '';
        _renderKopAddonsList(d.addons || [], window._kopLegacyAddons, d.all_addons || d.addons || []);
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        const nAdd = (d.added || []).length;
        const nSkip = (d.skipped || []).length;
        _setAddonsMsg(`✅ Añadidos: ${nAdd}` + (nSkip ? ` · Omitidos/duplicados: ${nSkip}` : '') + '. Ya disponibles en "Ordenar todos".', false);
      } else {
        _setAddonsMsg((d && d.msg) || 'No se pudieron añadir los enlaces.', true);
      }
    } catch(e) {
      _setAddonsMsg('Error de red al guardar addons.', true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '➕ Añadir Addon(s)'; }
    }
  };
  window.toggleKopAddon = async function(id) {
    try {
      const r = await fetch('/api/kop/addons/' + encodeURIComponent(id) + '/toggle', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      const d = await r.json();
      if (d && d.ok) {
        _renderKopAddonsList(d.addons || [], window._kopLegacyAddons, d.all_addons || d.addons || []);
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        _setAddonsMsg(d.enabled ? '🟢 Fuente activada.' : '⚪ Fuente pausada.', false);
      }
    } catch(e) {}
  };
  window.testKopAddon = async function(id, btn) {
    const pingEl = document.getElementById('kop-addon-ping-' + id);
    if (btn) { btn.disabled = true; btn.textContent = '⏳...'; }
    if (pingEl) { pingEl.textContent = 'Probando...'; pingEl.style.color = '#fde68a'; }
    try {
      const r = await fetch('/api/kop/addons/' + encodeURIComponent(id) + '/test', { method: 'POST' });
      const d = await r.json();
      if (pingEl) {
        if (d && d.ok) {
          pingEl.textContent = `🟢 ${d.latency_ms} ms`;
          pingEl.style.color = '#6ee7b7';
        } else {
          pingEl.textContent = `🔴 ${(d && d.error) || 'Error'}`;
          pingEl.style.color = '#fca5a5';
        }
      }
    } catch(e) {
      if (pingEl) { pingEl.textContent = '🔴 Error'; pingEl.style.color = '#fca5a5'; }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '⚡ Probar'; }
    }
  };
  window.openRenameKopAddon = function(id) {
    const row = document.getElementById('kop-addon-rn-' + id);
    if (!row) return;
    row.style.display = row.style.display === 'none' ? 'flex' : 'none';
    const inp = document.getElementById('kop-addon-rn-inp-' + id);
    if (row.style.display === 'flex' && inp) inp.focus();
  };
  window.saveRenameKopAddon = async function(id) {
    const inp = document.getElementById('kop-addon-rn-inp-' + id);
    const val = inp ? inp.value.trim() : '';
    if (!val) return;
    try {
      const r = await fetch('/api/kop/addons/' + encodeURIComponent(id) + '/rename', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: val })
      });
      const d = await r.json();
      if (d && d.ok) {
        _renderKopAddonsList(d.addons || [], window._kopLegacyAddons, d.all_addons || d.addons || []);
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        _setAddonsMsg(`✏️ Renombrado a "${d.name}".`, false);
      }
    } catch(e) {}
  };
  window.deleteKopAddon = async function(id) {
    try {
      const r = await fetch('/api/kop/addons/' + encodeURIComponent(id) + '/delete', { method: 'POST' });
      const d = await r.json();
      if (d && d.ok) {
        _renderKopAddonsList(d.addons || [], window._kopLegacyAddons, d.all_addons || d.addons || []);
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        _setAddonsMsg('🗑️ Addon eliminado.', false);
      }
    } catch(e) {}
  };
  function refreshKopAddonsBadge() {
    fetch('/api/kop/addons')
      .then(r => r.json())
      .then(d => {
        if (d && d.ok) {
          _updateAddonCountBadges(d.addons || [], d.legacy || null, d.all_addons || d.addons || []);
          if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        }
      })
      .catch(function(){});
  }
  window.refreshKopAddonsBadge = refreshKopAddonsBadge;

  function setupNextEpisode() {
    const pg = window.__KOP_PAGE__ || {};
    if (!pg.next_ep_url || !pg.next_ep_label) return;
    if (document.getElementById('kop-next-ep-fab')) return;
    const btn = document.createElement('button');
    btn.id = 'kop-next-ep-fab';
    btn.type = 'button';
    btn.className = 'kop-next-ep-fab';
    btn.innerHTML = '<span>▶ Siguiente: ' + pg.next_ep_label + '</span>';
    btn.addEventListener('click', function() {
      if (window.triggerSearchLoading) window.triggerSearchLoading(pg.next_ep_label);
      window.location.href = pg.next_ep_url;
    });
    document.body.appendChild(btn);

    // Lightweight JSON prefetch after 8s idle so switching episodes is instant
    setTimeout(function() {
      const apiUrl = pg.next_ep_url.replace(/^\/\?/, '/api/search?');
      fetch(apiUrl, { headers: { 'X-Kop-Prefetch': '1' } }).catch(function(){});
    }, 8000);
  }

  function restorePreferredTab() {
    try {
      const saved = localStorage.getItem('kop_saved_tab');
      if (!saved || typeof switchSectionTab !== 'function') return;
      const cntMap = {
        dmm: parseInt(document.querySelector('#tab-btn-dmm .tab-count')?.textContent || '0', 10),
        direct: parseInt(document.getElementById('direct-tab-count')?.textContent || '0', 10),
        nyaa: parseInt(document.getElementById('nyaa-tab-count')?.textContent || '0', 10)
      };
      if ((cntMap[saved] || 0) > 0) switchSectionTab(saved);
    } catch(e) {}
  }

  function setupPlayerTouchGestures() {
    const video = document.getElementById('kop-tv-video');
    if (!video || video.dataset.kopGesturesReady) return;
    video.dataset.kopGesturesReady = '1';
    const wrap = video.parentElement;
    if (!wrap) return;
    wrap.classList.add('wp-video-wrap');

    let hud = document.getElementById('kop-gesture-hud');
    if (!hud) {
      hud = document.createElement('div');
      hud.id = 'kop-gesture-hud';
      hud.className = 'kop-gesture-hud';
      wrap.appendChild(hud);
    }
    let unlockBtn = document.getElementById('kop-lock-unlock-btn');
    if (!unlockBtn) {
      unlockBtn = document.createElement('button');
      unlockBtn.id = 'kop-lock-unlock-btn';
      unlockBtn.type = 'button';
      unlockBtn.className = 'kop-lock-unlock-btn';
      unlockBtn.textContent = '🔓 Desbloquear';
      unlockBtn.addEventListener('click', function(e) {
        e.stopPropagation();
        window.kopTvToggleLock(false);
      });
      wrap.appendChild(unlockBtn);
    }

    let hudTimer = null;
    function showHud(msg) {
      hud.textContent = msg;
      hud.classList.add('show');
      clearTimeout(hudTimer);
      hudTimer = setTimeout(function() { hud.classList.remove('show'); }, 900);
    }

    const speeds = [1.0, 1.25, 1.5, 2.0];
    let speedIdx = 0;
    window.kopTvCycleSpeed = function() {
      speedIdx = (speedIdx + 1) % speeds.length;
      const r = speeds[speedIdx];
      video.playbackRate = r;
      if (typeof kopDirectAuxAudio !== 'undefined' && kopDirectAuxAudio) {
        try { kopDirectAuxAudio.playbackRate = r; } catch(e){}
      }
      const b = document.getElementById('kop-tv-speed-btn');
      if (b) b.textContent = '⏩ ' + r + 'x';
      showHud('Velocidad ' + r + 'x');
      if (typeof window.kopSavePlaybackState === 'function') {
        try { window.kopSavePlaybackState(true); } catch(e){}
      }
    };
    window.kopTvToggleSharp = function() {
      if (typeof window.kopCycleImgProfile === 'function') {
        window.kopCycleImgProfile();
        return;
      }
      const on = video.classList.toggle('kop-sharp-on');
      const b = document.getElementById('kop-tv-sharp-btn');
      if (b) b.textContent = on ? '✨ Imagen: Cine' : '✨ Imagen: Original';
      showHud(on ? '✨ Nitidez activada' : 'Imagen Original');
    };
    window.kopTvToggleLock = function(forceState) {
      const ov = document.getElementById('kop-tv-modal') || wrap.closest('.wp-modal');
      if (!ov) return;
      const next = (typeof forceState === 'boolean') ? forceState : !ov.classList.contains('kop-locked');
      ov.classList.toggle('kop-locked', next);
      showHud(next ? '🔒 Pantalla bloqueada' : '🔓 Desbloqueada');
    };

    let lastTapTime = 0;
    let lastTapSide = '';
    let dtapAcc = 0;
    let dtapSide = '';
    let dtapResetTimer = null;
    function triggerDtapRipple(side, totalSec) {
      const el = document.getElementById(side === 'left' ? 'kop-dtap-left' : 'kop-dtap-right');
      if (!el) return;
      const lbl = el.querySelector('.kop-dtap-lbl');
      if (lbl) lbl.textContent = side === 'left' ? ('« ' + Math.abs(totalSec) + 's') : (Math.abs(totalSec) + 's »');
      el.classList.remove('is-pop');
      void el.offsetWidth;
      el.classList.add('is-pop');
    }
    let touchStartY = 0;
    let touchStartX = 0;
    let touchMode = '';
    let startVal = 1.0;
    let brightness = 1.0;

    wrap.addEventListener('touchstart', function(ev) {
      const ov = document.getElementById('kop-tv-modal') || wrap.closest('.wp-modal');
      if (ov && ov.classList.contains('kop-locked')) return;
      if (!ev.touches || ev.touches.length !== 1) return;
      const t = ev.touches[0];
      const rect = wrap.getBoundingClientRect();
      touchStartX = t.clientX;
      touchStartY = t.clientY;
      touchMode = '';
      const relX = (t.clientX - rect.left) / (rect.width || 1);
      const side = relX < 0.38 ? 'left' : (relX > 0.62 ? 'right' : 'center');
      const now = Date.now();
      if (side !== 'center' && side === lastTapSide && (now - lastTapTime) < 340) {
        ev.preventDefault();
        const delta = side === 'left' ? -10 : 10;
        if (dtapSide === side) dtapAcc += delta;
        else { dtapSide = side; dtapAcc = delta; }
        clearTimeout(dtapResetTimer);
        dtapResetTimer = setTimeout(function() { dtapAcc = 0; dtapSide = ''; }, 750);
        if (typeof window.kopTvSeek === 'function') window.kopTvSeek(delta);
        else video.currentTime = Math.max(0, (video.currentTime || 0) + delta);
        triggerDtapRipple(side, dtapAcc);
        lastTapTime = now;
        return;
      }
      lastTapTime = now;
      lastTapSide = side;
      startVal = side === 'left' ? brightness : (video.volume || 1);
    }, { passive: false });

    wrap.addEventListener('touchmove', function(ev) {
      const ov = document.getElementById('kop-tv-modal') || wrap.closest('.wp-modal');
      if (ov && ov.classList.contains('kop-locked')) return;
      if (!ev.touches || ev.touches.length !== 1) return;
      const t = ev.touches[0];
      const dy = touchStartY - t.clientY;
      const dx = Math.abs(t.clientX - touchStartX);
      if (!touchMode && Math.abs(dy) > 18 && Math.abs(dy) > dx * 1.3) {
        const rect = wrap.getBoundingClientRect();
        touchMode = (touchStartX - rect.left) < rect.width / 2 ? 'bright' : 'vol';
      }
      if (touchMode === 'bright') {
        ev.preventDefault();
        brightness = Math.max(0.35, Math.min(1.65, startVal + dy / 220));
        if (Math.abs(brightness - 1.0) > 0.02) {
          video.style.setProperty('--kop-vid-bright', brightness.toFixed(2));
          video.classList.add('kop-bright-adj');
        } else {
          video.classList.remove('kop-bright-adj');
          video.style.removeProperty('--kop-vid-bright');
        }
        if (typeof window.kopFxSyncBrightness === 'function') window.kopFxSyncBrightness(brightness);
        showHud('☀️ Brillo ' + Math.round(brightness * 100) + '%');
      } else if (touchMode === 'vol') {
        ev.preventDefault();
        const vol = Math.max(0, Math.min(1, startVal + dy / 220));
        video.volume = vol;
        showHud('🔊 Volumen ' + Math.round(vol * 100) + '%');
      }
    }, { passive: false });

    setInterval(function() {
      if (video.paused || typeof window.kopSaveContinue !== 'function') return;
      const realPos = (typeof kopTvRemux !== 'undefined' && kopTvRemux) ? ((typeof kopTvOffset !== 'undefined' ? kopTvOffset : 0) + (video.currentTime || 0)) : (video.currentTime || 0);
      const realDur = (typeof kopTvTotalDur !== 'undefined' && kopTvTotalDur > 0) ? kopTvTotalDur : (isFinite(video.duration) ? video.duration : 0);
      if (realPos > 15) {
        window.kopSaveContinue('', realPos, realDur);
      }
    }, 15000);
  }

  window.addEventListener('pagehide', function() {
    if (typeof window.kopSavePlaybackState === 'function') {
      try { window.kopSavePlaybackState(true); } catch(e){}
    }
  });
  document.addEventListener('visibilitychange', function() {
    if (document.visibilityState === 'hidden' && typeof window.kopSavePlaybackState === 'function') {
      try { window.kopSavePlaybackState(true); } catch(e){}
    }
  });

  /* === v50.18: CONTINUAR VIENDO EN PÁGINA DE INICIO (ESTILO NETFLIX / STREMIO + RESUME DIRECTO) === */
  var _kopCwItems = [];
  var _kopCwOpen = false;

  function _cwEsc(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function _cwUpdateProfileLabel() {
    var pBtn = document.getElementById('kop-cw-profile-btn');
    if (!pBtn) return;
    var pid = window.kopGetProfileId();
    if (pid === 'owner') {
      pBtn.textContent = '🏠 Principal / TV';
      pBtn.title = 'Sincronizado con el servidor principal y Samsung TV. Toca para usar perfil independiente de este dispositivo.';
    } else {
      pBtn.textContent = '📱 Este dispositivo';
      pBtn.title = 'Progreso independiente de este móvil. Toca para sincronizar con el perfil Principal / TV.';
    }
  }

  window.kopToggleProfileMode = function() {
    var cur = window.kopGetProfileId();
    var nextMode = (cur === 'owner') ? 'device' : 'owner';
    try { localStorage.setItem('kop_profile_mode', nextMode); } catch(e) {}
    _cwUpdateProfileLabel();
    kopTvToast(nextMode === 'owner' ? '🏠 Sincronizado con Principal / TV' : '📱 Progreso independiente de este dispositivo', 2400);
    window.kopLoadContinueHome(true);
  };

  function _cwBuildFallbackLocalItems() {
    var map = kopGetLocalPlaybackMap();
    var arr = Object.keys(map).map(function(k) { return map[k]; }).filter(function(x) {
      return x && x.title && ((x.position_sec || 0) >= 5 || x.stream_magnet);
    });
    arr.sort(function(a, b) { return (b.updated_at || 0) - (a.updated_at || 0); });
    return arr.slice(0, 30);
  }

  window.kopSetContinueHomeItems = function(items) {
    var list = Array.isArray(items) ? items.slice() : [];
    // Merge any unsynced local playback_sessions for current profile
    var loc = _cwBuildFallbackLocalItems();
    var seen = {};
    list.forEach(function(it) { if (it && it.item_key) seen[it.item_key] = true; });
    loc.forEach(function(l) {
      if (l && l.item_key && !seen[l.item_key]) {
        seen[l.item_key] = true;
        list.push(l);
      }
    });
    list.sort(function(a, b) { return (b.updated_at || 0) - (a.updated_at || 0); });
    _kopCwItems = list;

    var badge = document.getElementById('kop-cw-home-badge');
    if (badge) {
      if (_kopCwItems.length > 0) {
        badge.textContent = String(_kopCwItems.length);
        badge.style.display = 'inline-flex';
      } else {
        badge.style.display = 'none';
      }
    }
    _cwUpdateProfileLabel();
    if (_kopCwOpen) window.kopRenderContinueHome();
  };

  window.kopLoadContinueHome = function(silent) {
    _cwUpdateProfileLabel();
    var listEl = document.getElementById('kop-cw-list');
    if (_kopCwOpen && listEl && !silent && !_kopCwItems.length) {
      listEl.innerHTML = '<div class="kop-cw-empty">⏳ Cargando tu progreso...</div>';
    }
    fetch('/api/kop/continue?limit=30&profile=' + encodeURIComponent(window.kopGetProfileId()), {
      headers: window.kopProfileHeaders()
    })
      .then(function(r) { return r.json(); })
      .then(function(d) {
        window.kopSetContinueHomeItems((d && Array.isArray(d.items)) ? d.items : []);
      })
      .catch(function() {
        window.kopSetContinueHomeItems(_cwBuildFallbackLocalItems());
      });
  };

  window.kopRenderContinueHome = function() {
    var listEl = document.getElementById('kop-cw-list');
    if (!listEl) return;
    _cwUpdateProfileLabel();
    if (!_kopCwItems.length) {
      listEl.innerHTML = '<div class="kop-cw-empty">Aún no tienes títulos pendientes aquí.<br>Cuando salgas de una película o serie antes de terminarla, aparecerá aquí para reanudar al segundo exacto.</div>';
      return;
    }
    var html = '';
    for (var i = 0; i < _kopCwItems.length; i++) {
      var it = _kopCwItems[i];
      var pos = Math.max(0, Math.floor(it.position_sec || 0));
      var dur = Math.max(0, Math.floor(it.duration_sec || 0));
      var pct = dur > 0 ? Math.min(100, Math.max(2, Math.round((pos / dur) * 100))) : (pos > 0 ? 15 : 0);
      var remMin = (dur > pos) ? Math.max(1, Math.ceil((dur - pos) / 60)) : 0;
      var posTxt = kopFmtTime(pos);
      var remTxt = remMin > 0 ? (remMin + 'm rest.') : (pct > 0 ? (pct + '%') : '');
      var sNum = parseInt(it.season || 0, 10) || 0;
      var eNum = parseInt(it.episode || 0, 10) || 0;
      var epTag = (sNum > 0 && eNum > 0) ? ('S' + String(sNum).padStart(2, '0') + 'E' + String(eNum).padStart(2, '0')) : '';
      var cfgParts = [];
      if (it.stream_magnet) cfgParts.push('⚡ Directo');
      if (typeof it.audio_idx === 'number' && it.audio_idx > 0) cfgParts.push('🔊 Pista #' + (it.audio_idx + 1));
      if (it.sub_mode === 'mkv') cfgParts.push('💬 Sub MKV');
      else if (it.sub_mode === 'ext') cfgParts.push('💬 .SRT');
      var metaLine = cfgParts.length ? cfgParts.join(' · ') : 'Toca para reanudar';
      var posterHtml = it.poster
        ? ('<img src="' + _cwEsc(it.poster) + '" alt="' + _cwEsc(it.title) + '" loading="lazy">')
        : '<div class="kop-cw-thumb-fallback">🎬</div>';
      html += '<div class="kop-cw-card" onclick="kopResumeFromContinue(' + i + ')">'
        + '<div class="kop-cw-thumb">'
        + posterHtml
        + '<div class="kop-cw-thumb-shade"></div>'
        + (epTag ? ('<span class="kop-cw-ep-tag">' + epTag + '</span>') : '')
        + '<button type="button" class="kop-cw-rm-btn" onclick="event.stopPropagation();kopRemoveContinueItem(' + i + ')" title="Quitar de Continuar Viendo">✕</button>'
        + '<div class="kop-cw-play-center">▶</div>'
        + '<div class="kop-cw-time-tag"><span>' + posTxt + '</span><span>' + remTxt + '</span></div>'
        + '<div class="kop-cw-prog-bar"><div class="kop-cw-prog-fill" style="width:' + pct + '%"></div></div>'
        + '</div>'
        + '<div class="kop-cw-body">'
        + '<div class="kop-cw-title">' + _cwEsc(it.title) + '</div>'
        + '<div class="kop-cw-meta">' + _cwEsc(metaLine) + '</div>'
        + '<div class="kop-cw-actions">'
        + '<button type="button" class="kop-cw-resume-btn" onclick="event.stopPropagation();kopResumeFromContinue(' + i + ')">▶ ' + (pos > 0 ? ('Seguir ' + posTxt) : 'Reanudar') + '</button>'
        + '<button type="button" class="kop-cw-info-btn" onclick="event.stopPropagation();kopOpenContinueInfo(' + i + ')">Ficha</button>'
        + '</div>'
        + '</div>'
        + '</div>';
    }
    listEl.innerHTML = html;
  };

  window.kopToggleContinueHome = function(forceState) {
    var panel = document.getElementById('kop-cw-panel');
    var btn = document.getElementById('kop-btn-continue-home');
    if (!panel) return;
    _kopCwOpen = (typeof forceState === 'boolean') ? forceState : !_kopCwOpen;
    panel.style.display = _kopCwOpen ? 'block' : 'none';
    if (btn) btn.classList.toggle('is-open', _kopCwOpen);
    if (_kopCwOpen) {
      window.kopRenderContinueHome();
      window.kopLoadContinueHome(true);
      var modal = document.getElementById('kop-modal');
      if (modal && modal.scrollTop > 120) modal.scrollTo({ top: 0, behavior: 'smooth' });
    }
  };

  window.kopOpenContinueInfo = function(idx, autoResume) {
    var it = _kopCwItems[idx];
    if (!it) return;
    var q = it.query || it.title || '';
    var sNum = parseInt(it.season || 0, 10) || 0;
    var eNum = parseInt(it.episode || 0, 10) || 0;
    if (sNum > 0 && eNum > 0 && !/S\d+E\d+/i.test(q)) {
      q = q + ' S' + String(sNum).padStart(2, '0') + 'E' + String(eNum).padStart(2, '0');
    }
    var params = ['q=' + encodeURIComponent(q)];
    if (it.tmdb_id && String(it.tmdb_id) !== '0') params.push('tmdb_id=' + encodeURIComponent(it.tmdb_id));
    if (it.media_type === 'tv' || sNum > 0) params.push('type=tv');
    else if (it.media_type === 'movie') params.push('type=movie');
    if (autoResume) params.push('autoresume=1');
    if (window.triggerSearchLoading) window.triggerSearchLoading(it.title || q);
    window.location.href = '/?' + params.join('&');
  };

  window.kopRemoveContinueItem = function(idx) {
    var it = _kopCwItems[idx];
    if (!it) return;
    var key = it.item_key || '';
    var title = it.title || '';
    _kopCwItems.splice(idx, 1);
    try {
      var m = kopGetLocalPlaybackMap();
      if (key && m[key]) { delete m[key]; localStorage.setItem(kopProfileStorageKey('kop_playback_sessions'), JSON.stringify(m)); }
    } catch(e) {}
    window.kopSetContinueHomeItems(_kopCwItems);
    window.kopRenderContinueHome();
    fetch('/api/kop/continue?key=' + encodeURIComponent(key) + '&title=' + encodeURIComponent(title) + '&profile=' + encodeURIComponent(window.kopGetProfileId()), {
      method: 'DELETE',
      headers: window.kopProfileHeaders()
    }).catch(function(){});
  };

  window.kopResumeFromContinue = async function(idx) {
    var it = _kopCwItems[idx];
    if (!it) return;
    var posTxt = kopFmtTime(it.position_sec || 0);
    if (!it.stream_magnet) {
      kopTvToast('⚡ Abriendo ' + it.title + ' para reanudar en ' + posTxt + '...', 2600);
      window.kopOpenContinueInfo(idx, true);
      return;
    }
    var mag = it.stream_magnet;
    var sNum = parseInt(it.season || 0, 10) || 0;
    var eNum = parseInt(it.episode || 0, 10) || 0;
    var epCode = (sNum > 0 && eNum > 0) ? ('S' + String(sNum).padStart(2, '0') + 'E' + String(eNum).padStart(2, '0')) : '';
    var sTitle = it.stream_title || (epCode ? (it.title + ' ' + epCode) : it.title) || 'The Kop Cinema';
    var useRD = it.use_rd !== 0;
    var fIdx = (typeof it.file_idx === 'number') ? it.file_idx : -1;

    kopTvSourceMeta = {
      magnet: mag,
      useRD: useRD,
      fileIdx: fIdx,
      streamTitle: sTitle,
      itemKey: it.item_key || '',
      title: it.title || '',
      query: it.query || it.title || '',
      poster: it.poster || '',
      mediaType: it.media_type || (sNum > 0 ? 'tv' : 'movie'),
      tmdbId: it.tmdb_id || '',
      year: it.year || '',
      season: sNum,
      episode: eNum
    };

    kopTvToast('⚡ Reanudando ' + it.title + ' en ' + posTxt + '...', 2800);
    if (/^https?:\/\//i.test(mag)) {
      kopOpenTvPlayer(mag, sTitle, mag, it);
      return;
    }
    try {
      var epParam = (epCode ? ('&ep=' + encodeURIComponent(epCode)) : '') + (fIdx >= 0 ? ('&f_idx=' + fIdx) : '');
      var resp = await fetch((useRD ? '/rd_stream?magnet=' : '/stream/start?magnet=') + encodeURIComponent(mag) + epParam);
      var d = await resp.json();
      if (d && d.url && !d.error) {
        kopOpenTvPlayer(d.url, sTitle, d.direct_url || d.url, it);
        return;
      }
      kopTvToast('⚠️ Enlace expirado; abriendo ficha para continuar...', 2800);
      window.kopOpenContinueInfo(idx, true);
    } catch(e) {
      kopTvToast('⚠️ No se pudo reconectar; abriendo ficha...', 2600);
      window.kopOpenContinueInfo(idx, true);
    }
  };

  function _checkAutoResumeParam() {
    try {
      var sp = new URLSearchParams(location.search);
      if (sp.get('autoresume') !== '1') return;
      var tries = 0;
      var t = setInterval(function() {
        tries++;
        var hasCard = !!document.querySelector('.torrent-card .btn-play-stream');
        var hasSaved = !!(window._kopSavedPlayback && window._kopSavedPlayback.stream_magnet);
        if (hasSaved || hasCard) {
          clearInterval(t);
          if (typeof kopSmartPlay === 'function') kopSmartPlay();
        } else if (tries >= 20) {
          clearInterval(t);
        }
      }, 450);
    } catch(e) {}
  }

  function _bootKopRuntime() {
    startProgressiveSearch();
    syncTermuxUserStore();
    if (typeof window.kopLoadContinueHome === 'function') {
      try { window.kopLoadContinueHome(true); } catch(e){}
    }
    if (typeof window.kopLoadSavedPlayback === 'function') {
      try { window.kopLoadSavedPlayback(); } catch(e){}
    }
    _checkAutoResumeParam();
    setupNextEpisode();
    setupPlayerTouchGestures();
    restorePreferredTab();
    refreshKopAddonsBadge();
    if (window.initPlayBtns) window.initPlayBtns();
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(function(){});
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _bootKopRuntime);
  } else {
    _bootKopRuntime();
  }
})();


/* ===== KOP SMART INTRO/OUTRO + NEXT-EPISODE PREFETCH (v48) ===== */
(function () {
  'use strict';
  var skipState = {
    intro: null,          // { start, end, source }
    outro: null,          // { start, end, source }
    fallbackUsed: false,
    mode: '',             // 'intro' | 'outro' | 'fallback' | ''
    targetSec: 0,
    fetchedKey: '',
    prefetchedUrl: ''
  };

  function _getRealPosAndDur() {
    var v = document.getElementById('kop-tv-video');
    if (!v) return { pos: 0, dur: 0 };
    var remux = (typeof kopTvRemux !== 'undefined' && kopTvRemux);
    var off = (typeof kopTvOffset !== 'undefined' ? Number(kopTvOffset || 0) : 0);
    var pos = remux ? (off + (v.currentTime || 0)) : (v.currentTime || 0);
    var tot = (typeof kopTvTotalDur !== 'undefined' && kopTvTotalDur > 0)
      ? Number(kopTvTotalDur)
      : (isFinite(v.duration) ? v.duration : 0);
    return { pos: pos, dur: tot };
  }

  function _getPageIntroParams() {
    var pg = window.__KOP_PAGE__ || {};
    var mt = String(pg.media_type || 'movie').toLowerCase();
    var tid = String(pg.tmdb_id || '').trim();
    var iid = String(pg.imdb_id || '').trim();
    var s = parseInt(pg.season || 0, 10) || 0;
    var e = parseInt(pg.episode || 0, 10) || 0;
    try {
      var qStr = new URLSearchParams(window.location.search).get('q') || pg.query || '';
      var m = String(qStr).match(/S(\d{1,2})E(\d{1,3})/i);
      if (m) {
        s = parseInt(m[1], 10) || s;
        e = parseInt(m[2], 10) || e;
        mt = 'tv';
      }
    } catch (err) {}
    return { mediaType: mt, tmdbId: tid, imdbId: iid, season: s, episode: e };
  }

  function _fmtShort(sec) {
    var s = Math.max(0, Math.round(sec || 0));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return m + ':' + (r < 10 ? '0' + r : r);
  }

  function _hideSkipBtn() {
    var btn = document.getElementById('kop-skip-intro-btn');
    if (btn) {
      btn.style.display = 'none';
      btn.classList.remove('is-outro');
    }
    skipState.mode = '';
  }

  function _fetchIntroApi() {
    var p = _getPageIntroParams();
    if (!p.tmdbId && !p.imdbId) return;
    var key = p.mediaType + ':' + p.tmdbId + ':' + p.imdbId + ':s' + p.season + ':e' + p.episode;
    if (skipState.fetchedKey === key) return;
    skipState.fetchedKey = key;
    var url = '/api/kop/intro?type=' + encodeURIComponent(p.mediaType)
      + '&tmdb_id=' + encodeURIComponent(p.tmdbId)
      + '&imdb_id=' + encodeURIComponent(p.imdbId)
      + (p.season > 0 ? ('&season=' + p.season) : '')
      + (p.episode > 0 ? ('&episode=' + p.episode) : '');
    fetch(url)
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.ok) return;
        if (d.intro && !skipState.intro) skipState.intro = d.intro;
        if (d.outro && !skipState.outro) skipState.outro = d.outro;
      })
      .catch(function () {});
  }

  function _maybePrefetchNextEpisode(pos, dur) {
    var pg = window.__KOP_PAGE__ || {};
    var nextUrl = pg.next_ep_url || pg.nextEpUrl || '';
    if (!nextUrl || skipState.prefetchedUrl === nextUrl) return;
    if (dur < 120) return;
    if ((pos / dur) < 0.75 && (dur - pos) > 240) return;
    skipState.prefetchedUrl = nextUrl;
    try {
      var u = new URL(nextUrl, window.location.origin);
      var apiUrl = '/api/search' + u.search;
      fetch(apiUrl, { priority: 'low' }).catch(function () {});
    } catch (e) {}
  }

  function _updateSkipUI() {
    var modal = document.getElementById('kop-tv-modal');
    if (!modal || modal.style.display === 'none' || modal.classList.contains('kop-locked')) {
      _hideSkipBtn();
      return;
    }
    var btn = document.getElementById('kop-skip-intro-btn');
    if (!btn) return;
    var pd = _getRealPosAndDur();
    var pos = pd.pos;
    var dur = pd.dur;
    if (pos < 2) {
      _hideSkipBtn();
      return;
    }

    _maybePrefetchNextEpisode(pos, dur);

    var pg = window.__KOP_PAGE__ || {};
    var hasNext = !!(pg.next_ep_url || pg.nextEpUrl);

    // 1. Exact Outro / Ending (MKV chapter, TheIntroDB, or AniSkip)
    if (skipState.outro && hasNext && pos >= skipState.outro.start && pos < (skipState.outro.end - 1)) {
      skipState.mode = 'outro';
      skipState.targetSec = skipState.outro.end;
      btn.textContent = '⏭ Siguiente episodio';
      btn.classList.add('is-outro');
      btn.style.display = 'inline-flex';
      return;
    }

    // 2. Exact Intro / Opening (MKV chapter, TheIntroDB, or AniSkip)
    if (skipState.intro && pos >= Math.max(0, skipState.intro.start - 1) && pos < (skipState.intro.end - 2)) {
      skipState.mode = 'intro';
      skipState.targetSec = skipState.intro.end;
      btn.textContent = '⏭ Saltar Intro · ' + _fmtShort(skipState.intro.end);
      btn.classList.remove('is-outro');
      btn.style.display = 'inline-flex';
      return;
    }

    // 3. Smart Adaptive Fallback (for any series, anime, or movie without chapters/DB)
    if (!skipState.intro && !skipState.fallbackUsed && pos >= 4 && pos <= 270) {
      var jump = 60;
      var mt = String(pg.media_type || 'movie').toLowerCase();
      if (dur > 0 && dur <= 1850) jump = 85;        // Anime (~20-30 min)
      else if (mt === 'movie' || dur >= 4500) jump = 90; // Película (>75 min)
      else jump = 60;                               // Serie (~30-70 min)
      skipState.mode = 'fallback';
      skipState.targetSec = pos + jump;
      btn.textContent = '⏭ Saltar Intro (+' + jump + 's)';
      btn.classList.remove('is-outro');
      btn.style.display = 'inline-flex';
      return;
    }

    _hideSkipBtn();
  }

  window.kopExecSkipIntro = function (ev) {
    if (ev) ev.stopPropagation();
    if (skipState.mode === 'outro') {
      _hideSkipBtn();
      if (typeof window.kopTvGoEpisode === 'function') window.kopTvGoEpisode('next');
      return;
    }
    var target = skipState.targetSec || 0;
    if (skipState.mode === 'fallback') {
      skipState.fallbackUsed = true;
    }
    _hideSkipBtn();
    if (target > 0) {
      if (typeof window.kopTvSliderCommit === 'function') {
        window.kopTvSliderCommit(Math.round(target));
      } else {
        var v = document.getElementById('kop-tv-video');
        if (v) v.currentTime = target;
      }
      if (typeof window.kopTvToast === 'function') {
        window.kopTvToast('⏭ Intro saltada → ' + _fmtShort(target), 1800);
      }
    }
  };

  // Hook into kopApplyProbeData to capture MKV chapters immediately
  var _origProbe = window.kopApplyProbeData;
  if (typeof _origProbe === 'function') {
    window.kopApplyProbeData = function (d, allowAutoAudio) {
      if (d) {
        if (d.intro) skipState.intro = d.intro;
        if (d.outro) skipState.outro = d.outro;
      }
      return _origProbe.apply(this, arguments);
    };
  }

  // Hook into kopOpenTvPlayer to reset state and query /api/kop/intro
  var _origOpen = window.kopOpenTvPlayer;
  if (typeof _origOpen === 'function') {
    window.kopOpenTvPlayer = function () {
      skipState.intro = null;
      skipState.outro = null;
      skipState.fallbackUsed = false;
      skipState.mode = '';
      skipState.fetchedKey = '';
      _hideSkipBtn();
      _fetchIntroApi();
      return _origOpen.apply(this, arguments);
    };
  }

  function _bindIntroVideoListener() {
    var v = document.getElementById('kop-tv-video');
    if (!v || v.dataset.kopIntroBound) return;
    v.dataset.kopIntroBound = '1';
    v.addEventListener('timeupdate', _updateSkipUI);
    v.addEventListener('seeked', _updateSkipUI);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _bindIntroVideoListener);
  } else {
    _bindIntroVideoListener();
  }
})();
