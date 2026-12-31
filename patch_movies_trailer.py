import re, os, time

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

new_js = r"""@app.route('/kop_series.js')
def kop_series_js():
    js = r'''
    document.addEventListener("DOMContentLoaded", () => {
        const query = new URLSearchParams(window.location.search).get('q');
        if (!query) return;

        const baseQuery = query.replace(/S\d+E\d+/i, '').trim();
        const normalize = (str) => str ? str.replace(/[^\w\s]/g, '').toLowerCase().trim() : '';
        const cleanQuery = normalize(baseQuery);

        // EXTRAER EL AÑO DE LA INTERFAZ PARA PRECISIÓN ABSOLUTA
        const yearMatch = document.body.innerText.match(/\b(19\d{2}|20\d{2})\b/);
        const domYear = yearMatch ? yearMatch[1] : null;

        Promise.all([
            fetch(`https://v3-cinemeta.strem.io/catalog/series/top/search=${encodeURIComponent(baseQuery)}.json`).then(r=>r.json()).catch(()=>({})),
            fetch(`https://v3-cinemeta.strem.io/catalog/movie/top/search=${encodeURIComponent(baseQuery)}.json`).then(r=>r.json()).catch(()=>({}))
        ]).then(([seriesData, movieData]) => {
            const seriesMeta = (seriesData.metas && seriesData.metas.length > 0) ? seriesData.metas[0] : null;
            const movieMeta = (movieData.metas && movieData.metas.length > 0) ? movieData.metas[0] : null;

            let match = null; let type = '';
            
            if (query.match(/S\d+E\d+/i) && seriesMeta) { 
                match = seriesMeta; type = 'series'; 
            } else if (movieMeta && seriesMeta) {
                const mYear = movieMeta.releaseInfo || movieMeta.year || '';
                const sYear = seriesMeta.releaseInfo || seriesMeta.year || '';
                
                // 1. Desempate por Año de Estreno (Infalible)
                if (domYear && String(mYear).includes(domYear)) {
                    match = movieMeta; type = 'movie';
                } else if (domYear && String(sYear).includes(domYear)) {
                    match = seriesMeta; type = 'series';
                } else {
                    // 2. Desempate por nombre exacto
                    const cleanMovie = normalize(movieMeta.name);
                    const cleanSeries = normalize(seriesMeta.name);
                    if (cleanMovie === cleanQuery && cleanSeries !== cleanQuery) {
                        match = movieMeta; type = 'movie';
                    } else if (cleanSeries === cleanQuery && cleanMovie !== cleanQuery) {
                        match = seriesMeta; type = 'series';
                    } else {
                        // 3. Si todo falla, priorizamos Película
                        match = movieMeta; type = 'movie'; 
                    }
                }
            } else if (movieMeta) { match = movieMeta; type = 'movie'; }
            else if (seriesMeta) { match = seriesMeta; type = 'series'; }

            if (!match) return;

            fetch(`https://v3-cinemeta.strem.io/meta/${type}/${match.imdb_id}.json`)
            .then(res => res.json())
            .then(metaData => {
                const meta = metaData.meta;
                if (!meta) return;
                
                const renderTrailer = (tid) => {
                    const tCont = document.getElementById('media-trailer-container');
                    const tFrame = document.getElementById('trailer-iframe');
                    const tTitle = document.getElementById('trailer-title');
                    if (tCont && tFrame) {
                        tCont.style.display = 'block';
                        tFrame.src = `https://www.youtube.com/embed/${tid}?controls=1`;
                        if (tTitle) tTitle.innerText = `Tráiler Oficial - ${meta.name}`;
                    }
                };

                let trailerId = meta.trailer;
                if (!trailerId && meta.trailers && meta.trailers.length > 0) trailerId = meta.trailers[0].source;
                
                if (trailerId) {
                    renderTrailer(trailerId);
                } else {
                    // FALLBACK: Si Cinemeta no tiene tráiler, buscamos en TMDB Addon
                    fetch(`https://tmdb.strem.fun/meta/${type}/${match.imdb_id}.json`)
                    .then(r => r.json())
                    .then(tmdbData => {
                        if (tmdbData && tmdbData.meta && tmdbData.meta.trailers && tmdbData.meta.trailers.length > 0) {
                            renderTrailer(tmdbData.meta.trailers[0].source);
                        }
                    }).catch(e => console.log('No fallback trailer'));
                }

                if (type === 'series' && meta.videos && meta.videos.length > 0) {
                    const seasons = {};
                    let hasValidEpisodes = false;
                    
                    meta.videos.forEach(v => {
                        const sNum = Number(v.season);
                        const eNum = Number(v.episode);
                        // Filtro estricto para rechazar datos corruptos o undefined
                        if (isNaN(sNum) || isNaN(eNum) || sNum === 0) return;
                        
                        if (!seasons[sNum]) seasons[sNum] = [];
                        seasons[sNum].push(v);
                        hasValidEpisodes = true;
                    });

                    if (hasValidEpisodes) {
                        const explorer = document.getElementById('series-explorer');
                        if (explorer) explorer.style.display = 'block';
                        renderSeasons(seasons, meta.name, meta.poster, match.imdb_id);
                    }
                }
            });
        });

        function renderSeasons(seasons, seriesName, mainPoster, imdbId) {
            const sc = document.getElementById('seasons-carousel');
            if (!sc) return;
            sc.innerHTML = '';
            let first = null;
            for (const [sNum, eps] of Object.entries(seasons)) {
                const card = document.createElement('div');
                card.className = 'season-card';
                card.innerHTML = `<img id="poster-s${sNum}" src="${mainPoster}"><div class="season-title">Temp ${sNum}</div>`;
                
                card.onclick = () => {
                    document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
                    card.classList.add('active');
                    renderEpisodes(eps, sNum, seriesName);
                };
                sc.appendChild(card);
                if (!first) first = card;
            }

            fetch(`https://api.tvmaze.com/lookup/shows?imdb=${imdbId}`)
            .then(r => r.ok ? r.json() : Promise.reject())
            .then(show => fetch(`https://api.tvmaze.com/shows/${show.id}/seasons`))
            .then(r => r.json())
            .then(seasonsData => {
                seasonsData.forEach(s => {
                    if (s.image && s.image.original) {
                        const img = document.getElementById(`poster-s${s.number}`);
                        if (img) img.src = s.image.original;
                    }
                });
            }).catch(e => console.log("TVMaze API fallback"));

            if(first) first.click();
        }

        function renderEpisodes(eps, sNum, seriesName) {
            const ec = document.getElementById('episodes-carousel');
            const etitle = document.getElementById('episodes-title');
            if (!ec || !etitle) return;
            ec.innerHTML = ''; etitle.style.display = 'block'; etitle.innerText = `Temporada ${sNum}`;
            eps.forEach(ep => {
                const card = document.createElement('div');
                card.className = 'episode-card';
                const epCode = `S${String(sNum).padStart(2, '0')}E${String(ep.episode).padStart(2, '0')}`;
                const thumb = ep.thumbnail || `https://via.placeholder.com/230x125/111827/ffffff?text=${epCode}`;
                card.innerHTML = `<div style="position:relative"><img src="${thumb}"><div class="ep-badge">${epCode}</div></div><div class="ep-info"><div class="ep-title">${ep.title || 'Episodio ' + ep.episode}</div><div class="ep-desc">${ep.overview || ''}</div></div>`;
                card.onclick = () => window.location.href = `/?q=${encodeURIComponent(seriesName + " " + epCode)}`;
                ec.appendChild(card);
            });
        }
    });
    '''
    return js, 200, {'Content-Type': 'application/javascript'}
"""

code = re.sub(r'@app\.route\(\'/kop_series\.js\'\).*?return js, 200, \{\'Content-Type\': \'application/javascript\'\}', lambda m: new_js.strip(), code, flags=re.DOTALL)

version = str(int(time.time()))
code = re.sub(r'<script src="/kop_series\.js(\?v=\d+)?"></script>', f'<script src="/kop_series.js?v={version}"></script>', code)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("PARCHE_PELICULAS_TRAILER_APLICADO")
