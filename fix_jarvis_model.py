import re, os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# 1. Recuperar la clave gsk_ existente automáticamente
key_match = re.search(r'gsk_[A-Za-z0-9_\-]+', code)
if not key_match:
    api_key = input("Introduce tu clave Groq (gsk_...): ").strip()
else:
    api_key = key_match.group(0)
    print(f"Clave detectada en app.py: {api_key[:8]}...")

# 2. Nueva ruta con el modelo oficial activo llama-3.1-8b-instant
nueva_ruta = f'''@app.route('/api/gemini', methods=['POST'])
def api_gemini():
    import requests
    from flask import request, jsonify
    try:
        data = request.get_json(silent=True) or request.form.to_dict() or {{}}
        mensaje = (data.get('message') or data.get('prompt') or data.get('query') or 
                   data.get('text') or data.get('q') or str(data))
        if isinstance(mensaje, list):
            mensaje = str(mensaje[-1])
        
        headers = {{
            "Authorization": "Bearer {api_key}",
            "Content-Type": "application/json"
        }}
        
        payload = {{
            "model": "llama-3.1-8b-instant",
            "messages": [
                {{"role": "system", "content": "Eres J.A.R.V.I.S., el asistente de IA de The Kop Cinema. Responde en español de forma amigable, natural y concisa a dudas sobre películas, series, duraciones y tramas."}},
                {{"role": "user", "content": str(mensaje)}}
            ]
        }}
        
        req = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=15)
        
        if req.status_code != 200:
            print(f"\\n[ERROR GROQ {{req.status_code}}]: {{req.text}}")
            return jsonify({{"reply": "Error Groq: " + req.text, "response": req.text}}), 200
            
        respuesta = req.json()['choices'][0]['message']['content']
        print(f"\\n[J.A.R.V.I.S OK]: Respondido con éxito")
        
        return jsonify({{
            "response": respuesta,
            "reply": respuesta,
            "text": respuesta,
            "message": respuesta,
            "answer": respuesta
        }})
    except Exception as e:
        print(f"\\n[ERROR BACKEND JARVIS]: {{e}}")
        return jsonify({{"reply": f"Error interno: {{e}}", "response": str(e)}}), 200
'''

code = re.sub(r'@app\.route\([\'"]/api/gemini[\'"].*?(?=\n@app\.route|\nif\s+__name__)', nueva_ruta, code, flags=re.DOTALL)

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("MODELO_ACTUALIZADO_A_LLAMA_3.1_INSTANT")
