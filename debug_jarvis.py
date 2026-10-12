import os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

print("\n=== RUTAS DEL SERVIDOR ===")
for i, line in enumerate(lines):
    if "@app.route" in line:
        print(line.strip())

print("\n=== LLAMADAS DEL CHAT (JS) ===")
for i, line in enumerate(lines):
    if "fetch(" in line and ("jarvis" in line.lower() or "chat" in line.lower() or "api" in line.lower()):
        print(line.strip())
