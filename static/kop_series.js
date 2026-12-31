(function() {
  let watchedSet = new Set();
  try {
    const localArr = JSON.parse(localStorage.getItem('kop_watched_eps') || '[]');
    if (Array.isArray(localArr)) localArr.forEach(k => watchedSet.add(String(k).toLowerCase()));
  } catch(e) {}

  let currentSeriesContext = { sName: '', epCode: '', sNum: null, totalInSeason: 0 };

  function persistWatchedLocal() {
    try {
      localStorage.setItem('kop_watched_eps', JSON.stringify(Array.from(watchedSet).slice(-500)));
    } catch(e) {}
  }

  function syncWatchedToServer(epKey, watched, seriesTitle, sNum, eNum) {
    fetch('/api/kop/watched_episodes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ep_key: epKey,
        watched: !!watched,
        series_title: seriesTitle || currentSeriesContext.sName || '',
        season: sNum || currentSeriesContext.sNum || 0,
        episode: eNum || 0
      })
    }).catch(() => {});
  }

  function updateSeasonProgressUI() {
    const cards = document.querySelectorAll('#episodes-carousel .episode-card');
    if (!cards.length) return;
    let seen = 0;
    cards.forEach(c => {
      const k = (c.dataset.wkey || '').toLowerCase();
      const isW = watchedSet.has(k);
      if (isW) seen++;
      const btn = c.querySelector('.ep-watched-btn');
      if (btn) {
        btn.classList.toggle('is-watched', isW);
        btn.textContent = isW ? '✓' : '○';
        btn.title = isW ? 'Marcar como no visto' : 'Marcar como visto';
      }
      const badge = c.querySelector('.ep-badge');
      const epCode = c.dataset.epcode || '';
      if (badge && epCode) {
        badge.innerHTML = epCode + (isW ? " <span style='color:#fbbf24'>✓</span>" : "");
      }
    });
    const pct = Math.round((seen / cards.length) * 100);
    const fill = document.getElementById('season-progress-fill');
    const txt = document.getElementById('season-progress-txt');
    if (fill) fill.style.width = pct + '%';
    if (txt) txt.textContent = `${seen}/${cards.length} vistos (${pct}%)`;
  }

  // Exposed so kop.js marks episode watched ONLY when playback actually starts
  window.kopMarkCurrentEpisodeWatched = function() {
    const q = (new URLSearchParams(window.location.search).get('q') || '').trim();
    const m = q.match(/s(\d+)e(\d+)/i);
    if (!m) return;
    const sNum = parseInt(m[1], 10);
    const eNum = parseInt(m[2], 10);
    const epCode = `s${String(sNum).padStart(2, '0')}e${String(eNum).padStart(2, '0')}`;
    const sName = (currentSeriesContext.sName || q.replace(/s\d+e\d+/i, '').trim()).toLowerCase();
    if (!sName) return;
    const wKey = (sName + '_' + epCode).toLowerCase();
    if (!watchedSet.has(wKey)) {
      watchedSet.add(wKey);
      persistWatchedLocal();
      syncWatchedToServer(wKey, true, currentSeriesContext.sName || sName, sNum, eNum);
      updateSeasonProgressUI();
    }
  };

  function ensureProgressBar(et) {
    let row = document.getElementById('season-progress-row');
    if (!row && et && et.parentNode) {
      row = document.createElement('div');
      row.id = 'season-progress-row';
      row.className = 'season-progress-row';
      row.innerHTML = '<div class="season-progress-track"><div id="season-progress-fill" class="season-progress-fill"></div></div><div id="season-progress-txt" class="season-progress-txt">0/0 vistos</div>';
      et.parentNode.insertBefore(row, et.nextSibling);
    }
    return row;
  }

  function applyJsonEpisodeResults(d, fallbackUrl) {
    if (!d || !d.ok) { location.href = fallbackUrl; return; }
    const setCards = (listId, secId, html, emptyMsg) => {
      const list = document.getElementById(listId);
      if (list) {
        list.innerHTML = html || `<div style="padding:18px;color:#a89f8f;text-align:center;font-size:13px;">${emptyMsg}</div>`;
      } else {
        const sec = document.getElementById(secId);
        if (sec && html) {
          sec.querySelectorAll('.torrent-card').forEach(el => el.remove());
          sec.insertAdjacentHTML('beforeend', html);
        }
      }
    };
    setCards('dmm-cards-list', 'section-dmm', d.dmm_html, 'Sin enlaces Instant RD para este episodio.');
    setCards('direct-cards-list', 'section-direct', d.direct_html, 'Sin enlaces Torrentio/Directos aún.');
    setCards('nyaa-cards-list', 'section-nyaa', d.nyaa_html, 'Sin resultados en Nyaa.');

    const dmmTabCnt = document.querySelector('#tab-btn-dmm .tab-count');
    const dirTabCnt = document.getElementById('direct-tab-count');
    const nyaaTabCnt = document.getElementById('nyaa-tab-count');
    if (dmmTabCnt) dmmTabCnt.textContent = String(d.dmm_count || 0);
    if (dirTabCnt) dirTabCnt.textContent = String(d.direct_count || 0);
    if (nyaaTabCnt) nyaaTabCnt.textContent = String(d.nyaa_count || 0);

    if (window.__KOP_PAGE__) {
      window.__KOP_PAGE__.query = d.query || '';
      window.__KOP_PAGE__.pendingSearchId = d.pending_search_id || '';
      window.__KOP_PAGE__.pending_search_id = d.pending_search_id || '';
      window.__KOP_PAGE__.seasonNum = d.season_num || null;
      window.__KOP_PAGE__.episodeNum = d.episode_num || null;
      window.__KOP_PAGE__.season = d.season_num || 0;
      window.__KOP_PAGE__.episode = d.episode_num || 0;
      window.__KOP_PAGE__.nextEpUrl = d.next_ep_url || '';
      window.__KOP_PAGE__.nextEpLabel = d.next_ep_label || '';
      window.__KOP_PAGE__.prevEpUrl = d.prev_ep_url || '';
      window.__KOP_PAGE__.prevEpLabel = d.prev_ep_label || '';
      window.__KOP_PAGE__.next_ep_url = d.next_ep_url || '';
      window.__KOP_PAGE__.next_ep_label = d.next_ep_label || '';
      window.__KOP_PAGE__.prev_ep_url = d.prev_ep_url || '';
      window.__KOP_PAGE__.prev_ep_label = d.prev_ep_label || '';
    }

    const nextBtn = document.querySelector('.kop-next-ep-btn');
    if (nextBtn && d.next_ep_url) {
      nextBtn.setAttribute('href', d.next_ep_url);
      nextBtn.textContent = '⏭ Siguiente: ' + (d.next_ep_label || '');
    }

    if (window.initPlayBtns) window.initPlayBtns();
    if (window.applyAddonPriorityToCards) window.applyAddonPriorityToCards('section-direct');
    if (window.rebuildAllAddonTabs) window.rebuildAllAddonTabs();
    if (window.kopApplyAllSavedFilters) window.kopApplyAllSavedFilters();
    if (d.pending_search_id && window.kopStartProgressiveSearch) {
      window.kopStartProgressiveSearch(d.pending_search_id);
    }

    const savedTab = localStorage.getItem('kop_saved_tab');
    if (savedTab && typeof switchSectionTab === 'function') {
      if (savedTab === 'dmm' && (d.dmm_count || 0) > 0) switchSectionTab('dmm');
      else if (savedTab === 'direct' && (d.direct_count || 0) > 0) switchSectionTab('direct');
      else if (savedTab === 'nyaa' && (d.nyaa_count || 0) > 0) switchSectionTab('nyaa');
      else if ((d.dmm_count || 0) > 0) switchSectionTab('dmm');
      else if ((d.direct_count || 0) > 0) switchSectionTab('direct');
      else switchSectionTab('nyaa');
    } else if (typeof switchSectionTab === 'function') {
      if ((d.dmm_count || 0) > 0) switchSectionTab('dmm');
      else if ((d.direct_count || 0) > 0) switchSectionTab('direct');
      else switchSectionTab('nyaa');
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const exp = document.getElementById('series-explorer');
    const q = new URLSearchParams(window.location.search).get('q') || '';
    if (!exp || !q) return;
    const mType = exp.getAttribute('data-media-type') || 'movie';
    const tId = exp.getAttribute('data-tmdb-id') || '';
    const iId = exp.getAttribute('data-imdb-id') || '';
    const sTitle = (exp.getAttribute('data-series-title') || q).replace(/S\d+E\d+/i, '').trim();
    if (mType === 'movie' && !/S\d+E\d+/i.test(q)) { exp.style.display = 'none'; return; }

    // Hydrate watched episodes from SQLite in background (1 call)
    fetch('/api/kop/watched_episodes').then(r => r.json()).then(data => {
      const keys = Array.isArray(data)
        ? data
        : (data && Array.isArray(data.keys)
            ? data.keys
            : (data && Array.isArray(data.items) ? data.items.map(x => x.ep_key).filter(Boolean) : []));
      if (keys.length) {
        keys.forEach(k => watchedSet.add(String(k).toLowerCase()));
        persistWatchedLocal();
        updateSeasonProgressUI();
      }
    }).catch(() => {});

    fetch(`/api/kop/tv_seasons?tmdb_id=${encodeURIComponent(tId)}&imdb_id=${encodeURIComponent(iId)}&q=${encodeURIComponent(sTitle)}`)
    .then(r => r.json()).then(d => {
      if (!d || !d.seasons || !d.seasons.length) return;
      exp.style.display = 'block';
      const sc = document.getElementById('seasons-carousel');
      sc.innerHTML = '';
      let first = null;
      const cName = (d.series_name || sTitle).replace(/S\d+E\d+/i, '').trim();
      currentSeriesContext.sName = cName;
      const useTid = d.tmdb_id || tId, useIid = d.imdb_id || iId;

      const urlEpMatch = q.match(/s(\d+)e(\d+)/i);
      const urlSeason = urlEpMatch ? String(parseInt(urlEpMatch[1], 10)) : '';

      d.seasons.forEach(s => {
        const card = document.createElement('div');
        card.className = 'season-card';
        card.dataset.s = String(s.season);
        card.innerHTML = `<img src="${s.poster || 'https://placehold.co/200x300/14100a/fde68a?text=Temp+'+s.season}" loading="lazy"><div class="season-title">Temp ${s.season} (${s.episode_count})</div>`;
        card.onclick = () => {
          document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
          card.classList.add('active');
          loadEps(useTid, useIid, s.season, cName);
        };
        sc.appendChild(card);
        if (!first) first = card;
      });
      const lastS = urlSeason || localStorage.getItem("kop_last_s_" + (useIid || useTid));
      const target = (lastS && document.querySelector(`.season-card[data-s="${lastS}"]`)) || first;
      if (target) target.click();
    }).catch(() => {});

    function loadEps(tid, iid, sNum, sName) {
      const ec = document.getElementById('episodes-carousel'), et = document.getElementById('episodes-title');
      if (!ec || !et) return;
      et.style.display = 'block';
      et.innerText = `Temporada ${sNum} — Cargando...`;
      ensureProgressBar(et);
      ec.innerHTML = '';
      currentSeriesContext.sNum = sNum;

      fetch(`/api/kop/tv_episodes?tmdb_id=${encodeURIComponent(tid)}&imdb_id=${encodeURIComponent(iid)}&season=${sNum}`)
      .then(r => r.json()).then(d => {
        const eps = (d && d.episodes) || [];
        et.innerText = `Temporada ${sNum} (${eps.length} capítulos)`;
        const curQ = (new URLSearchParams(window.location.search).get('q') || '').toUpperCase();
        const lowerName = sName.toLowerCase();

        eps.forEach(ep => {
          const card = document.createElement('div');
          const epCode = `S${String(sNum).padStart(2,'0')}E${String(ep.episode).padStart(2,'0')}`;
          const wKey = (lowerName + '_' + epCode).toLowerCase();
          const isW = watchedSet.has(wKey);
          card.className = 'episode-card' + (curQ.includes(epCode) ? ' ep-active' : '');
          card.dataset.wkey = wKey;
          card.dataset.epcode = epCode;
          const th = ep.thumbnail || `https://placehold.co/230x125/14100a/fde68a?text=${epCode}`;
          card.innerHTML =
            `<div style="position:relative">` +
              `<img src="${th}" loading="lazy">` +
              `<div class="ep-badge">${epCode}${isW ? " <span style='color:#fbbf24'>✓</span>" : ""}</div>` +
              `<button type="button" class="ep-watched-btn ${isW ? 'is-watched' : ''}" aria-label="Marcar episodio como visto">${isW ? '✓' : '○'}</button>` +
            `</div>` +
            `<div class="ep-info">` +
              `<div class="ep-title">${ep.title || 'Episodio ' + ep.episode}</div>` +
              `<div class="ep-desc">${ep.overview || ''}</div>` +
            `</div>`;

          const wBtn = card.querySelector('.ep-watched-btn');
          if (wBtn) {
            wBtn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              const nowW = !watchedSet.has(wKey);
              if (nowW) watchedSet.add(wKey); else watchedSet.delete(wKey);
              persistWatchedLocal();
              syncWatchedToServer(wKey, nowW, sName, sNum, ep.episode);
              updateSeasonProgressUI();
            });
          }

          card.onclick = () => {
            document.querySelectorAll('.episode-card').forEach(c => c.classList.remove('ep-active'));
            card.classList.add('ep-active');
            try { localStorage.setItem("kop_last_s_" + (iid || tid), String(sNum)); } catch(e) {}
            if (window.kopSaveContinue) window.kopSaveContinue(epCode);
            const fullQ = sName + ' ' + epCode;
            const tUrl = `/?q=${encodeURIComponent(fullQ)}&type=tv${tid ? ('&tmdb_id=' + tid) : ''}`;
            const apiUrl = `/api/search?q=${encodeURIComponent(fullQ)}&type=tv${tid ? ('&tmdb_id=' + tid) : ''}`;
            history.replaceState(null, "", tUrl);
            const dSec = document.getElementById("section-dmm");
            const dirSec = document.getElementById("section-direct");
            if (dSec) dSec.style.opacity = "0.45";
            if (dirSec) dirSec.style.opacity = "0.45";

            fetch(apiUrl).then(r => r.json()).then(resp => {
              if (dSec) dSec.style.opacity = "1";
              if (dirSec) dirSec.style.opacity = "1";
              applyJsonEpisodeResults(resp, tUrl);
            }).catch(() => { location.href = tUrl; });
          };
          ec.appendChild(card);
        });
        updateSeasonProgressUI();
      });
    }
  });
})();
