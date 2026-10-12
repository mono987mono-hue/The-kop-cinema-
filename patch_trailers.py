import re, os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# 1. NUEVO BLOQUE HTML CON EL TRÁILER
new_html = """<!-- HTML SERIES EXPLORER -->
    <div id="media-trailer-container" style="display: none; margin: 20px 0;">
        <h3 id="trailer-title" style="color: white; font-size: 1.1rem; margin-bottom: 12px; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Tráiler</h3>
        <div style="position: relative; padding-bottom: 56.25%; height: 0; overflow: hidden; border-radius: 8px; border: 1px solid #1f2937; background: #000;">
            <iframe id="trailer-iframe" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; border: 0;" allowfullscreen></iframe>
        </div>
    </div>
    <div id="series-explorer" style="display: none;">
        <h3 style="color: white; font-size: 1.1rem; margin-bottom: 12px; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Temporadas</h3>
        <div id="seasons-carousel" class="carousel-container"></div>
        <h3 id="episodes-title" style="color: white; font-size: 1.1rem; margin: 15px 0 12px 0; display: none; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Episodios</h3>
        <div id="episodes-carousel" class="carousel-container"></div>
    </div>"""

start_idx = code.find('<!-- HTML SERIES EXPLORER -->')
if start_idx != -1:
    end_idx = code.find('</div>', code.find('<div id="episodes-carousel"', start_idx)) + 6
    if end_idx > 6:
        code = code[:start_idx] + new_html + code[end_idx:]

# 2. NUEVO JAVASCRIPT CON LÓGICA DE TRÁILERS Y POSTERS DE TEMPORADA
new_js_route = """@app.route('/kop_series.js')
def kop_series_js():
    js = '''
    document.addEventListener("DOMContentLoaded", () => {
        const query = new URLSearchParams(window.location.search).get('q');
        if (!query) return;

        // Limpiamos el query por si tiene formato S01E01 para buscar la serie base
        const baseQuery = query.replace(/S\\\\d+E\\\\d+/i, '').trim();

        // Buscamos simultáneamente en series y películas
        Promise.all([
            fetch(`https://v3-cinemeta.strem.io/catalog/series/top/search=${encodeURIComponent(baseQuery)}.json`).then(r=>r.json()).catch(()=>({})),
            fetch(`https://v3-cinemeta.strem.io/catalog/movie/top/search=${encodeURIComponent(baseQuery)}.json`).then(r=>r.json()).catch(()=>({}))
        ]).then(([seriesData, movieData]) => {
            const seriesMeta = (seriesData.metas && seriesData.metas.length > 0) ? seriesData.metas[0] : null;
            const movieMeta = (movieData.metas && movieData.metas.length > 0) ? movieData.metas[0] : null;

            let match = null;
            let type = '';

            if (seriesMeta && query.match(/S\\\\d+E\\\\d+/i)) {
                match = seriesMeta; type = 'series';
            } else if (seriesMeta && !movieMeta) {
                match = seriesMeta; type = 'series';
            } else if (movieMeta && !seriesMeta) {
                match = movieMeta; type = 'movie';
            } else if (seriesMeta && movieMeta) {
                match = seriesMeta; type = 'series';
            }

            if (!match) return;

            fetch(`https://v3-cinemeta.strem.io/meta/${type}/${match.imdb_id}.json`)
            .then(res => res.json())
            .then(metaData => {
                const meta = metaData.meta;
                
                // 1. LÓGICA DEL TRÁILER
                if (meta.trailer) {
                    const tCont = document.getElementById('media-trailer-container');
                    const tFrame = document.getElementById('trailer-iframe');
                    const tTitle = document.getElementById('trailer-title');
                    if (tCont && tFrame) {
                        tCont.style.display = 'block';
                        tFrame.src = `https://www.youtube.com/embed/${meta.trailer}?controls=1`;
                        if (type === 'movie') {
                            tTitle.innerText = `Tráiler - ${meta.name}`;
                        }
                    }
                }

                // 2. LÓGICA DE TEMPORADAS (Solo si es serie)
                if (type === 'series' && meta.videos) {
                    const seasons = {};
                    meta.videos.forEach(v => {
                        if (v.season === 0) return; 
                        if (!seasons[v.season]) seasons[v.season] = [];
                        seasons[v.season].push(v);
                    });
                    renderSeasons(seasons, meta.name, meta.poster, meta.imdb_id, meta.trailer);
                }
            });
        });

        function renderSeasons(seasons, seriesName, mainPoster, imdbId, hasTrailer) {
            const container = document.getElementById('series-explorer');
            const sc = document.getElementById('seasons-carousel');
            if (!container || !sc || Object.keys(seasons).length === 0) return;
            container.style.display = 'block';
            let first = null;
            
            for (const [sNum, eps] of Object.entries(seasons)) {
                const card = document.createElement('div');
                card.className = 'season-card';
                
                // Integración con Metahub para el poster específico de la temporada
                const seasonPoster = `https://images.metahub.space/poster/medium/${imdbId}:${sNum}/img`;
                
                // Fallback: Si falla el poster de temporada, carga el general de la serie
                card.innerHTML = `<img src="${seasonPoster}" onerror="this.onerror=null;this.src='${mainPoster}';"><div class="season-title">Temp ${sNum}</div>`;
                
                card.onclick = () => {
                    document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
                    card.classList.add('active');
                    
                    // Actualizar el título del tráiler dinámicamente
                    if (hasTrailer) {
                        const tTitle = document.getElementById('trailer-title');
                        if (tTitle) tTitle.innerText = `Tráiler - Temporada ${sNum}`;
                    }

                    renderEpisodes(eps, sNum, seriesName);
                };
                
                sc.appendChild(card);
                if (!first) first = card;
            }
            if(first) first.click();
        }

        function renderEpisodes(eps, sNum, seriesName) {
            const ec = document.getElementById('episodes-carousel');
            const etitle = document.getElementById('episodes-title');
            ec.innerHTML = '';
            etitle.style.display = 'block';
            etitle.innerText = `Temporada ${sNum}`;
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
    return js, 200, {'Content-Type': 'application/javascript'}"""

code = re.sub(r'@app\.route\(\'/kop_series\.js\'\).*?return js, 200, \{\'Content-Type\': \'application/javascript\'\}', new_js_route, code, flags=re.DOTALL)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("POSTERS_DE_TEMPORADA_Y_TRAILERS_LISTOS")
