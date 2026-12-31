with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# 1. Añadir el filtro de ordenamiento por "seeders" descendente a la URL de Nyaa
old_url = 'url = f"https://nyaa.media/?page=rss&q={urllib.parse.quote(query_en)}&c=1_0&f=0"'
new_url = 'url = f"https://nyaa.media/?page=rss&q={urllib.parse.quote(query_en)}&c=1_0&f=0&s=seeders&o=desc"'
if old_url in c:
    c = c.replace(old_url, new_url)

# 2. Cambiar la variable de búsqueda: En vez de target_en (Kanji), usar 'q' (Input original del usuario)
old_call = 'fut_nyaa = GLOBAL_EXECUTOR.submit(search_nyaa, target_en)'
new_call = 'fut_nyaa = GLOBAL_EXECUTOR.submit(search_nyaa, q)'
if old_call in c:
    c = c.replace(old_call, new_call)

with open('app.py', 'w', encoding='utf-8') as f:
    f.write(c)

print("NYAA_OPTIMIZADO_CORRECTAMENTE")
