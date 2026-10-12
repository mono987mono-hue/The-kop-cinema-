import re, os, time

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

new_js = """@app.route('/kop_series.js')
def kop_series_js():
    js = '''
    document.addEventListener("DOMContentLoaded", () => {
        const query = new URLSearchParams(window.location.search).get('q');
        if (!query) return;

        const baseQuery = query.replace(/S\\\\d+E\\\\d+/i, '').trim();

        Promise.all([
            fetch(`https://v3-cinemeta.strem.io/catalog/series/top/search=${encodeURIComponent(baseQuery)}.json`).then(r=>r.json()).catch(()=>({})),
            fetch(`https://v3-cinemeta.strem.io/catalog/movie/top/search=${encodeURIComponent(baseQuery)}.json`).then(r=>r.json()).catch(()=>({}))
        ]).then(([seriesData, movieData]) => {
            const seriesMeta = (seriesData.metas && seriesData.metas.length > 0) ? seriesData.metas[0] : null;
            const movieMeta = (movieData.metas && movieData.metas.length > 0) ? movieData.metas[0] : null;

            let match = null; let type = '';
            if (seriesMeta && query.match(/S\\\\d+E\\\\d+/i)) { match = seriesMeta; type = 'series'; }
            else if (seriesMeta && !movieMeta) { match = seriesMeta; type = 'series'; }
            else if (movieMeta && !seriesMeta) { match = movieMeta; type = 'movie'; }
            else if (seriesMeta && movieMeta) { match = seriesMeta; type = 'series'; }

            if (!match) return;

            fetch(`https://v3-cinemeta.strem.io/meta/${type}/${match.imdb_id}.json`)
            .then(res => res.json())
            .then(metaData => {
                const meta = metaData.meta;
                
                // Si es película, usa el tráiler normal exacto
                if (type === 'movie') {
                    let trailerId = meta.trailer;
                    if (!trailerId && meta.trailers && meta.trailers.length > 0) trailerId = meta.trailers[0].source;
                    if (trailerId) {
                        const tCont = document.getElementById('media-trailer-container');
                        const tFrame = document.getElementById('trailer-iframe');
                        const tTitle = document.getElementById('trailer-title');
                        if (tCont && tFrame) {
                            tCont.style.display = 'block';
                            tFrame.src = `https://www.youtube.com/embed/${trailerId}?controls=1`;
                            if (tTitle) tTitle.innerText = `Tráiler - ${meta.name}`;
                        }
                    }
                }

                // Si es serie, procesa temporadas
                if (type === 'series' && meta.videos) {
                    const seasons = {};
                    meta.videos.forEach(v => {
                        if (v.season === 0) return; 
                        if (!seasons[v.season]) seasons[v.season] = [];
                        seasons[v.season].push(v);
                    });
                    renderSeasons(seasons, meta.name, meta.poster, match.imdb_id);
                }
            });
        });

        function renderSeasons(seasons, seriesName, mainPoster, imdbId) {
            const container = document.getElementById('series-explorer');
            const sc = document.getElementById('seasons-carousel');
            if (!container || !sc || Object.keys(seasons).length === 0) return;
            container.style.display = 'block';
            
            // Mostrar siempre el contenedor de video para series
            const tCont = document.getElementById('media-trailer-container');
            if (tCont) tCont.style.display = 'block';

            let first = null;
            for (const [sNum, eps] of Object.entries(seasons)) {
                const card = document.createElement('div');
                card.className = 'season-card';
                
                // Le damos un ID a la imagen para cambiarla en un segundo cuando TVMaze responda
                card.innerHTML = `<img id="poster-s${sNum}" src="${mainPoster}"><div class="season-title">Temp ${sNum}</div>`;
                
                card.onclick = () => {
                    document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
                    card.classList.add('active');
                    
                    // Actualizar el reproductor de YouTube mediante búsqueda directa (Truco de Embed)
                    const tTitle = document.getElementById('trailer-title');
                    const tFrame = document.getElementById('trailer-iframe');
                    if (tTitle && tFrame) {
                        tTitle.innerText = `Tráiler - Temporada ${sNum}`;
                        const searchQuery = encodeURIComponent(`${seriesName} season ${sNum} trailer`);
                        tFrame.src = `https://www.youtube.com/embed?listType=search&list=${searchQuery}`;
                    }

                    renderEpisodes(eps, sNum, seriesName);
                };
                sc.appendChild(card);
                if (!first) first = card;
            }

            // Llamada en segundo plano a la API de TVMaze para obtener los pósteres reales
            fetch(`https://api.tvmaze.com/lookup/shows?imdb=${imdbId}`)
            .then(r => r.ok ? r.json() : Promise.reject())
            .then(show => fetch(`https://api.tvmaze.com/shows/${show.id}/seasons`))
            .then(r => r.json())
            .then(seasonsData => {
                seasonsData.forEach(s => {
                    // Si TVMaze tiene imagen para esta temporada, la reemplazamos
                    if (s.image && s.image.original) {
                        const img = document.getElementById(`poster-s${s.number}`);
                        if (img) img.src = s.image.original;
                    }
                });
            }).catch(e => console.log("TVMaze falló, conservando pósteres por defecto."));

            if(first) first.click();
        }

        function renderEpisodes(eps, sNum, seriesName) {
            const ec = document.getElementById('episodes-carousel');
            const etitle = document.getElementById('episodes-title');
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

# Reemplazar la ruta JS
code = re.sub(r'@app\.route\(\'/kop_series\.js\'\).*?return js, 200, \{\'Content-Type\': \'application/javascript\'\}', new_js.strip(), code, flags=re.DOTALL)

# Forzar limpieza de caché en el móvil
version = str(int(time.time()))
code = re.sub(r'<script src="/kop_series\.js(\?v=\d+)?"></script>', f'<script src="/kop_series.js?v={version}"></script>', code)
code = re.sub(r'<link rel="stylesheet" href="/kop_series\.css(\?v=\d+)?">', f'<link rel="stylesheet" href="/kop_series.css?v={version}">', code)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("PARCHE_DE_API_TVMAZE_Y_YOUTUBE_APLICADO")
