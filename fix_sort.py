with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

old_sort = "nyaa_results.sort(key=sort_direct)"
new_sort = """def _sort_nyaa(item):
            try:
                return (item.get('priority', 4), -int(str(item.get('seeds', 0)).replace(',', '').strip()))
            except:
                return (item.get('priority', 4), 0)
        nyaa_results.sort(key=_sort_nyaa)"""

if old_sort in c:
    c = c.replace(old_sort, new_sort)
    with open('app.py', 'w', encoding='utf-8') as f:
        f.write(c)
    print("ERROR_DE_ORDENAMIENTO_CORREGIDO")
else:
    print("EL_ERROR_YA_ESTABA_CORREGIDO_O_NO_SE_ENCONTRO")
