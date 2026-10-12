import re, os
p = os.path.expanduser('~/kopstream/app.py')
with open(p, 'r', encoding='utf-8') as f:
    c = f.read()

m = re.search(r'gsk_[A-Za-z0-9_\-]+', c)
k = m.group(0) if m else input("Clave Groq: ").strip()

route = '''@app.route('/api/gemini', methods=['POST'])
def api_gemini():
    import requests
    from flask import request, jsonify
    try:
        d = request.get_json(silent=True) or request.form.to_dict() or {}
        msg = d.get('message') or d.get('prompt') or d.get('query') or d.get('text') or d.get('q') or str(d)
        if isinstance(msg, list): msg = str(msg[-1])
        h = {"Authorization": "Bearer CLAVE_AQUI", "Content-Type": "application/json"}
        b = {"model": "llama-3.1-8b-instant", "messages": [{"role": "system", "content": "Eres J.A.R.V.I.S. de The Kop Cinema. Responde en espanol sobre peliculas y series."}, {"role": "user", "content": str(msg)}]}
        r = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=h, json=b, timeout=15)
        res = r.json()['choices'][0]['message']['content'] if r.status_code == 200 else r.text
        return jsonify({"response": res, "reply": res, "text": res, "message": res})
    except Exception as e:
        return jsonify({"response": str(e), "reply": str(e)}), 200
'''.replace('CLAVE_AQUI', k)

c = re.sub(r"@app\.route\(['\"]/api/gemini['\"].*?(?=\n@app\.route|\nif\s+__name__)", route, c, flags=re.DOTALL)
with open(p, 'w', encoding='utf-8') as f:
    f.write(c)
print("OK_JARVIS_LISTO")
