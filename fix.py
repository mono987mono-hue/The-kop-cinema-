import re

with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# 1. Reparar el botón del logo en el HTML
c = re.sub(
    r'<button type="button" class="kop-brand-btn" onclick="[^"]+" title="Abrir The Kop Cinema">',
    r'<button type="button" class="kop-brand-btn" onclick="window.location.href=\'/\'" title="Abrir The Kop Cinema">',
    c
)

# 2. Reparar la función BackNav en JS
c = re.sub(
    r'function handleKopBackNav\(\)\s*\{[^}]*\}',
    r'function handleKopBackNav() { window.location.href = "/"; }',
    c
)

# 3. Reparar openKopPreview y asegurar brackets correctos
start_marker = 'function openKopPreview(id, type, title) {'
end_marker = 'function closeKopPreview() {'
idx1 = c.find(start_marker)
idx2 = c.find(end_marker)

new_func = """function openKopPreview(id, type, title) {
  if (kopPressTimer) clearTimeout(kopPressTimer);
  kopPressTimer = null;
  kopCurrentPreviewTitle = title;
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
    if (sEl) sEl.textContent = d.overview || 'Sin sinopsis disponible.';
    if (vBox) {
      if (d.trailer_key) {
        vBox.innerHTML = '<iframe src="https://www.youtube.com/embed/' + d.trailer_key + '?autoplay=1&rel=0" allowfullscreen style="width:100%;height:100%;border:none;"></iframe><a href="https://www.youtube.com/watch?v=' + d.trailer_key + '" target="_blank" style="position:absolute;bottom:6px;right:6px;background:rgba(0,0,0,0.85);color:#ff2a4b;font-size:0.72rem;font-weight:700;padding:4px 8px;border-radius:6px;text-decoration:none;border:1px solid rgba(255,42,75,0.4);">▶ YouTube</a>';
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
"""

if idx1 != -1 and idx2 != -1:
    c = c[:idx1] + new_func + '\n' + c[idx2:]

with open('app.py', 'w', encoding='utf-8') as f:
    f.write(c)

print("REPARACION_SINTAXIS_COMPLETA")
