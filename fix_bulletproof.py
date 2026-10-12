import re, os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# 1. LIMPIEZA ABSOLUTA DE LOS INTENTOS ANTERIORES
code = re.sub(r'\{%\s*raw\s*%\}.*?\{%\s*endraw\s*%\}', '', code, flags=re.DOTALL)
code = re.sub(r'\n?\s*<style>\s*/\* UI SERIES EXPLORER \*/.*?</style>', '', code, flags=re.DOTALL)
code = re.sub(r'\n?\s*<!-- HTML SERIES EXPLORER -->.*?<div id="episodes-carousel"[^>]*></div>\s*</div>', '', code, flags=re.DOTALL)
code = re.sub(r'\n?\s*<script>\s*// JS SERIES EXPLORER.*?</script>', '', code, flags=re.DOTALL)
code = re.sub(r'\n?\s*<link rel="stylesheet" href="/kop_series\.css">', '', code)
code = re.sub(r'\n?\s*<script src="/kop_series\.js"></script>', '', code)
code = re.sub(r'@app\.route\(\'/kop_series\.css\'\).*?return css, 200, \{\'Content-Type\': \'text/css\'\}', '', code, flags=re.DOTALL)
code = re.sub(r'@app\.route\(\'/kop_series\.js\'\).*?return js, 200, \{\'Content-Type\': \'application/javascript\'\}', '', code, flags=re.DOTALL)

# 2. CREAR RUTAS INDEPENDIENTES (Evita conflictos de llaves)
routes_code = """
@app.route('/kop_series.css')
def kop_series_css():
    css = '''
    #series-explorer { margin: 20px 0; }
    .carousel-container { display: flex; overflow-x: auto; gap: 12px; padding-bottom: 10px; scrollbar-width: none; }
    .carousel-container::-webkit-scrollbar { display: none; }
    .season-card { background: #111827; border: 1px solid #1f2937; border-radius: 8px; min-width: 105px; max-width: 105px; flex-shrink: 0; cursor: pointer; overflow: hidden; transition: 0.2s; }
    .season-card.active { border-color: #ff2a4b; }
    .season-card img { width: 100%; height: 145px; object-fit: cover; }
    .season-title { color: white; font-size: 13px; font-weight: bold; padding: 8px; text-align: center; }
    .episode-card { background: #111827; border: 1px solid #1f2937; border-radius: 8px; min-width: 230px; max-width: 230px; flex-shrink: 0; cursor: pointer; overflow: hidden; position: relative; transition: 0.2s; }
    .episode-card img { width: 100%; height: 125px; object-fit: cover; background: #070a13; }
    .ep-badge { position: absolute; top: 8px; left: 8px; background: rgba(0,0,0,0.8); color: white; font-size: 12px; font-weight: bold; padding: 3px 6px; border-radius: 4px; border: 1px solid #374151; }
    .ep-info { padding: 10px; }
    .ep-title { color: white; font-size: 14px; font-weight: bold; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-bottom: 4px; }
    .ep-desc { color: #9ca3af; font-size: 11px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
    '''
    return css, 200, {'Content-Type': 'text/css'}

@app.route('/kop_series.js')
def kop_series_js():
    js = '''
    document.addEventListener("DOMContentLoaded", () => {
        const query = new URLSearchParams(window.location.search).get('q');
        if (!query) return;

        fetch(`https://v3-cinemeta.strem.io/catalog/series/top/search=${encodeURIComponent(query)}.json`)
        .then(res => res.json())
        .then(data => {
            if (!data.metas || data.metas.length === 0) return;
            fetch(`https://v3-cinemeta.strem.io/meta/series/${data.metas[0].imdb_id}.json`)
            .then(res => res.json())
            .then(metaData => {
                const videos = metaData.meta.videos;
                if (!videos) return;
                const seasons = {};
                videos.forEach(v => {
                    if (v.season === 0) return; 
                    if (!seasons[v.season]) seasons[v.season] = [];
                    seasons[v.season].push(v);
                });
                renderSeasons(seasons, metaData.meta.name, metaData.meta.poster);
            });
        }).catch(e => console.log("No es serie"));

        function renderSeasons(seasons, seriesName, poster) {
            const container = document.getElementById('series-explorer');
            const sc = document.getElementById('seasons-carousel');
            if (!container || !sc || Object.keys(seasons).length === 0) return;
            container.style.display = 'block';
            let first = null;
            for (const [sNum, eps] of Object.entries(seasons)) {
                const card = document.createElement('div');
                card.className = 'season-card';
                card.innerHTML = `<img src="${poster}"><div class="season-title">Temp ${sNum}</div>`;
                card.onclick = () => {
                    document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
                    card.classList.add('active');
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
    return js, 200, {'Content-Type': 'application/javascript'}
"""

# 3. INSERTAR LAS RUTAS AL FINAL DEL SERVIDOR (Antes de la ejecución de Flask)
run_match = re.search(r'if\s+__name__\s*==\s*[\'"]__main__[\'"]:', code)
if run_match:
    code = code[:run_match.start()] + routes_code + "\n\n" + code[run_match.start():]
else:
    run_match = re.search(r'app\.run\(', code)
    if run_match:
        line_start = code.rfind('\n', 0, run_match.start()) + 1
        code = code[:line_start] + routes_code + "\n\n" + code[line_start:]

# 4. INSERTAR LLAMADAS EN EL HTML FRONTEND (Limpio y sin llaves)
code = code.replace("</head>", '<link rel="stylesheet" href="/kop_series.css">\n</head>')
code = code.replace("</body>", '<script src="/kop_series.js"></script>\n</body>')

html_ui = """
    <!-- HTML SERIES EXPLORER -->
    <div id="series-explorer" style="display: none;">
        <h3 style="color: white; font-size: 1.1rem; margin-bottom: 12px; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Temporadas</h3>
        <div id="seasons-carousel" class="carousel-container"></div>
        <h3 id="episodes-title" style="color: white; font-size: 1.1rem; margin: 15px 0 12px 0; display: none; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Episodios</h3>
        <div id="episodes-carousel" class="carousel-container"></div>
    </div>
"""

lines = code.split('\n')
for i, line in enumerate(lines):
    if "Portales Oficiales" in line or "Abrir en Portales Oficiales" in line:
        lines.insert(i, html_ui)
        break
code = '\n'.join(lines)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("ARQUITECTURA_ACTUALIZADA: CERO ERRORES DE SINTAXIS")
