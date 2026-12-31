import os, re

FILE = os.path.expanduser("~/kopstream/app.py")
with open(FILE, "r", encoding="utf-8") as f:
    content = f.read()

# 1. Corregir la advertencia de sintaxis (\w -> \\w)
content = content.replace(r"/^[^\w\s\u00C0-\u017F\+]+/", r"/^[^\\w\\s\\u00C0-\\u017F\\+]+/")

# 2. Alinear correctamente el bloque de Addon Latam (forzar 8 espacios exactos)
content = re.sub(r'^[ \t]+ep_match =', '        ep_match =', content, flags=re.MULTILINE)
content = re.sub(r'^[ \t]+s_num = int', '        s_num = int', content, flags=re.MULTILINE)
content = re.sub(r'^[ \t]+e_num = int', '        e_num = int', content, flags=re.MULTILINE)
content = re.sub(r'^[ \t]+fut_latam =', '        fut_latam =', content, flags=re.MULTILINE)
content = re.sub(r'^[ \t]+fut_cine =', '        fut_cine =', content, flags=re.MULTILINE)

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("✅ Errores corregidos con éxito. ¡Ya puedes iniciar el servidor!")
