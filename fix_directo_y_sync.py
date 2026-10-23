import os, re, shutil, subprocess, py_compile

with open("app.py", "r", encoding="utf-8") as f:
    code = f.read()

# 1. Corregir el salto de linea en LIVE_VTT_LINES.append("WEBVTT\n\n")
code = code.replace('LIVE_VTT_LINES.append("WEBVTT\n\n")', r'LIVE_VTT_LINES.append("WEBVTT\n\n")')
code = code.replace(
    'LIVE_PROBE["active_s"] = s_idx\n    LIVE_PROBE["sub_ss"] = ss\n    LIVE_PROBE["sub_ss"] = ss',
    'LIVE_PROBE["active_s"] = s_idx\n    LIVE_PROBE["sub_ss"] = ss'
)

with open("app.py", "w", encoding="utf-8") as f:
    f.write(code)
if os.path.exists("app_respaldo.py"):
    shutil.copyfile("app.py", "app_respaldo.py")
py_compile.compile("app.py", doraise=True)
print("✅ app.py compilado sin errores.")

# 2. Actualizar kop_player_pro.js: cambiar - 1.0 por + 1.0 y activar subtitulos en modo Directo
with open("kop_player_pro.js", "r", encoding="utf-8") as f:
    js = f.read()

if "serverSubSS" not in js:
    js = js.replace(
        "var activeSubMode = 'none', activeMkvSIdx = -1, autoSubPicked = false, lastUrl = '';",
        "var activeSubMode = 'none', activeMkvSIdx = -1, autoSubPicked = false, lastUrl = '', serverSubSS = 0;"
    )
    js = js.replace(
        "setTimeout(function() { v.muted = false; v.volume = 1.0; v.src = src; v.load(); var p = v.play(); if (p && p.catch) p.catch(function(){}); }, 80);",
        "if (!kopTvRemux) { fetch('/tv_direct_sub?u=' + encodeURIComponent(kopTvRawUrl) + '&s=' + (activeSubMode === 'mkv' ? activeMkvSIdx : 0) + '&ss=' + Math.floor(kopTvOffset || 0)).catch(function(){}); }\n    setTimeout(function() { v.muted = false; v.volume = 1.0; v.src = src; v.load(); if (!kopTvRemux && kopTvOffset > 0) { var t0 = kopTvOffset; var rp = function(){ try{v.currentTime = t0;}catch(e){} v.removeEventListener('loadeddata', rp); }; v.addEventListener('loadeddata', rp); } var p = v.play(); if (p && p.catch) p.catch(function(){}); }, 80);"
    )
    js = js.replace(
        "if (activeSubMode === 'mkv' && d.vtt && d.vtt.length > 10) {",
        "if (typeof d.sub_ss === 'number') serverSubSS = d.sub_ss;\n      if (activeSubMode === 'mkv' && d.vtt && d.vtt.length > 10) {"
    )
    js = js.replace(
        "var base = (activeSubMode === 'mkv') ? Math.max(0, (v.currentTime || 0) - 1.0) : ((kopTvRemux ? kopTvOffset : 0) + (v.currentTime || 0));",
        "var realPos = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);\n        var base = (activeSubMode === 'mkv') ? ((kopTvRemux ? (v.currentTime || 0) : Math.max(0, realPos - serverSubSS)) + 1.0) : realPos;"
    )
    js = js.replace(
        "v.addEventListener('timeupdate', function() {",
        "v.addEventListener('seeked', function() { if (!kopTvRemux && activeSubMode === 'mkv' && activeMkvSIdx >= 0) { cues = []; fetch('/tv_direct_sub?u=' + encodeURIComponent(kopTvRawUrl) + '&s=' + activeMkvSIdx + '&ss=' + Math.floor(v.currentTime || 0)).catch(function(){}); } });\n      v.addEventListener('timeupdate', function() {"
    )

with open("kop_player_pro.js", "w", encoding="utf-8") as f:
    f.write(js)

subprocess.run(["node", "--check", "kop_player_pro.js"], check=True)

with open("app.py", "r", encoding="utf-8") as f:
    code = f.read()
code = code.replace("/kop_player_pro.js?v=202608", "/kop_player_pro.js?v=202609")
with open("app.py", "w", encoding="utf-8") as f:
    f.write(code)
if os.path.exists("app_respaldo.py"):
    shutil.copyfile("app.py", "app_respaldo.py")

py_compile.compile("app.py", doraise=True)
print("✅ Sincronizacion +1.0s corregida y subtitulos en modo Directo activados.")
