import re

with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# 1. Buscar la construccion del magnet en la funcion de Nyaa
match = re.search(r'mag\s*=\s*f"magnet:\?xt=urn:btih:\{h\}&dn=\{urllib\.parse\.quote\(title\)\}\{TRACKERS\}"', c)

if match:
    old_line = match.group(0)
    # 2. Reemplazarlo añadiendo los trackers de anime
    new_line = old_line + ' + "&tr=http%3A%2F%2Fnyaa.tracker.wf%3A7777%2Fannounce&tr=udp%3A%2F%2Ftracker.doko.moe%3A6969%2Fannounce"'
    
    c = c.replace(old_line, new_line)
    
    with open('app.py', 'w', encoding='utf-8') as f:
        f.write(c)
    print("TRACKERS_DE_ANIME_INYECTADOS")
else:
    print("NO_SE_ENCONTRO_LA_LINEA_DEL_MAGNET_DE_NYAA")
