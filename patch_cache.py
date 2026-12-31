import re, os, time

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# 1. PURGAR HTML ANTERIOR Y REINSERAR CON CONTENEDOR DE TRÁILER
new_html = """
    <!-- HTML SERIES EXPLORER -->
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
    </div>
"""

# Limpiar cualquier rastro del explorer viejo (con o sin trailer)
code = re.sub(r'<!-- HTML SERIES EXPLORER -->.*?(<div id="episodes-carousel"[^>]*></div>\s*</div>)', '', code, flags=re.DOTALL)
code = re.sub(r'<div id="media-trailer-container".*?(<div id="episodes-carousel"[^>]*></div>\s*</div>\s*</div>)', '', code, flags=re.DOTALL)

# Inyectar el HTML fresco
lines = code.split('\n')
for i, line in enumerate(lines):
    if "Portales Oficiales" in line or "Abrir en Portales Oficiales" in line:
        lines.insert(i, new_html.strip())
        break
code = '\n'.join(lines)

# 2. DEFINIR EL JAVASCRIPT AVANZADO (Con Metahub y Fallback de Tráiler)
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
                
                // Extracción agresiva de Tráiler
                let trailerId = meta.trailer;
                if (!trailerId && meta.trailers && meta.trailers.length > 0) trailerId = meta.trailers[0].source;

                if (trailerId) {
                    const tCont = document.getElementById('media-trailer-container');
                    const tFrame = document.getElementById('trailer-iframe');
                    const tTitle = document.getElementById('trailer-title');
                    if (tCont && tFrame) {
                        tCont.style.display = 'block';
                        tFrame.src = `https://www.youtube.com/embed/${trailerId}?controls=1`;
                        if (type === 'movie' && tTitle) tTitle.innerText = `Tráiler - ${meta.name}`;
                    }
                }

                if (type === 'series' && meta.videos) {
                    const seasons = {};
                    meta.videos.forEach(v => {
                        if (v.season === 0) return; 
                        if (!seasons[v.season]) seasons[v.season] = [];
                        seasons[v.season].push(v);
                    });
                    renderSeasons(seasons, meta.name, meta.poster, match.imdb_id, trailerId);
                }
            });
        });

        function renderSeasons(seasons, seriesName, mainPoster, imdbId, trailerId) {
            const container = document.getElementById('series-explorer');
            const sc = document.getElementById('seasons-carousel');
            if (!container || !sc || Object.keys(seasons).length === 0) return;
            container.style.display = 'block';
            let first = null;
            
            for (const [sNum, eps] of Object.entries(seasons)) {
                const card = document.createElement('div');
                card.className = 'season-card';
                
                // Petición de Poster a Metahub por Temporada
                const seasonPoster = `https://images.metahub.space/poster/medium/${imdbId}:${sNum}/img`;
                
                card.innerHTML = `<img src="${seasonPoster}" onerror="this.onerror=null;this.src='${mainPoster}';"><div class="season-title">Temp ${sNum}</div>`;
                
                card.onclick = () => {
                    document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
                    card.classList.add('active');
                    
                    if (trailerId) {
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

code = re.sub(r'@app\.route\(\'/kop_series\.js\'\).*?return js, 200, \{\'Content-Type\': \'application/javascript\'\}', new_js.strip(), code, flags=re.DOTALL)

# 3. APLICAR CACHE BUSTER (Forzar al navegador a descargar el nuevo código)
version = str(int(time.time()))
code = re.sub(r'<script src="/kop_series\.js(\?v=\d+)?"></script>', f'<script src="/kop_series.js?v={version}"></script>', code)
code = re.sub(r'<link rel="stylesheet" href="/kop_series\.css(\?v=\d+)?">', f'<link rel="stylesheet" href="/kop_series.css?v={version}">', code)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("PARCHE_APLICADO_CACHÉ_VENCIDA")
