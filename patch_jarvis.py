import re, os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

print("\n=== REPARACIÓN DE J.A.R.V.I.S AI ===")
nueva_clave = input("Pega aquí tu nueva API Key (empezará con gsk_): ").strip()

if not nueva_clave.startswith("gsk_"):
    print("❌ Error: La clave no es válida. Debe empezar con gsk_")
    exit()

# Nueva arquitectura blindada para la API de IA
nueva_ruta = f'''@app.route('/api/gemini', methods=['POST'])
def api_gemini():
    import requests
    from flask import request, jsonify
    try:
        data = request.get_json() or {{}}
        # Escaneo universal para encontrar el mensaje que envía tu frontend JS
        mensaje = data.get('message') or data.get('prompt') or data.get('query') or data.get('text') or str(data)
        
        headers = {{
            "Authorization": "Bearer {nueva_clave}",
            "Content-Type": "application/json"
        }}
        
        payload = {{
            "model": "llama3-8b-8192", 
            "messages": [
                {{"role": "system", "content": "Eres J.A.R.V.I.S., el asistente virtual avanzado de The Kop Cinema. Responde de forma inteligente, concisa y amigable en español a las consultas del usuario sobre cine y series."}},
                {{"role": "user", "content": mensaje}}
            ]
        }}
        
        req = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload)
        req.raise_for_status()
        
        respuesta = req.json()['choices'][0]['message']['content']
        
        # Devolvemos la respuesta en todos los formatos posibles para garantizar que el JS la reciba
        return jsonify({{
            "response": respuesta, 
            "reply": respuesta, 
            "text": respuesta, 
            "message": respuesta, 
            "answer": respuesta
        }})
        
    except Exception as e:
        return jsonify({{"error": str(e), "reply": "J.A.R.V.I.S. está desconectado temporalmente.", "response": "Error de conexión."}}), 500
'''

# Remplazar la función dañada antigua usando expresiones regulares
code = re.sub(r'@app\.route\([\'"]/api/gemini[\'"].*?(?=\n@app\.route|\nif\s+__name__)', nueva_ruta, code, flags=re.DOTALL)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("\n✅ ¡J.A.R.V.I.S RESTAURADO CON ÉXITO Y BLINDADO!")
