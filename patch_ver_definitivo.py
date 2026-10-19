import os, re, subprocess, tempfile, py_compile

targets = [f for f in ("app.py", "app_respaldo.py") if os.path.exists(f)]

SAFE_PARSE_FN = r'''function kopParseSrtOrVtt(txt) {
  var cues = [];
  if (!txt) return cues;
  var nl = String.fromCharCode(10), cr = String.fromCharCode(13);
  var rawLines = txt.split(cr).join('').split(nl);
  var blocks = [], cur = [];
  for (var k = 0; k < rawLines.length; k++) {
    var trimmed = rawLines[k].trim();
    if (trimmed === '') {
      if (cur.length > 0) { blocks.push(cur); cur = []; }
    } else {
      cur.push(trimmed);
    }
  }
  if (cur.length > 0) blocks.push(cur);
  var timeRe = /(\d{1,2}):(\d{2}):(\d{2})[,\.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,\.](\d{1,3})/;
  for (var i = 0; i < blocks.length; i++) {
    var lines = blocks[i];
    for (var j = 0; j < lines.length; j++) {
      var m = lines[j].match(timeRe);
      if (m) {
        var s = parseInt(m[1],10)*3600 + parseInt(m[2],10)*60 + parseInt(m[3],10) + parseInt(m[4].padEnd(3,'0'),10)/1000;
        var e = parseInt(m[5],10)*3600 + parseInt(m[6],10)*60 + parseInt(m[7],10) + parseInt(m[8].padEnd(3,'0'),10)/1000;
        var subTxt = lines.slice(j + 1).join('<br>').replace(/<[^>]+>/g, function(tag){
          return /^<\/?(b|i|br)>$/i.test(tag) ? tag : '';
        }).replace(/\{[^}]+\}/g, '').trim();
        if (subTxt) cues.push({ start: s, end: e, text: subTxt });
        break;
      }
    }
  }
  return cues;
}

'''

for path in targets:
    with open(path, "r", encoding="utf-8") as f:
        code = f.read()

    pattern_parse = re.compile(
        r"function kopParseSrtOrVtt\(txt\)\s*\{.*?(?=function kopLoadSubIntoOverlay)",
        re.DOTALL
    )
    code = pattern_parse.sub(lambda _: SAFE_PARSE_FN, code)

    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    py_compile.compile(path, doraise=True)

    # Extraer el bloque JS del reproductor tal como Python lo interpreta en memoria y verificarlo con Node.js
    ns = {}
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()
    m_html = re.search(r'HTML = """(.*?)"""\n\nDIRECT_CARD_TEMPLATE', src, re.DOTALL)
    if m_html:
        rendered_html = eval('"""' + m_html.group(1) + '"""')
        scripts = re.findall(r'<script[^>]*>(.*?)</script>', rendered_html, re.DOTALL)
        for idx, sc in enumerate(scripts):
            sc_clean = re.sub(r"\{\{.*?\}\}", '""', sc)
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                tf.write(sc_clean)
                tname = tf.name
            chk = subprocess.run(["node", "--check", tname], capture_output=True, text=True)
            os.remove(tname)
            if chk.returncode != 0:
                print(f"⚠️ Error JS en script #{idx+1}:\n{chk.stderr}")
            else:
                print(f"✅ Script JS #{idx+1} verificado con Node (0 errores)")

    print(f"🎉 Botones Ver y Copiar Magnet listos en {path}")
