import re

s = open("app.py", encoding="utf-8").read()

print("=== 1. BÚSQUEDA DE BOTONES EN EL TEMPLATE HTML ===")
matches = re.findall(r"([^\n]{0,80}(?:▶️|Ver|openStreamModal|startStreamAndOpen|ext-btn|btn-play|stream-btn)[^\n]{0,80})", s)
for m in set(matches[:25]):
    print("  •", m.strip())

print("\n=== 2. CONDICIONES O FUNCIONES QUE DIBUJAN LOS TORRENTS ===")
for fn_name in ["renderTorrentResults", "renderStreamButtons", "openStreamModal", "startStreamAndOpen"]:
    pos = s.find(f"function {fn_name}")
    if pos != -1:
        snippet = s[pos:pos+400].replace("\n", " ")
        print(f"  [{fn_name}] -> {snippet[:120]}...")
    else:
        print(f"  [{fn_name}] -> NO ENCONTRADA")

print("\n=== 3. SECCIÓN DEL MODAL STREAM-MODAL ===")
m_modal = re.search(r'(<div[^>]*id=["\']stream-modal["\'][\s\S]{1,600}?</div>\s*</div>)', s)
if m_modal:
    print(m_modal.group(1)[:400])
