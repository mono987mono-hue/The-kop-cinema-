import re, os, time

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# Usamos raw strings (r""") para que Python no marque advertencias de sintaxis con \w o \d
new_js = r"""@app.route('/kop_series.js')
def kop_series_js():
    js = r'''
    document.addEventListener("DOMContentLoaded", () => {
        const query = new URLSearchParams(window.location.search).get('q');
        if (!query) return;

        const baseQuery = query.replace(/S\d+E\d+/i, '').trim();
        
        // NORMALIZADOR INTELIGENTE: Borra signos de exclamación, puntos y pasa a minúsculas
        const normalize = (str) => str ? str.replace(/[^\w\s]/g, '').toLowerCase().trim() : '';
        const cleanQuery = normalize(baseQuery);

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
                const cleanMovie = normalize(movieMeta.name);
                const cleanSeries = normalize(seriesMeta.name);
                
                // Comparación flexible ignorando puntuación
                if (cleanMovie === cleanQuery && cleanSeries !== cleanQuery) {
                    match = movieMeta; type = 'movie';
                } else if (cleanSeries === cleanQuery && cleanMovie !== cleanQuery) {
                    match = seriesMeta; type = 'series';
                } else if (cleanMovie.includes(cleanQuery) && !cleanSeries.includes(cleanQuery)) {
                    match = movieMeta; type = 'movie';
                } else if (cleanSeries.includes(cleanQuery) && !cleanMovie.includes(cleanQuery)) {
                    match = seriesMeta; type = 'series';
                } else {
                    // Ante un empate total de nombres, asumimos serie por defecto para no ocultar temporadas
                    match = seriesMeta; type = 'series';
                }
            } else if (movieMeta) { match = movieMeta; type = 'movie'; }
            else if (seriesMeta) { match = seriesMeta; type = 'series'; }

            if (!match) return;

            fetch(`https://v3-cinemeta.strem.io/meta/${type}/${match.imdb_id}.json`)
            .then(res => res.json())
            .then(metaData => {
                const meta = metaData.meta;
                if (!meta) return;
                
                let trailerId = meta.trailer;
                if (!trailerId && meta.trailers && meta.trailers.length > 0) trailerId = meta.trailers[0].source;
                
                if (trailerId) {
                    const tCont = document.getElementById('media-trailer-container');
                    const tFrame = document.getElementById('trailer-iframe');
                    const tTitle = document.getElementById('trailer-title');
                    if (tCont && tFrame) {
                        tCont.style.display = 'block';
                        tFrame.src = `https://www.youtube.com/embed/${trailerId}?controls=1`;
                        if (tTitle) tTitle.innerText = `Tráiler Oficial - ${meta.name}`;
                    }
                }

                // Asegurar que solo dibuje tarjetas de temporada si realmente es una serie con videos
                if (type === 'series' && meta.videos && meta.videos.length > 0) {
                    const seasons = {};
                    let hasValidEpisodes = false;
                    
                    meta.videos.forEach(v => {
                        if (v.season === 0 || v.season == null || v.episode == null) return;
                        if (String(v.season) === 'undefined' || String(v.episode) === 'undefined') return;
                        
                        if (!seasons[v.season]) seasons[v.season] = [];
                        seasons[v.season].push(v);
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

print("FILTRO_INTELIGENTE_Y_ADVERTENCIAS_REPARADAS")
