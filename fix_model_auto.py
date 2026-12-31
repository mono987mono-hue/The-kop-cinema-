import requests, re, os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

key = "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"
headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

print("Consultando el catálogo oficial de Groq...")
res = requests.get("https://api.groq.com/openai/v1/models", headers=headers, timeout=10)

if res.status_code != 200:
    print(f"Error al consultar Groq ({res.status_code}): {res.text}")
    exit(1)

modelos = [m['id'] for m in res.json().get('data', [])]
print(f"Modelos detectados: {len(modelos)}")

# Probar modelos de chat en tiempo real hasta encontrar uno activo
modelo_valido = None
for mod in modelos:
    print(f"Probando {mod}...", end=" ")
    test_payload = {
        "model": mod,
        "messages": [{"role": "user", "content": "hola"}],
        "max_tokens": 10
    }
    try:
        r = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=test_payload, timeout=8)
        if r.status_code == 200:
            print("OK")
            modelo_valido = mod
            break
        else:
            print("DESCARTADO")
    except Exception:
        print("ERROR")

if not modelo_valido:
    print("No se encontró ningún modelo conversacional activo.")
    exit(1)

print(f"\nModelo seleccionado: {modelo_valido}")

# Reemplazar únicamente el nombre del modelo dentro de app.py
nuevo_codigo = re.sub(r'("model":\s*")[^"]+(")', rf'\g<1>{modelo_valido}\g<2>', code)

with open(path, 'w', encoding='utf-8') as f:
    f.write(nuevo_codigo)

print("app.py ACTUALIZADO CON ÉXITO")
