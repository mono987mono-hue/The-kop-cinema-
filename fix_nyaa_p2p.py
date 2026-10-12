with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# 1. Revertir el reproductor para que vuelva a usar P2P Local (Gratis)
old_js = "return b.textContent.indexOf('Debrid Media Manager') >= 0 || b.textContent.indexOf('Nyaa Anime') >= 0;"
new_js = "return b.textContent.indexOf('Debrid Media Manager') >= 0;"
if old_js in c:
    c = c.replace(old_js, new_js)

# 2. Inyectar los Trackers oficiales de Nyaa al magnet para que conecte rápido
nyaa_mag_old = 'mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(title)}{TRACKERS}"'
nyaa_mag_new = '''nyaa_trackers = "&tr=http%3A%2F%2Fnyaa.tracker.wf%3A7777%2Fannounce&tr=udp%3A%2F%2Ftracker.doko.moe%3A6969%2Fannounce"
                mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(title)}{TRACKERS}" + nyaa_trackers'''

if nyaa_mag_old in c:
    c = c.replace(nyaa_mag_old, nyaa_mag_new)

with open('app.py', 'w', encoding='utf-8') as f:
    f.write(c)

print("NYAA_P2P_LOCAL_ARREGLADO")
