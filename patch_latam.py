import os

FILE = os.path.expanduser("~/kopstream/app.py")
with open(FILE, "r", encoding="utf-8") as f:
    content = f.read()

# 1. El codigo de la nueva funcion
func_code = r'''
ADDON_LATAM_BASE = "https://addonlatam.duckdns.org/A0wrYOb7z4LiG5vrhQwcb-g4"

def search_addon_latam(imdb_id, title_display="", media_type="movie", season=None, episode=None):
    results = []
    if not imdb_id: return results
    endpoint_type = "series" if media_type == "tv" else "movie"
    query_id = f"{imdb_id}:{season}:{episode}" if (media_type == "tv" and season and episode) else imdb_id
    url = f"{ADDON_LATAM_BASE}/stream/{endpoint_type}/{query_id}.json"
    try:
        resp = SESSION.get(url, headers=HEADERS, timeout=4.5)
        if resp.status_code == 200:
            for st in resp.json().get("streams", []):
                s_url = st.get("url", "")
                ih = st.get("infoHash", "").strip().lower()
                blob = f"{st.get('name', '')} {st.get('title', '')}".lower()
                quality = "1080p" if "1080" in blob else ("720p" if "720" in blob else ("4K" if "2160" in blob or "4k" in blob else "HD"))
                if ih: target = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(title_display)}{TRACKERS}"
                elif s_url: target = s_url
                else: continue
                t_tag = st.get("title", "").split("\n")[0].strip()
                card_title = f"{title_display} - {t_tag}" if t_tag else f"{title_display} [{quality}] Latam"
                results.append({'title': card_title, 'detail_url': target, 'hash': ih, 'size': 'Stream Directo', 'seeds': 'Activo', 'source': 'Addon Latam', 'quality': quality, 'audio': 'Latino', 'is_multi': False, 'is_latino': True, 'instant_rd': False, 'priority': 1})
    except Exception: pass
    return results

'''

if "def search_addon_latam" not in content:
    content = content.replace("def search_cinecalidad(query):", func_code + "def search_cinecalidad(query):")

# 2. Inyectar la llamada en paralelo dentro de home()
old_call = "fut_cine = GLOBAL_EXECUTOR.submit(search_cinecalidad, target_es)"
new_call = r'''
        ep_match = re.search(r's(\d+)e(\d+)', q, re.I)
        s_num = int(ep_match.group(1)) if ep_match else None
        e_num = int(ep_match.group(2)) if ep_match else None
        fut_latam = GLOBAL_EXECUTOR.submit(search_addon_latam, imdb_id, target_es, media_type, s_num, e_num)
        fut_cine = GLOBAL_EXECUTOR.submit(search_cinecalidad, target_es)
'''
if "fut_latam =" not in content:
    content = content.replace(old_call, new_call.strip("\n"))

# 3. Actualizar el diccionario direct_map
old_map = "direct_map = {'tpb': fut_tpb, 'yts': fut_yts, 'cine': fut_cine}"
new_map = "direct_map = {'tpb': fut_tpb, 'yts': fut_yts, 'cine': fut_cine, 'latam': fut_latam}"
content = content.replace(old_map, new_map)

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("¡Addon Latam inyectado con éxito! Ya puedes reiniciar tu servidor.")
