import re

with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# 1. Crear e inyectar la funcion search_nyaa()
nyaa_func = """def search_nyaa(query_en):
    results = []
    import re, urllib.parse
    url = f"https://nyaa.media/?page=rss&q={urllib.parse.quote(query_en)}&c=1_0&f=0"
    try:
        resp = scraper.get(url, headers=HEADERS, timeout=6)
        if resp.status_code == 200:
            items = re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
            for item in items[:25]:
                title_m = re.search(r'<title><!\[CDATA\[(.*?)\]\]></title>', item)
                if not title_m: title_m = re.search(r'<title>(.*?)</title>', item)
                title = title_m.group(1) if title_m else ''
                
                h_m = re.search(r'<nyaa:infoHash>(.*?)</nyaa:infoHash>', item)
                if not h_m: continue
                h = h_m.group(1).strip().lower()
                
                sz_m = re.search(r'<nyaa:size>(.*?)</nyaa:size>', item)
                sz_str = sz_m.group(1) if sz_m else 'N/D'
                
                sd_m = re.search(r'<nyaa:seeders>(.*?)</nyaa:seeders>', item)
                seeds = sd_m.group(1) if sd_m else '0'
                
                nl = title.lower()
                is_multi = False
                priority = 4
                multi_kws = ["multi", "dual audio", "multisub", "multiple subs", "multi-subs", "multi-audio"]
                if any(k in nl for k in multi_kws):
                    is_multi = True; priority = 1; audio = 'Multi (Audio/Subs)'
                else:
                    audio = 'Japonés / Subs'; priority = 4
                    
                quality = '1080p' if '1080' in nl else ('4K' if '2160' in nl or '4k' in nl else 'HD')
                mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(title)}{TRACKERS}"
                
                results.append({'title': title, 'detail_url': mag, 'hash': h, 'size': sz_str, 'seeds': seeds, 'source': 'Nyaa Anime', 'quality': quality, 'audio': audio, 'is_multi': is_multi, 'is_latino': False, 'priority': priority, 'instant_rd': False})
    except Exception as e: pass
    return results

"""
if 'def search_nyaa' not in c:
    c = c.replace('def search_thepiratebay', nyaa_func + 'def search_thepiratebay')

# 2. Agregar CSS para la pestaña rosa de Anime
if '.active-nyaa' not in c:
    c = c.replace('.tab-nav-btn.active-direct .tab-count { background: rgba(16,185,129,0.25); color: #6ee7b7; }',
                  '.tab-nav-btn.active-direct .tab-count { background: rgba(16,185,129,0.25); color: #6ee7b7; }\n.tab-nav-btn.active-nyaa { color: #f472b6; border-bottom: 3px solid #ec4899; }\n.tab-nav-btn.active-nyaa .tab-count { background: rgba(236,72,153,0.25); color: #fbcfe8; }')

# 3. Reescribir JS para soportar 3 pestañas
old_js = """function switchSectionTab(tab) {
  const dmmSection = document.getElementById('section-dmm');
  const directSection = document.getElementById('section-direct');
  const dmmBtn = document.getElementById('tab-btn-dmm');
  const directBtn = document.getElementById('tab-btn-direct');

  if (tab === 'dmm') {
    if (dmmSection) dmmSection.style.display = 'block';
    if (directSection) directSection.style.display = 'none';
    if (dmmBtn) dmmBtn.classList.add('active-dmm');
    if (directBtn) directBtn.classList.remove('active-direct');
  } else {
    if (dmmSection) dmmSection.style.display = 'none';
    if (directSection) directSection.style.display = 'block';
    if (dmmBtn) dmmBtn.classList.remove('active-dmm');
    if (directBtn) directBtn.classList.add('active-direct');
  }
}"""
new_js = """function switchSectionTab(tab) {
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
}"""
if 'tabs.forEach' not in c:
    c = c.replace(old_js, new_js)

# 4. Inyectar botón de pestaña en HTML
nyaa_tab_btn = """
  <button type="button" id="tab-btn-nyaa" class="tab-nav-btn {% if dmm_results|length == 0 and direct_results|length == 0 %}active-nyaa{% endif %}" onclick="switchSectionTab('nyaa')">
    🌸 Nyaa Anime <span class="tab-count" id="nyaa-tab-count">{{ nyaa_results|length }}</span>
  </button>
</div>"""
if '🌸 Nyaa Anime' not in c:
    c = c.replace('📁 Torrents Directos <span class="tab-count" id="direct-tab-count">{{ direct_results|length }}</span>\n  </button>\n</div>',
                  '📁 Torrents Directos <span class="tab-count" id="direct-tab-count">{{ direct_results|length }}</span>\n  </button>' + nyaa_tab_btn)
    c = c.replace('{% if dmm_results|length == 0 %}active-direct{% endif %}', '{% if dmm_results|length == 0 and direct_results|length > 0 %}active-direct{% endif %}')

# 5. Inyectar Sección y tarjetas de Nyaa
nyaa_section = """
<div id="section-nyaa" class="tab-content" style="display: {% if dmm_results|length == 0 and direct_results|length == 0 %}block{% else %}none{% endif %};">
  <div class="section-title">🌸 Nyaa Anime ({{ nyaa_results|length }})</div>
  <div class="filter-container">
    <button class="filter-btn filter-btn-1080" onclick="toggleFilter('1080', 'section-nyaa')">1080p</button>
    <button class="filter-btn multi filter-btn-multi" style="border-color:#ec4899; color:#fbcfe8;" onclick="toggleFilter('multi', 'section-nyaa')">⭐ Multi / Dual</button>
  </div>
  <div id="nyaa-cards-list">
  {% if nyaa_results %}
    {% for r in nyaa_results %}
    <div class="torrent-card {% if r.is_multi %}highlight-multi{% endif %}" data-multi="{{ 'true' if r.is_multi else 'false' }}" data-quality="{{ r.quality }}" style="border-color: rgba(236,72,153,0.35);">
      <div class="torrent-title">
        {% if r.is_multi %}<span style="color:#f59e0b; margin-right:3px;">⭐</span>{% endif %}
        {{ r.title }}
      </div>
      <div style="margin-bottom:8px; display:flex; flex-wrap:wrap; gap:4px; align-items:center;">
        <span class="badge badge-source" style="background:#ec4899; color:#fff; font-weight:bold;">{{ r.source }}</span>
        <span class="badge"><b>{{ r.quality }}</b></span>
        <span class="badge" style="{% if r.is_multi %}background:rgba(236,72,153,0.2); color:#fbcfe8; border:1px solid rgba(236,72,153,0.3);{% endif %}">{{ r.audio }}</span>
        <span class="badge">{{ r.size }}</span>
        <span class="badge">Seeds: {{ r.seeds }}</span>
      </div>
      <div class="actions-row">
        {% if r.detail_url.startswith('magnet:') %}
        <a class="btn-open" style="background:#ec4899; color:#fff;" href="{{ r.detail_url }}">Descargar / Abrir</a>
        {% else %}
        <a class="btn-open" style="background:#ec4899; color:#fff;" href="/play?url={{ r.detail_url | urlencode }}&source={{ r.source }}">Descargar / Abrir</a>
        {% endif %}
      </div>
    </div>
    {% endfor %}
  {% else %}
    <div style="background:#111827; border:1px solid #1e293b; border-radius:12px; padding:20px; text-align:center; color:#94a3b8; font-size:0.85rem;">
      No se encontraron torrents en Nyaa para esta búsqueda.
    </div>
  {% endif %}
  </div>
</div>
"""
if 'id="section-nyaa"' not in c:
    c = c.replace('</div><!-- /main-search-content -->', nyaa_section + '\n</div><!-- /main-search-content -->')

# 6. Actualizar lógica Backend Python (Variables, Caché y Hilos)
c = c.replace('direct_results = []\n    meta = {}', 'direct_results = []\n    nyaa_results = []\n    meta = {}')
if "nyaa_results=cached.get('nyaa_results', [])" not in c:
    c = c.replace('direct_results=cached[\'direct_results\'],', 'direct_results=cached[\'direct_results\'],\n                nyaa_results=cached.get(\'nyaa_results\', []),')

if 'fut_nyaa = GLOBAL_EXECUTOR.submit(search_nyaa' not in c:
    c = c.replace('fut_cine = GLOBAL_EXECUTOR.submit(search_cinecalidad, target_es)', 'fut_cine = GLOBAL_EXECUTOR.submit(search_cinecalidad, target_es)\n        fut_nyaa = GLOBAL_EXECUTOR.submit(search_nyaa, target_en)')
    c = c.replace('all_futures = [fut_dmm, fut_subs] + list(direct_map.values())', 'all_futures = [fut_dmm, fut_subs, fut_nyaa] + list(direct_map.values())')

nyaa_resolve = """
        try:
            if fut_nyaa in done:
                nyaa_results = fut_nyaa.result() or []
            else:
                nyaa_results = fut_nyaa.result(timeout=1.0) or []
        except Exception:
            nyaa_results = []
        nyaa_results.sort(key=sort_direct)
        nyaa_results = filter_clean_results(nyaa_results)
"""
if 'nyaa_results = filter_clean_results(nyaa_results)' not in c:
    c = c.replace('pending_futures = []\n        for name, f in direct_map.items():', nyaa_resolve + '\n        pending_futures = []\n        for name, f in direct_map.items():')

if "'nyaa_results': nyaa_results" not in c:
    c = c.replace("'direct_results': list(direct_results)", "'direct_results': list(direct_results),\n                    'nyaa_results': nyaa_results")
    c = c.replace("'direct_results': direct_results\n            }", "'direct_results': direct_results,\n                'nyaa_results': nyaa_results\n            }")

if 'nyaa_results=nyaa_results' not in c:
    c = c.replace('direct_results=direct_results,\n        results=direct_results,', 'direct_results=direct_results,\n        nyaa_results=nyaa_results,\n        results=direct_results,')

with open('app.py', 'w', encoding='utf-8') as f:
    f.write(c)
print('NYAA_ANIME_IMPLEMENTADO_CON_EXITO')
