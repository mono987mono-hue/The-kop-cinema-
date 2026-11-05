from functools import lru_cache
import os, re, urllib.parse, concurrent.futures, base64, json, time, threading, functools, gzip, io, zipfile
from flask import Flask, request, render_template_string, jsonify, redirect, Response
import cloudscraper
from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import urllib3
import subprocess
import socket
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

app = Flask(__name__)

# Reutilización global de conexiones HTTP (Connection Pooling TCP/SSL)
SESSION = requests.Session()
_adapter = HTTPAdapter(pool_connections=25, pool_maxsize=25, max_retries=Retry(total=1, backoff_factor=0.1))
SESSION.mount('https://', _adapter)
SESSION.mount('http://', _adapter)

scraper = cloudscraper.create_scraper(browser={'browser': 'chrome', 'platform': 'android', 'desktop': False}, delay=1)
try:
    scraper.mount('https://', _adapter)
    scraper.mount('http://', _adapter)
except Exception:
    pass

GLOBAL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=10)
DMCA_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2)

@app.after_request
def compress_response(response):
    accept_encoding = request.headers.get('Accept-Encoding', '')
    if (
        'gzip' in accept_encoding
        and response.status_code == 200
        and not response.direct_passthrough
        and 'Content-Encoding' not in response.headers
    ):
        ctype = response.headers.get('Content-Type', '').lower()
        if any(t in ctype for t in ('text/', 'json', 'javascript', 'xml')) or not ctype:
            data = response.get_data()
            if len(data) > 256:
                response.set_data(gzip.compress(data, compresslevel=6))
                response.headers['Content-Encoding'] = 'gzip'
                response.headers['Vary'] = 'Accept-Encoding'
                response.headers['Content-Length'] = len(response.data)
    return response

SEARCH_CACHE = {}
PENDING_SEARCHES = {}
pending_searches_lock = threading.Lock()

KOP_CACHE = {}
def kop_cache_get(key, max_age_seconds=600):
    try:
        now = time.time()
        if key in KOP_CACHE:
            entry = KOP_CACHE[key]
            if (now - entry.get('time', 0)) < max_age_seconds:
                return entry.get('data')
    except Exception:
        pass
    return None

def kop_cache_set(key, data):
    try:
        if len(KOP_CACHE)>150:KOP_CACHE.pop(next(iter(KOP_CACHE)),None)
        KOP_CACHE[key] = {
            'time': time.time(),
            'data': data
        }
    except Exception:
        pass

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36',
    'Accept-Language': 'es-ES,es;q=0.9,en;q=0.8'
}
TMDB_API_KEY = "15d2ea6d0dc1d476efbca3eba2b9bbfb"
REAL_DEBRID_API_KEY = "ADXLYJ2XLR5ZHLTYC2PBYSXKZS5FOYS7BN53YYDOJHQXTX5U347Q"
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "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")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")

TRACKERS = (
    "&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce"
    "&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce"
    "&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce"
    "&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce"
    "&tr=udp%3A%2F%2Fexodus.desync.com%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Fexplodie.org%3A6969%2Fannounce"
)

EXTRA_FAST_TRACKERS = (
    "&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce"
    "&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce"
    "&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce"
    "&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce"
    "&tr=udp%3A%2F%2Fexodus.desync.com%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Fexplodie.org%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Ftracker.moeking.me%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Fuploads.gamecoast.net%3A6969%2Fannounce"
    "&tr=udp%3A%2F%2Ftracker.skyts.net%3A6969%2Fannounce"
    "&tr=http%3A%2F%2Fnyaa.tracker.wf%3A7777%2Fannounce"
)

def normalize_p2p_magnet(raw_mag):
    if not raw_mag:
        return ""
    s = str(raw_mag).strip().replace("&amp;", "&")
    # Decodificar si viene con urn%3Abtih%3A
    if "urn%3A" in s or "urn%3a" in s:
        s = urllib.parse.unquote(s)
    m40 = re.search(r"(?:urn:btih:|^)([a-fA-F0-9]{40})(?:[^a-fA-F0-9]|$)", s)
    h_hex = ""
    if m40:
        h_hex = m40.group(1).lower()
    else:
        m32 = re.search(r"(?:urn:btih:|^)([a-zA-Z2-7]{32})(?:[^a-zA-Z2-7]|$)", s)
        if m32:
            try:
                h_hex = base64.b32decode(m32.group(1).upper()).hex().lower()
            except Exception:
                pass
    if not h_hex:
        return s + EXTRA_FAST_TRACKERS
    dn_m = re.search(r"[?&]dn=([^&]+)", s)
    dn_part = f"&dn={dn_m.group(1)}" if dn_m else ""
    # Conservar trackers UDP/HTTP validos que ya traiga y sumar siempre todos los trackers rapidos
    existing_trs = re.findall(r"[?&]tr=([^&]+)", s)
    tr_keep = "".join(f"&tr={t}" for t in existing_trs[:6])
    return f"magnet:?xt=urn:btih:{h_hex}{dn_part}{EXTRA_FAST_TRACKERS}{tr_keep}"

def sanitize_magnet(mag_or_hash, title=""):
    if not mag_or_hash:
        return ""
    text = str(mag_or_hash).strip()
    if text.startswith("magnet:?"):
        text += TRACKERS
        return text
    m = re.search(r"([a-fA-F0-9]{40}|[a-zA-Z2-7]{32})", text)
    if m:
        h = m.group(1).lower()
        dn_param = f"&dn={urllib.parse.quote(title)}" if title else ""
        return f"magnet:?xt=urn:btih:{h}{dn_param}{TRACKERS}"
    return text

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rd_cache.json")
BLOCKED_HASHES = set()
SAFE_HASHES = set()
cache_lock = threading.Lock()
rd_call_lock = threading.Lock()
last_rd_call_time = 0
STREAM_SESSIONS = {}
RD_STREAMS = {}
STREAM_LOCK = threading.Lock()

def get_node_script_path():
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.js"),
        os.path.expanduser("~/kopstream/server.js"),
        os.path.join(os.getcwd(), "server.js"),
        os.path.expanduser("~/.kopstream/server.js")
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[0]

def _find_free_port():
    _s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    _s.bind(("127.0.0.1", 0))
    _p = _s.getsockname()[1]
    _s.close()
    return _p


def load_cache():
    global BLOCKED_HASHES, SAFE_HASHES
    try:
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                BLOCKED_HASHES = set(data.get("blocked", []))
                SAFE_HASHES = set(data.get("safe", []))
    except Exception as e:
        print(f"[Cache Load Error] {e}")

def save_cache():
    try:
        with cache_lock:
            tmp_file = CACHE_FILE + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump({
                    "blocked": list(BLOCKED_HASHES)[-1000:],
                    "safe": list(SAFE_HASHES)[-2000:]
                }, f, indent=2)
            os.replace(tmp_file, CACHE_FILE)
    except Exception:
        pass

load_cache()
rERROR_BLOCKED_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Archivo Bloqueado - Real-Debrid</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #0b0f19; color: #f3f4f6; margin: 0; padding: 20px; display: flex; align-items: center; justify-content: center; min-height: 100vh; box-sizing: border-box; }
    .card { background: #131b2e; border: 1px solid #ef4444; border-radius: 12px; padding: 24px; max-width: 420px; text-align: center; box-shadow: 0 10px 25px rgba(0,0,0,0.5); }
    h2 { color: #f87171; margin-top: 0; font-size: 1.25rem; }
    p { color: #cbd5e1; font-size: 0.88rem; line-height: 1.5; margin-bottom: 20px; }
    .btn { display: inline-block; background: #10b981; color: #000; font-weight: bold; padding: 10px 20px; border-radius: 8px; text-decoration: none; font-size: 0.9rem; }
  


/* === KOP GLASSMORPHISM THEME: AURORA IMPERIAL GOLD === */
html, body {
  background: #080705 !important;
  color: #fafaf9 !important;
}
body::before {
  content: "";
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: -1;
  background:
    radial-gradient(circle at 18% 12%, rgba(180, 138, 62, 0.30), transparent 44%),
    radial-gradient(circle at 84% 26%, rgba(120, 53, 15, 0.38), transparent 50%),
    radial-gradient(circle at 50% 88%, rgba(202, 138, 4, 0.16), transparent 52%);
}

/* 1. Las 6 tarjetas superiores de portales iguales a las de torrents */
.grid-cards > div, .card, .portal-card {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(20, 16, 10, 0.96)) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 10px 26px -8px rgba(0, 0, 0, 0.8) !important;
  contain: layout paint;
}

/* Título azul claro y subtítulo de las 6 tarjetas superiores igual que las de torrents */
.grid-cards > div h3, .grid-cards > div h4, .grid-cards > div .card-title, .grid-cards > div > div:first-child {
  color: #93c5fd !important;
  font-weight: 700 !important;
}
.grid-cards > div p, .grid-cards > div small {
  color: #9ca3af !important;
}

/* Los 2 botones dentro de cada tarjeta de portal iguales al botón Copiar Magnet */
.grid-cards a, .grid-cards button, .card a, .card button {
  background: rgba(69, 26, 3, 0.65) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.16) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 2. Tarjetas de Torrents optimizadas para Scroll a 60/120 FPS (0 Lag) */
.torrent-card {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(20, 16, 10, 0.96)) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 10px 26px -8px rgba(0, 0, 0, 0.8) !important;
  contain: layout paint;
}
.actions-row > button:first-child, .btn-play {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.78), rgba(161, 98, 7, 0.78)) !important;
  color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.55) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.3) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.actions-row .btn-open, .btn-open {
  background: rgba(255, 255, 255, 0.08) !important;
  color: #f5f5f4 !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 11px !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.actions-row .btn-copy-magnet, .btn-copy-magnet {
  background: rgba(69, 26, 3, 0.65) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.16) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.modal-box, #stream-modal > div {
  background: rgba(20, 16, 10, 0.92) !important;
  backdrop-filter: blur(20px) !important;
  -webkit-backdrop-filter: blur(20px) !important;
  border: 1px solid rgba(253, 230, 138, 0.26) !important;
  border-radius: 24px !important;
}
/* === END KOP GLASSMORPHISM THEME === */





/* === KOP LOGO & JARVIS THEME === */
/* 1. Quitar cualquier marco/recuadro dorado exterior que rodee toda la página */
html, body, .container, main, #app {
  border: none !important;
  outline: none !important;
  box-shadow: none !important;
}
.container, main {
  background: transparent !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 2. Logo THE KOP CINEMA siempre en 1 sola línea horizontal y en paleta Imperial Gold */
.kop-logo-inline {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: baseline !important;
  justify-content: center !important;
  gap: 7px !important;
  white-space: nowrap !important;
  flex-wrap: nowrap !important;
  max-width: 100% !important;
}
.kop-t1 {
  font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important;
  font-size: clamp(1.08rem, 4.2vw, 1.65rem) !important;
  letter-spacing: 0.08em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  background: linear-gradient(180deg, #fef3c7 0%, #fbbf24 55%, #b45309 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  text-shadow: none !important;
  filter: drop-shadow(0 2px 8px rgba(251, 191, 36, 0.28)) !important;
}
.kop-t2 {
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-style: normal !important;
  font-size: clamp(0.72rem, 2.7vw, 0.98rem) !important;
  letter-spacing: 0.22em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  background: none !important;
  text-shadow: none !important;
  margin-left: 0 !important;
}

/* 3. Tarjetas unificadas con Cristal Esmerilado Real (Blur profundo) y Cero Azules */
.kop-gold-card {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.68), rgba(18, 14, 9, 0.78)) !important;
  backdrop-filter: blur(26px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(26px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 12px 28px -8px rgba(0, 0, 0, 0.82) !important;
}

/* 4. Botones estilo DonTorrent / Copiar Magnet */
.kop-amber-btn {
  background: rgba(69, 26, 3, 0.74) !important;
  backdrop-filter: blur(14px) !important;
  -webkit-backdrop-filter: blur(14px) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.18) !important;
  font-weight: 700 !important;
}

/* 5. Botones principales dorados (Ver / Smart Play) */
.kop-gold-btn {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.88), rgba(161, 98, 7, 0.88)) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.58) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.32) !important;
  font-weight: 700 !important;
}

/* 6. Barra de pegar magnet, pestañas y filtros unificados con Blur */
#portal-magnet-inp, input[placeholder*="magnet"], .search-box input, #search-inp {
  background: rgba(24, 19, 12, 0.72) !important;
  backdrop-filter: blur(20px) !important;
  -webkit-backdrop-filter: blur(20px) !important;
  border: 1px solid rgba(253, 230, 138, 0.25) !important;
  color: #fffbeb !important;
  border-radius: 12px !important;
}
.tabs-nav {
  background: rgba(24, 19, 12, 0.72) !important;
  backdrop-filter: blur(24px) saturate(160%) !important;
  -webkit-backdrop-filter: blur(24px) saturate(160%) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 16px !important;
}
.tab-btn {
  color: #d6d3d1 !important;
  border-radius: 12px !important;
}
.tab-btn.active {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.45), rgba(120, 53, 15, 0.55)) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  color: #fde68a !important;
}
.filter-btn {
  background: rgba(26, 21, 14, 0.72) !important;
  backdrop-filter: blur(16px) !important;
  -webkit-backdrop-filter: blur(16px) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  color: #e7e5e4 !important;
  border-radius: 12px !important;
}
.filter-btn.active {
  background: rgba(69, 26, 3, 0.85) !important;
  border-color: rgba(252, 211, 77, 0.55) !important;
  color: #fde68a !important;
}

/* 7. Fondo detrás de la ventana abierta de J.A.R.V.I.S. con desenfoque (Blur) real y sin borde dorado */
.kop-jarvis-backdrop {
  background: rgba(6, 5, 3, 0.56) !important;
  backdrop-filter: blur(22px) saturate(150%) !important;
  -webkit-backdrop-filter: blur(22px) saturate(150%) !important;
  border: none !important;
  outline: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
}

/* 8. Ventana principal abierta de J.A.R.V.I.S. y sus tarjetas internas */
.kop-jarvis-dialog {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.84), rgba(16, 12, 8, 0.90)) !important;
  backdrop-filter: blur(28px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(28px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  border-radius: 22px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.25), 0 25px 65px rgba(0, 0, 0, 0.92) !important;
}
.kop-jarvis-inner-card {
  background: linear-gradient(180deg, rgba(38, 30, 20, 0.76), rgba(22, 17, 11, 0.84)) !important;
  backdrop-filter: blur(18px) !important;
  -webkit-backdrop-filter: blur(18px) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  border-radius: 14px !important;
}
.kop-jarvis-reason-box {
  background: rgba(14, 11, 7, 0.78) !important;
  border: 1px solid rgba(253, 230, 138, 0.14) !important;
  border-radius: 10px !important;
  color: #e7e5e4 !important;
}

/* Títulos unificados en oro champagne (cero azules antiguos) */
.portal-title, .torrent-title, .card-title, h1, h2, h3 {
  color: #fde68a !important;
}
/* === END KOP LOGO & JARVIS THEME === */





/* === ESTILO EXACTO BOTON J.A.R.V.I.S AI === */
#gemini-btn,
button#gemini-btn.gemini-btn,
button#gemini-btn.kop-gold-card {
  background: linear-gradient(180deg, #1b150d 0%, #110d08 100%) !important;
  border: 1.5px solid rgba(175, 145, 78, 0.42) !important;
  border-radius: 16px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.16), 0 6px 18px rgba(0, 0, 0, 0.75) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
#gemini-btn .gemini-btn-text {
  background: linear-gradient(90deg, #f5b82e 0%, #d8a84e 22%, #a8a3b5 48%, #8b8df2 74%, #b37cf8 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  font-weight: 700 !important;
}
/* === FIN BOTON J.A.R.V.I.S AI === */


/* === MENUS DE CATEGORIAS Y CAJON DE ACTORES EN IMPERIAL GOLD === */
.kop-filter-chip {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.92), rgba(20, 16, 10, 0.96)) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  color: #f5f5f4 !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.14) !important;
}
.kop-filter-chip.active {
  background: rgba(69, 26, 3, 0.78) !important;
  border-color: rgba(252, 211, 77, 0.55) !important;
  color: #fde68a !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.22), 0 4px 14px rgba(180, 83, 9, 0.28) !important;
}
.kop-filter-chip.active .kop-filter-arrow {
  color: #fbbf24 !important;
}

/* Panel desplegable inferior (Tipo de Contenido, Categorías, Plataformas) */
.kop-sheet-backdrop {
  background: rgba(6, 5, 3, 0.76) !important;
  backdrop-filter: blur(8px) !important;
  -webkit-backdrop-filter: blur(8px) !important;
}
.kop-sheet-panel {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.97), rgba(14, 11, 7, 0.99)) !important;
  border-top: 1.5px solid rgba(252, 211, 77, 0.38) !important;
  box-shadow: 0 -12px 40px rgba(0, 0, 0, 0.9), inset 0 1px 1px rgba(253, 230, 138, 0.22) !important;
}
.kop-sheet-handle-bar {
  background: rgba(253, 230, 138, 0.35) !important;
}
.kop-sheet-header {
  border-bottom: 1px solid rgba(253, 230, 138, 0.16) !important;
  color: #fde68a !important;
}
.kop-sheet-list {
  scrollbar-color: rgba(251, 191, 36, 0.45) transparent !important;
}
.kop-sheet-item {
  color: #e7e5e4 !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.07) !important;
  transition: background 0.15s ease !important;
}
.kop-sheet-item:active {
  background: rgba(253, 230, 138, 0.10) !important;
}
.kop-sheet-item.selected {
  color: #fde68a !important;
  background: linear-gradient(90deg, rgba(180, 83, 9, 0.30), rgba(69, 26, 3, 0.45)) !important;
  border-left: 3.5px solid #fbbf24 !important;
}
.kop-sheet-check {
  color: #fbbf24 !important;
}

/* Cajón desplegable de Actores y Sagas en la vista de Torrents (#hc-box) */
#hc-box.sub-vertical-menu {
  margin: 8px 0 18px 0 !important;
  padding: 14px !important;
  max-height: 300px !important;
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(18, 14, 9, 0.97)) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.2), 0 10px 26px -8px rgba(0, 0, 0, 0.85) !important;
}
#hc-box .hc-grid {
  display: grid !important;
  grid-template-columns: repeat(2, 1fr) !important;
  gap: 10px 12px !important;
}
#hc-box .hc-item {
  display: flex !important;
  align-items: center !important;
  gap: 10px !important;
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  border-radius: 12px !important;
  padding: 8px 10px !important;
  color: #f5f5f4 !important;
  font-size: 0.80rem !important;
  text-decoration: none !important;
  transition: transform 0.12s ease, background 0.15s ease !important;
}
#hc-box .hc-item:active {
  background: rgba(69, 26, 3, 0.72) !important;
  border-color: rgba(252, 211, 77, 0.48) !important;
  transform: scale(0.97) !important;
}
#hc-box .hc-item img {
  width: 34px !important;
  height: 34px !important;
  border-radius: 50% !important;
  object-fit: cover !important;
  border: 1.5px solid rgba(252, 211, 77, 0.45) !important;
  flex-shrink: 0 !important;
}
#hc-box .hc-item span b {
  color: #fde68a !important;
}
#hc-box .hc-saga {
  display: block !important;
  margin-top: 10px !important;
  padding: 9px 12px !important;
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.38) !important;
  border-radius: 11px !important;
  color: #fde68a !important;
  font-size: 0.78rem !important;
  font-weight: 700 !important;
}
.sub-vertical-menu {
  background: rgba(20, 16, 10, 0.95) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 14px !important;
}
.sub-item-card {
  background: rgba(34, 28, 19, 0.9) !important;
  border: 1px solid rgba(253, 230, 138, 0.16) !important;
  border-radius: 10px !important;
}
/* === FIN MENUS Y ACTORES IMPERIAL GOLD === */


/* === PANTALLA DE CARGA VIP (POSTER EN VIVO + CHECKLIST MOTORES) === */
.kop-vip-loader {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 18px 12px 36px;
  animation: kopVipFadeIn 0.22s ease-out;
}
@keyframes kopVipFadeIn {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}
.kop-vip-hero-card {
  width: 100%;
  max-width: 420px;
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(18, 14, 9, 0.98)) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  border-radius: 22px !important;
  padding: 20px 16px 18px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 16px 38px rgba(0, 0, 0, 0.85) !important;
  position: relative;
  overflow: hidden;
}
.kop-vip-poster-wrap {
  position: relative;
  width: 118px;
  height: 174px;
  border-radius: 14px;
  margin-bottom: 14px;
  box-shadow: 0 0 32px rgba(251, 191, 36, 0.28), 0 10px 22px rgba(0, 0, 0, 0.8);
  border: 1.5px solid rgba(252, 211, 77, 0.5);
  overflow: hidden;
  background: #14100a;
  display: flex;
  align-items: center;
  justify-content: center;
}
.kop-vip-poster-wrap img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.kop-vip-poster-fallback {
  font-size: 2.8rem;
  color: #fbbf24;
}
.kop-vip-title {
  font-size: 1.18rem;
  font-weight: 800;
  color: #fde68a !important;
  line-height: 1.25;
  margin-bottom: 8px;
}
.kop-vip-badges {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.kop-vip-badge {
  background: rgba(69, 26, 3, 0.75);
  border: 1px solid rgba(252, 211, 77, 0.4);
  color: #fde68a;
  font-size: 0.74rem;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 20px;
}
.kop-vip-bar-bg {
  width: 100%;
  height: 6px;
  background: rgba(255, 255, 255, 0.08);
  border-radius: 99px;
  overflow: hidden;
  margin-bottom: 16px;
}
.kop-vip-bar-fill {
  height: 100%;
  width: 18%;
  background: linear-gradient(90deg, #b45309, #fbbf24, #fef3c7);
  border-radius: 99px;
  box-shadow: 0 0 12px rgba(251, 191, 36, 0.8);
  transition: width 0.45s cubic-bezier(0.22, 1, 0.36, 1);
}
.kop-vip-steps {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
  text-align: left;
}
.kop-vip-step {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(253, 230, 138, 0.12);
  font-size: 0.80rem;
  color: #a8a29e;
  transition: all 0.25s ease;
}
.kop-vip-step.active {
  background: rgba(69, 26, 3, 0.55);
  border-color: rgba(252, 211, 77, 0.42);
  color: #fffbeb;
  font-weight: 700;
}
.kop-vip-step.done {
  background: rgba(255, 255, 255, 0.06);
  border-color: rgba(253, 230, 138, 0.24);
  color: #fde68a;
}
.kop-step-icon {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  font-weight: 900;
  font-size: 0.85rem;
}
.kop-step-spinner {
  width: 15px;
  height: 15px;
  border: 2.2px solid rgba(251, 191, 36, 0.25);
  border-top-color: #fbbf24;
  border-radius: 50%;
  animation: kopVipSpin 0.65s linear infinite;
}
@keyframes kopVipSpin {
  to { transform: rotate(360deg); }
}
/* === FIN PANTALLA DE CARGA VIP === */


/* === FONDO UNIFORME OBSIDIANA AHUMADO CON BLUR (SIN CORTE A MITAD) === */
html {
  background: #0a0907 !important;
  min-height: 100% !important;
}
body {
  background: transparent !important;
  min-height: 100vh !important;
  position: relative !important;
}
body::before {
  content: "" !important;
  position: fixed !important;
  inset: 0 !important;
  pointer-events: none !important;
  z-index: -1 !important;
  background:
    radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.42) 0%, rgba(16, 13, 10, 0.88) 55%, #090806 100%) !important;
  backdrop-filter: blur(28px) !important;
  -webkit-backdrop-filter: blur(28px) !important;
}
#kop-search-results-view {
  min-height: calc(100vh - 24px) !important;
  display: flex;
  flex-direction: column;
}
#search-skeleton-container {
  flex: 1 !important;
  min-height: calc(100vh - 95px) !important;
  display: none;
  align-items: center !important;
  justify-content: center !important;
}
.kop-vip-loader {
  width: 100% !important;
  min-height: calc(100vh - 110px) !important;
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: center !important;
  padding: 10px 12px 28px !important;
}
.kop-vip-hero-card {
  background: linear-gradient(180deg, rgba(26, 22, 16, 0.78), rgba(14, 12, 9, 0.88)) !important;
  backdrop-filter: blur(24px) saturate(150%) !important;
  -webkit-backdrop-filter: blur(24px) saturate(150%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.18), 0 24px 60px rgba(0, 0, 0, 0.92) !important;
}
/* === FIN FONDO UNIFORME OBSIDIANA === */


/* === BOTONES DE TORRENTS RESALTADOS CON TIPOGRAFIA DEL TITULO === */
.torrent-card .actions-row {
  gap: 6px !important;
  margin-top: 8px !important;
}
.torrent-card .actions-row > button,
.torrent-card .actions-row > a,
.torrent-card .actions-row .btn-play-stream,
.torrent-card .actions-row .btn-open,
.torrent-card .actions-row .btn-copy-magnet,
.torrent-card .actions-row .btn-sub-toggle,
.torrent-card .actions-row .btn-subdivx,
.torrent-card .sub-vertical-menu .sub-dl-btn,
button[onclick*="pasteAndOpenPortalMagnet"] {
  background: linear-gradient(180deg, rgba(82, 40, 9, 0.85) 0%, rgba(46, 20, 4, 0.94) 100%) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.50) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 1px rgba(254, 243, 199, 0.28), 0 4px 12px rgba(0, 0, 0, 0.65) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  font-family: inherit !important;
  font-size: 0.82rem !important;
  font-weight: 700 !important;
  padding: 8px 12px !important;
  text-decoration: none !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  gap: 4px !important;
  cursor: pointer !important;
  transition: transform 0.12s ease, border-color 0.15s ease !important;
}
.torrent-card .actions-row > button:active,
.torrent-card .actions-row > a:active,
button[onclick*="pasteAndOpenPortalMagnet"]:active {
  background: linear-gradient(180deg, rgba(120, 58, 12, 0.95) 0%, rgba(69, 26, 3, 0.98) 100%) !important;
  border-color: #fbbf24 !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  transform: scale(0.96) !important;
}
/* === FIN BOTONES DE TORRENTS RESALTADOS === */


/* === FONDO OBSIDIANA AHUMADO EN PAGINA PRINCIPAL ATRAS DE LAS PELICULAS === */
#kop-modal,
.kop-modal-backdrop {
  background:
    radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.42) 0%, rgba(16, 13, 10, 0.88) 55%, #090806 100%),
    #0a0907 !important;
}
.kop-modal-card,
.kop-catalog-container {
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.kop-modal-header,
.kop-filters-bar {
  background: rgba(12, 10, 8, 0.80) !important;
  backdrop-filter: blur(20px) saturate(140%) !important;
  -webkit-backdrop-filter: blur(20px) saturate(140%) !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.12) !important;
}
/* === FIN FONDO PAGINA PRINCIPAL === */


/* === ESTETICA IMPERIAL GOLD PARA EL MENU DE REPRODUCTORES === */
#stream-modal {
  background: rgba(6, 5, 3, 0.76) !important;
  backdrop-filter: blur(18px) saturate(140%) !important;
  -webkit-backdrop-filter: blur(18px) saturate(140%) !important;
}
#stream-modal > div {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.96) 0%, rgba(15, 12, 8, 0.99) 100%) !important;
  border: 1.5px solid rgba(252, 211, 77, 0.38) !important;
  border-radius: 24px !important;
  padding: 22px 20px !important;
  box-shadow: inset 0 1px 1px rgba(254, 243, 199, 0.25), 0 24px 60px rgba(0, 0, 0, 0.92) !important;
}
#stream-modal h3 {
  color: #fde68a !important;
  font-size: 1.18rem !important;
  font-weight: 800 !important;
  letter-spacing: 0.02em !important;
  margin: 0 0 12px 0 !important;
}
#stream-modal-movie {
  background: rgba(255, 255, 255, 0.04) !important;
  border: 1px solid rgba(253, 230, 138, 0.18) !important;
  border-radius: 13px !important;
  padding: 10px 12px !important;
  color: #f5f5f4 !important;
  font-size: 0.83rem !important;
  line-height: 1.4 !important;
  margin: 0 0 10px 0 !important;
}
#stream-modal-status {
  min-height: 0 !important;
  margin: 0 0 10px 0 !important;
  font-weight: 600 !important;
  text-align: center !important;
}
#stream-modal-status:empty {
  display: none !important;
}

/* Botones VLC, Just, MX + Estrellas de Favorito */
#stream-modal button[onclick*="startStreamAndOpen('vlc')"],
#stream-modal button[onclick*="startStreamAndOpen('just')"],
#stream-modal button[onclick*="startStreamAndOpen('mx')"] {
  background: linear-gradient(180deg, rgba(82, 40, 9, 0.85) 0%, rgba(46, 20, 4, 0.95) 100%) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  border-radius: 12px 0 0 12px !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  font-weight: 800 !important;
  font-size: 0.86rem !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.24), 0 4px 10px rgba(0, 0, 0, 0.5) !important;
  transition: transform 0.12s ease, background 0.15s ease !important;
}
#stream-modal #fav-p-vlc,
#stream-modal #fav-p-just,
#stream-modal #fav-p-mx {
  background: rgba(28, 16, 6, 0.95) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  border-left: none !important;
  border-radius: 0 12px 12px 0 !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.14), 0 4px 10px rgba(0, 0, 0, 0.5) !important;
}

/* Selector de archivos RD dentro del modal */
#rd-files-btn {
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.40) !important;
  color: #fde68a !important;
  border-radius: 11px !important;
  padding: 9px 12px !important;
  margin-top: 10px !important;
}
#rd-files-box {
  background: rgba(14, 11, 7, 0.95) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 12px !important;
}
.rdf-it {
  background: rgba(34, 28, 19, 0.9) !important;
  border: 1px solid rgba(253, 230, 138, 0.14) !important;
  color: #f5f5f4 !important;
  border-radius: 8px !important;
}

/* Boton Reproductor Integrado (Web / Audio Dual) en Oro Imperial */
#stream-modal button[onclick*="startStreamAndOpen('web')"] {
  margin-top: 12px !important;
  padding: 12px 14px !important;
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.92) 0%, rgba(202, 138, 4, 0.88) 50%, rgba(146, 64, 14, 0.94) 100%) !important;
  border: 1.5px solid rgba(254, 243, 199, 0.60) !important;
  border-radius: 13px !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  font-weight: 800 !important;
  font-size: 0.86rem !important;
  box-shadow: inset 0 1px 1px rgba(255, 255, 255, 0.35), 0 6px 18px rgba(180, 83, 9, 0.35) !important;
}

/* Boton Cerrar */
#stream-modal button[onclick*="closeStreamModal"] {
  margin-top: 10px !important;
  padding: 10px !important;
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 12px !important;
  color: #e7e5e4 !important;
  -webkit-text-fill-color: #e7e5e4 !important;
  font-weight: 700 !important;
}

/* Controles del Reproductor Web Integrado (#kop-tv-modal) en Imperial Gold */
.wp-top, .wp-controls {
  background: rgba(14, 11, 7, 0.96) !important;
  border-color: rgba(253, 230, 138, 0.20) !important;
}
.wp-title {
  color: #fde68a !important;
}
.wp-btn {
  background: linear-gradient(180deg, rgba(56, 30, 9, 0.85), rgba(30, 16, 5, 0.95)) !important;
  border: 1px solid rgba(252, 211, 77, 0.40) !important;
  color: #fde68a !important;
  border-radius: 10px !important;
}
#kop-tv-slider {
  accent-color: #fbbf24 !important;
}
#kop-tv-cur-lbl {
  color: #fbbf24 !important;
}
/* === FIN ESTETICA MENU DE REPRODUCTORES === */


/* === CAMINO 1: FORMATO DE PANTALLA, MINI-REPRODUCTOR Y SUBTITULOS PRO === */
#kop-sub-overlay {
  position: absolute;
  left: 6%;
  right: 6%;
  bottom: 9%;
  text-align: center;
  pointer-events: none;
  z-index: 25;
  font-family: 'Plus Jakarta Sans', 'Outfit', sans-serif;
  font-weight: 800;
  font-size: 1.15rem;
  line-height: 1.35;
  color: #fde047;
  text-shadow: 0 2px 4px rgba(0,0,0,0.95), 0 0 8px rgba(0,0,0,0.9), -1px -1px 0 #000, 1px -1px 0 #000, -1px 1px 0 #000, 1px 1px 0 #000;
}
#kop-sub-overlay span {
  background: rgba(8, 7, 5, 0.65);
  padding: 2px 8px;
  border-radius: 6px;
}
#kop-sub-tools {
  display: none;
  gap: 5px;
  justify-content: center;
  flex-wrap: wrap;
  padding: 6px 8px;
  background: rgba(24, 19, 12, 0.94);
  border: 1px solid rgba(253, 230, 138, 0.25);
  border-radius: 10px;
}
#kop-sub-tools.open {
  display: flex;
}
#kop-tv-modal.kop-mini-mode {
  inset: auto 12px 16px auto !important;
  width: 245px !important;
  height: 142px !important;
  border-radius: 16px !important;
  border: 1.5px solid rgba(252, 211, 77, 0.65) !important;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.92), 0 0 18px rgba(180, 83, 9, 0.35) !important;
  overflow: hidden !important;
  background: #000 !important;
  backdrop-filter: none !important;
}
#kop-tv-modal.kop-mini-mode .wp-top,
#kop-tv-modal.kop-mini-mode .wp-controls {
  display: none !important;
}
#kop-tv-modal.kop-mini-mode #kop-sub-overlay {
  font-size: 0.68rem !important;
  bottom: 6% !important;
}
#kop-mini-bar {
  display: none;
  position: absolute;
  top: 6px;
  right: 6px;
  left: 6px;
  z-index: 35;
  justify-content: space-between;
  pointer-events: none;
}
#kop-tv-modal.kop-mini-mode #kop-mini-bar {
  display: flex;
}
.kop-mini-btn {
  pointer-events: auto;
  background: rgba(14, 11, 7, 0.85);
  border: 1px solid rgba(252, 211, 77, 0.55);
  color: #fde68a;
  border-radius: 8px;
  padding: 4px 8px;
  font-size: 0.72rem;
  font-weight: 800;
  cursor: pointer;
}
#kop-tv-modal .wp-top, #kop-tv-modal .wp-controls {
  transition: opacity 0.28s ease !important;
}
#kop-tv-modal.kop-fs-idle .wp-top,
#kop-tv-modal.kop-fs-idle .wp-controls {
  opacity: 0 !important;
  pointer-events: none !important;
}
/* === FIN CAMINO 1 CSS === */


/* === PANTALLA COMPLETA REAL CON CONTROLES FLOTANTES Y SUBTITULOS VISIBLES === */
#kop-tv-modal:not(.kop-mini-mode) {
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  background: #000 !important;
  overflow: hidden !important;
  display: none;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-video-wrap {
  position: absolute !important;
  inset: 0 !important;
  width: 100% !important;
  height: 100% !important;
  background: #000 !important;
  z-index: 1 !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-video {
  width: 100% !important;
  height: 100% !important;
  max-height: 100% !important;
  max-width: 100% !important;
  object-fit: contain;
  background: #000 !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-top {
  position: absolute !important;
  top: 0 !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 30 !important;
  background: linear-gradient(180deg, rgba(10, 8, 5, 0.92) 0%, rgba(10, 8, 5, 0.55) 75%, transparent 100%) !important;
  border-bottom: none !important;
  padding: 12px 16px 20px 16px !important;
  transition: opacity 0.25s ease, transform 0.25s ease !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-controls {
  position: absolute !important;
  bottom: 0 !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 30 !important;
  background: linear-gradient(0deg, rgba(10, 8, 5, 0.95) 0%, rgba(10, 8, 5, 0.78) 75%, transparent 100%) !important;
  border-top: none !important;
  padding: 18px 14px 14px 14px !important;
  transition: opacity 0.25s ease, transform 0.25s ease !important;
}
#kop-tv-modal:not(.kop-mini-mode) #kop-sub-overlay {
  position: absolute !important;
  left: 5% !important;
  right: 5% !important;
  bottom: 22% !important;
  z-index: 20 !important;
  pointer-events: none !important;
  transition: bottom 0.25s ease !important;
}
/* Cuando los controles se ocultan automaticamente, los subtitulos bajan a su posicion de cine */
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) .wp-top {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(-100%) !important;
}
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) .wp-controls {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(100%) !important;
}
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) #kop-sub-overlay {
  bottom: 7% !important;
}
/* === FIN PANTALLA COMPLETA REAL === */


#kop-tv-modal:fullscreen,
#kop-tv-modal:-webkit-full-screen {
  width: 100vw !important;
  height: 100vh !important;
  max-width: 100vw !important;
  max-height: 100vh !important;
  inset: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
  background: #000 !important;
}


/* === CARGA INSTANTANEA IMPERIAL GOLD (CERO PARPADEO AL ACTUALIZAR) === */
.kop-logo-text {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: baseline !important;
  justify-content: center !important;
  gap: 7px !important;
  white-space: nowrap !important;
  flex-wrap: nowrap !important;
}
.kop-word-the-kop {
  font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important;
  font-size: clamp(1.08rem, 4.2vw, 1.65rem) !important;
  letter-spacing: 0.08em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  background: linear-gradient(180deg, #fef3c7 0%, #fbbf24 55%, #b45309 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  text-shadow: none !important;
  filter: drop-shadow(0 2px 8px rgba(251, 191, 36, 0.28)) !important;
}
.kop-word-cinema {
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-style: normal !important;
  font-size: clamp(0.72rem, 2.7vw, 0.98rem) !important;
  letter-spacing: 0.22em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  background: none !important;
  text-shadow: none !important;
}

/* Boton Atras, Guardar y Actores desde el primer fotograma */
.kop-back-btn,
.kop-modal-close-btn,
.hc-btns button:not([onclick*="kopSmartPlay"]) {
  background: rgba(69, 26, 3, 0.74) !important;
  backdrop-filter: blur(14px) !important;
  -webkit-backdrop-filter: blur(14px) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.18) !important;
  font-weight: 700 !important;
}

/* Ficha de la pelicula y etiqueta del año (2026) sin destello azul */
.movie-hero {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.68), rgba(18, 14, 9, 0.78)) !important;
  backdrop-filter: blur(26px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(26px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 12px 28px -8px rgba(0, 0, 0, 0.82) !important;
}
.hero-year {
  background: rgba(69, 26, 3, 0.78) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 6px !important;
}

/* Botones Smart Play y boton Ver de la barra Magnet sin destello verde */
.hc-btns button[onclick*="kopSmartPlay"],
form.search-bar button.s {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.88), rgba(161, 98, 7, 0.88)) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.58) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.32) !important;
  font-weight: 700 !important;
}
/* === FIN CARGA INSTANTANEA IMPERIAL GOLD === */


#kop-sub-picker {
  display: none;
  position: absolute;
  bottom: 92px;
  left: 50%;
  transform: translateX(-50%);
  width: 90%;
  max-width: 340px;
  max-height: 55vh;
  overflow-y: auto;
  background: rgba(16, 13, 9, 0.96);
  border: 1.5px solid rgba(252, 211, 77, 0.55);
  border-radius: 16px;
  padding: 10px;
  z-index: 45;
  box-shadow: 0 16px 40px rgba(0,0,0,0.95);
}
#kop-sub-picker.open { display: block; }
.kop-sp-item {
  padding: 10px 12px;
  margin-bottom: 5px;
  border-radius: 10px;
  background: rgba(255,255,255,0.05);
  border: 1px solid rgba(253,230,138,0.14);
  color: #f5f5f4;
  font-size: 0.82rem;
  font-weight: 700;
  cursor: pointer;
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.kop-sp-item.active {
  background: rgba(180, 83, 9, 0.45);
  border-color: #fbbf24;
  color: #fde68a;
}




</style>
<link id="kop-google-fonts" rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Cinzel+Decorative:wght@700;900&family=Plus+Jakarta+Sans:wght@700;800&display=swap">
<script id="kop-logo-enhancer">
(function(){
  var oldBlueBgRegex = /#131b2e|#0f172a|#1e293b|#162032|#1a2333|#111827|#1e1b4b|#312e81|rgb\\(\\s*(19,\\s*27,\\s*46|15,\\s*23,\\s*42|30,\\s*41,\\s*59|17,\\s*24,\\s*39|22,\\s*32,\\s*50|30,\\s*27,\\s*75)/i;
  var oldPurpleBtnRegex = /#6d28d9|#7c3aed|#8b5cf6|#9333ea|#4f46e5|#6366f1|#3b82f6|#2563eb|rgb\\(\\s*(109,\\s*40,\\s*217|124,\\s*58,\\s*237|139,\\s*92,\\s*246|99,\\s*102,\\s*241|59,\\s*130,\\s*246|37,\\s*99,\\s*235)/i;

  function unifyKopTheme(){
    // 0. Asegurar que .container nunca tenga borde dorado ni fondo sólido
    document.querySelectorAll('.container, main, #app').forEach(function(c){
      c.classList.remove('kop-gold-card', 'kop-jarvis-card', 'kop-jarvis-banner', 'kop-jarvis-dialog');
      c.style.setProperty('border', 'none', 'important');
      c.style.setProperty('box-shadow', 'none', 'important');
      c.style.setProperty('background', 'transparent', 'important');
    });

    // 1. Logo THE KOP CINEMA siempre en 1 sola línea horizontal
    document.querySelectorAll('span, h1, h2, a, div').forEach(function(el){
      if (el.children.length === 0) {
        var t = (el.textContent || '').trim().toUpperCase();
        if (t === 'CINEMA') {
          el.classList.add('kop-t2');
          var parent = el.parentElement;
          if (parent) {
            parent.classList.add('kop-logo-inline');
            if (!parent.querySelector('.kop-t1')) {
              Array.from(parent.childNodes).forEach(function(node){
                if (node.nodeType === 3 && node.nodeValue && node.nodeValue.toUpperCase().indexOf('THE KOP') !== -1) {
                  var s = document.createElement('span');
                  s.className = 'kop-t1';
                  s.textContent = 'THE KOP';
                  parent.replaceChild(s, node);
                }
              });
            }
          }
        } else if (t === 'THE KOP') {
          el.classList.add('kop-t1');
          if (el.parentElement) el.parentElement.classList.add('kop-logo-inline');
        }
      }
    });

    // 2. Barra cerrada de J.A.R.V.I.S AI
    document.querySelectorAll('button, a, div').forEach(function(el){
      var txt = (el.textContent || '').trim();
      if (txt.indexOf('J.A.R.V.I.S') !== -1 && txt.indexOf('Recomendaciones') !== -1 && txt.length < 95 && el.children.length <= 3 && !el.classList.contains('container')) {
        el.classList.add('kop-gold-card');
        el.style.setProperty('color', '#fde68a', 'important');
      }
    });

    // 3. Ficha de la película (póster, año, Smart Play, Guardar, Actores) + Barra Magnet
    document.querySelectorAll('button, a').forEach(function(btn){
      var btxt = (btn.textContent || '').trim();
      if (btxt.indexOf('Guardar') !== -1 || btxt.indexOf('Actores') !== -1 || btxt.indexOf('Atrás') !== -1 || btxt.indexOf('Catálogo') !== -1) {
        btn.classList.add('kop-amber-btn');
      }
      if (btxt.indexOf('Smart Play') !== -1 || (btxt === 'Ver' && !btn.closest('.actions-row'))) {
        btn.classList.add('kop-gold-btn');
      }
      if (btxt.indexOf('Smart Play') !== -1) {
        var p = btn.parentElement;
        while (p && p !== document.body && !p.classList.contains('container')) {
          if (p.tagName === 'DIV' && p.querySelector('img')) {
            p.classList.add('kop-gold-card');
            break;
          }
          p = p.parentElement;
        }
      }
    });

    // 4. Convertir cualquier contenedor con fondo azul/morado antiguo (Ficha, barra magnet, cajón de actores) a cristal Imperial Gold con Blur
    document.querySelectorAll('div, section, article').forEach(function(el){
      if (el.classList.contains('container') || el === document.body || el.closest('#kop-modal') || el.closest('#kop-vault-backdrop')) return;
      var st = el.getAttribute('style') || '';
      var compBg = window.getComputedStyle(el).backgroundColor || '';
      if (oldBlueBgRegex.test(st) || oldBlueBgRegex.test(compBg)) {
        if (window.getComputedStyle(el).position !== 'fixed') {
          el.classList.add('kop-gold-card');
        }
      }
    });

    // 5. Ventana abierta de J.A.R.V.I.S. (Fondo con Blur real + Tarjetas internas + Botones Buscar)
    document.querySelectorAll('div').forEach(function(el){
      var st = el.getAttribute('style') || '';
      var txt = (el.textContent || '');
      if ((st.indexOf('fixed') !== -1 || window.getComputedStyle(el).position === 'fixed') && txt.indexOf('J.A.R.V.I.S') !== -1) {
        el.classList.remove('kop-gold-card', 'kop-jarvis-card', 'kop-jarvis-banner', 'kop-jarvis-dialog');
        el.classList.add('kop-jarvis-backdrop');
        var dialog = el.firstElementChild;
        if (dialog) {
          dialog.classList.remove('kop-gold-card', 'kop-jarvis-backdrop');
          dialog.classList.add('kop-jarvis-dialog');
          dialog.querySelectorAll('div').forEach(function(d){
            d.classList.remove('kop-jarvis-banner', 'kop-jarvis-card', 'kop-gold-card');
            var dst = (d.getAttribute('style') || '');
            var dcomp = window.getComputedStyle(d).backgroundColor || '';
            var dtxt = (d.textContent || '').trim();
            // Franja superior neón -> dorada suave
            if (d.offsetHeight > 0 && d.offsetHeight <= 6) {
              d.style.setProperty('background', 'linear-gradient(90deg, transparent, #fbbf24, transparent)', 'important');
            }
            // Cuadro del icono ✦
            if (dtxt === '✦' || dtxt === '✨') {
              d.classList.add('kop-amber-btn');
            }
            // Recuadro interior de la bombilla 💡
            if (dtxt.indexOf('💡') === 0 && d.children.length <= 2) {
              d.classList.add('kop-jarvis-reason-box');
            } else if ((d.querySelector('button, a') && dtxt.indexOf('Match') !== -1 && d.children.length >= 2 && d.children.length <= 5) || oldBlueBgRegex.test(dst) || oldBlueBgRegex.test(dcomp)) {
              // Tarjetas internas de películas recomendadas o cajas de ficha/chat
              if (d !== dialog && d.offsetHeight > 36) {
                d.classList.add('kop-jarvis-inner-card');
              }
            }
          });
          dialog.querySelectorAll('button, a').forEach(function(b){
            b.classList.add('kop-amber-btn');
          });
          dialog.querySelectorAll('input, textarea').forEach(function(inp){
            inp.style.setProperty('background', 'rgba(18, 14, 9, 0.85)', 'important');
            inp.style.setProperty('border', '1px solid rgba(253, 230, 138, 0.28)', 'important');
            inp.style.setProperty('color', '#fffbeb', 'important');
          });
        }
      }
    });

    // 6. Limpiar textos o botones morados/azules sueltos (como el año 2026 o botones secundarios)
    document.querySelectorAll('span, b, strong, p, h1, h2, h3, h4, button, a').forEach(function(el){
      var st = el.getAttribute('style') || '';
      if (oldPurpleBtnRegex.test(st)) {
        if (el.tagName === 'BUTTON' || el.tagName === 'A') {
          el.classList.add('kop-amber-btn');
        } else {
          el.style.setProperty('color', '#fde68a', 'important');
        }
      }
    });
  }

  unifyKopTheme();
  document.addEventListener('DOMContentLoaded', unifyKopTheme);
  window.addEventListener('load', unifyKopTheme);

  var kopThemeTimer = null;
  var obs = new MutationObserver(function(){
    if (kopThemeTimer) return;
    kopThemeTimer = setTimeout(function(){
      obs.disconnect();
      try { unifyKopTheme(); } catch(e){}
      kopThemeTimer = null;
      if (document.body) obs.observe(document.body, { childList: true, subtree: false });
    }, 350);
  });
  document.addEventListener('DOMContentLoaded', function(){
    if (document.body) obs.observe(document.body, { childList: true, subtree: false });
  });
})();
</script><link rel="stylesheet" href="/kop_series.css?v=1791929064">
</head>
<body>
  <div class="card">
    <h2>⚠️ Archivo Infractor Bloqueado</h2>
    <p>Este torrent fue bloqueado por Real-Debrid debido a un reclamo de derechos de autor (DMCA / Error 35) y no puede ser reproducido ni descargado.<br><br>Ha sido marcado automáticamente en la lista negra para no volver a sugerirse.</p>
    <a class="btn" href="javascript:history.back()">← Volver y elegir otro</a>
  </div>


    
    




<script src="/kop_series.js?v=202605"></script>

<script>if('serviceWorker' in navigator){navigator.serviceWorker.register('/sw.js').catch(function(){});}</script>
</body>
</html>"""

def is_hash_or_magnet_infringing(hash_val="", magnet="", save=True):
    global last_rd_call_time
    h = (hash_val or "").lower().strip()
    if not h and magnet and "urn:btih:" in magnet:
        m = re.search(r"urn:btih:([a-zA-Z0-9]{32,40})", magnet, re.I)
        if m:
            h = m.group(1).lower().strip()

    with cache_lock:
        if h and h in BLOCKED_HASHES:
            return True
        if h and h in SAFE_HASHES:
            return False

    if not REAL_DEBRID_API_KEY:
        return False

    target_magnet = magnet if (magnet and magnet.startswith("magnet:?")) else (f"magnet:?xt=urn:btih:{h}{TRACKERS}" if h else "")
    if not target_magnet:
        return False

    with rd_call_lock:
        now = time.time()
        elapsed = now - last_rd_call_time
        if elapsed < 0.35:
            time.sleep(0.35 - elapsed)
        last_rd_call_time = time.time()

    for attempt in range(2):
        try:
            resp = SESSION.post(
                "https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
                headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"},
                data={"magnet": target_magnet},
                timeout=6
            )

            if resp.status_code in (403, 451, 400):
                try:
                    err_json = resp.json()
                    if err_json.get("error") == "infringing_file" or err_json.get("error_code") == 35:
                        if h:
                            with cache_lock:
                                BLOCKED_HASHES.add(h)
                            if save: save_cache()
                        print(f"[BLOQUEO DMCA DETECTADO] Hash infractor: {h}")
                        return True
                except Exception:
                    pass

            if resp.status_code == 429:
                time.sleep(1.0)
                continue

            if resp.status_code in (200, 201):
                res_data = resp.json()
                t_id = res_data.get("id")
                if h:
                    with cache_lock:
                        SAFE_HASHES.add(h)
                    if save: save_cache()

                if t_id:
                    try:
                        SESSION.delete(
                            f"https://api.real-debrid.com/rest/1.0/torrents/delete/{t_id}",
                            headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"},
                            timeout=4
                        )
                    except Exception:
                        pass
                return False

        except Exception as e:
            print(f"[RD Check Warn] {e}")

    return False

DMCA_BG_LOCK = threading.Lock()
DMCA_BG_HASHES = set()

def _background_dmca_check(items):
    if not items or not REAL_DEBRID_API_KEY:
        return
    changed = False
    for it in items[:15]:
        h = it.get("hash", "").lower().strip()
        mag = it.get("detail_url", "")
        if not h and mag and "urn:btih:" in mag:
            m = re.search(r"urn:btih:([a-zA-Z0-9]{32,40})", mag, re.I)
            if m:
                h = m.group(1).lower().strip()
        if not h:
            continue
        with DMCA_BG_LOCK:
            if h in DMCA_BG_HASHES:
                continue
            DMCA_BG_HASHES.add(h)
        try:
            is_blocked = is_hash_or_magnet_infringing(h, mag, save=False)
            if is_blocked:
                print(f"[DMCA BG] Marcado para excluir: {it.get('title', '')}")
            changed = True
        except Exception as e:
            print(f"[DMCA BG Warn] {e}")
        finally:
            with DMCA_BG_LOCK:
                DMCA_BG_HASHES.discard(h)
    if changed: save_cache()


_EXCLUDE_4K_3D_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(4k|2160p|3d|dv|dovi|hdr|hdr10|hdr10\+)(?:$|[\s\.\-_\[\]\(\)/\|,:])|2160p|4k|dolby[\s\.\-_]*vision", re.I)

def _is_excluded_4k_3d(title="", quality=""):
    if str(quality).upper() == "4K":
        return True
    return bool(_EXCLUDE_4K_3D_RE.search(str(title or "")))

def filter_clean_results(items, max_to_check=15):
    if not items:
        return items
    items = [it for it in items if not _is_excluded_4k_3d(it.get('title', ''), it.get('quality', ''))]
    if not REAL_DEBRID_API_KEY:
        return items

    clean_items = []
    uncached = []

    for it in items[:max_to_check]:
        h = it.get("hash", "").lower().strip()
        mag = it.get("detail_url", "")
        if not h and mag and "urn:btih:" in mag:
            m = re.search(r"urn:btih:([a-zA-Z0-9]{32,40})", mag, re.I)
            if m:
                h = m.group(1).lower().strip()
                it["hash"] = h

        with cache_lock:
            known_blocked = bool(h and h in BLOCKED_HASHES)
            known_safe = bool(h and h in SAFE_HASHES)

        if known_blocked:
            print(f"[OMITIDO] Ocultado torrent bloqueado (caché): {it.get('title', '')}")
            continue
        if known_safe or it.get("instant_rd"):
            clean_items.append(it)
            continue

        if h:
            uncached.append(it)
        clean_items.append(it)

    clean_items.extend(items[max_to_check:])

    pass

    return clean_items
def _pick_rd_link(info, ep_hint="", idx=-1):
    links = info.get("links", [])
    if not links: return ""
    if 0 <= idx < len(links): return links[idx]
    if len(links) == 1: return links[0]
    sel = [f for f in info.get("files", []) if f.get("selected")]
    if len(sel) != len(links): return links[0]
    m = re.search(r"s0*(\d+)e0*(\d+)", ep_hint or "", re.I)
    if m:
        sn, en = int(m.group(1)), int(m.group(2))
        pat = re.compile(rf"(?:s0*{sn}[\.\s_-]*e0*{en}\b|\b0*{sn}x0*{en}\b|\be0*{en}\b)", re.I)
        for i, f in enumerate(sel):
            if pat.search(f.get("path", "")): return links[i]
    return links[max(range(len(sel)), key=lambda i: sel[i].get("bytes", 0))]

def _extract_tmdb_extra(d):
    cr = d.get("credits", {})
    cast, saga = [], []
    for c in cr.get("crew", []):
        if c.get("job") == "Director" and c.get("id"):
            cast.append({"id": c["id"], "name": c.get("name", ""), "role": "Director", "photo": f"https://image.tmdb.org/t/p/w185{c['profile_path']}" if c.get("profile_path") else ""})
            break
    for c in cr.get("cast", [])[:7]:
        if c.get("id"):
            cast.append({"id": c["id"], "name": c.get("name", ""), "role": c.get("character", ""), "photo": f"https://image.tmdb.org/t/p/w185{c['profile_path']}" if c.get("profile_path") else ""})
    col = d.get("belongs_to_collection")
    if col and col.get("id"):
        try:
            r = SESSION.get(f"https://api.themoviedb.org/3/collection/{col['id']}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=3.0)
            if r.status_code == 200:
                for pt in r.json().get("parts", [])[:8]:
                    t = pt.get("title") or pt.get("original_title")
                    if t: saga.append({"title": t, "year": (pt.get("release_date") or "")[:4]})
        except Exception: pass
    return cast, saga

TMDB_META_CACHE = {}
def _fetch_tmdb_metadata_uncached(q_lower, force_type="", force_id=""):
    meta = {'found':False,'tmdb_id':'','title_latino':q_lower,'title_orig':q_lower,'year':'','overview':'','poster_url':'','imdb_id':'','media_type':'movie','person_id':None,'trailer_key':'','alt_type':'','alt_id':'','alt_title':'','alt_list':[]}
    try:
        q_clean = re.sub(r"\bs\d+e\d+\b", "", q_lower, flags=re.I).strip() or q_lower
        has_ep = bool(re.search(r"\b(s\d+e\d+|temporada|season|episodio|capitulo|anime)\b", q_lower, re.I))
        qs = re.sub(r"\b(anime|serie|pelicula|película)\b", "", q_clean, flags=re.I).strip() or q_clean
        item = None
        if force_id and force_type in ('movie', 'tv'):
            r_id = SESSION.get(f"https://api.themoviedb.org/3/{force_type}/{force_id}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=4)
            if r_id.status_code == 200:
                item = r_id.json(); item['media_type'] = force_type
        resp = SESSION.get(f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(qs)}", headers=HEADERS, timeout=4)
        res_list = [r for r in (resp.json().get('results', []) if resp.status_code == 200 else []) if r.get('media_type') in ('movie', 'tv', 'person')]
        # Si no hay resultados o escribió con typo (ej: "seint seiya"), buscar también en inglés
        if len(res_list) < 3:
            resp_en = SESSION.get(f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=en-US&query={urllib.parse.quote(qs)}", headers=HEADERS, timeout=4)
            for r_en in (resp_en.json().get('results', []) if resp_en.status_code == 200 else []):
                if r_en.get('media_type') in ('movie', 'tv') and r_en.get('id') not in [x.get('id') for x in res_list]:
                    res_list.append(r_en)

        if not item and res_list:
            media_candidates = [r for r in res_list if r.get('media_type') in ('movie', 'tv')]
            if force_type in ('movie', 'tv'):
                t_m = [r for r in media_candidates if r.get('media_type') == force_type]
                item = t_m[0] if t_m else (media_candidates[0] if media_candidates else res_list[0])
            elif has_ep:
                tvs = [r for r in media_candidates if r.get('media_type') == 'tv']
                item = tvs[0] if tvs else (media_candidates[0] if media_candidates else res_list[0])
            else:
                # Si hay una serie clásica mucho más votada (ej: Saint Seiya 1986 con >500 votos vs spin-off), priorizar la más votada
                top_candidates = media_candidates[:6]
                best_voted = max(top_candidates, key=lambda x: (x.get('vote_count') or 0)) if top_candidates else None
                first = media_candidates[0] if media_candidates else res_list[0]
                if best_voted and (best_voted.get('vote_count') or 0) > (first.get('vote_count') or 0) * 2.5 and (best_voted.get('vote_count') or 0) > 200:
                    item = best_voted
                else:
                    item = first

        if item:
            ct = item.get('media_type', 'movie')
            tid = item.get('id')
            # Guardar hasta 5 versiones alternativas (con su año) para poder cambiar con 1 toque (ej: 1986 vs 2009 vs 2019)
            alts = []
            for c in res_list[:8]:
                if c.get('media_type') in ('movie', 'tv') and c.get('id') != tid:
                    cy = (c.get('release_date') or c.get('first_air_date') or '')[:4]
                    ctitle = c.get('title') or c.get('name') or ''
                    if ctitle:
                        alts.append({'type': c['media_type'], 'id': str(c['id']), 'title': f"{ctitle} ({cy})" if cy else ctitle})
            meta['alt_list'] = alts[:5]
            if alts:
                meta['alt_type'] = alts[0]['type']
                meta['alt_id'] = alts[0]['id']
                meta['alt_title'] = alts[0]['title']

            meta['found'] = True; meta['media_type'] = ct; meta['tmdb_id'] = str(tid or '')
            if ct == 'person':
                meta['person_id'] = tid; meta['title_latino'] = meta['title_orig'] = item.get('name') or q_lower
                meta['poster_url'] = f"https://image.tmdb.org/t/p/w500{item['profile_path']}" if item.get('profile_path') else ''; return meta
            meta['title_latino'] = item.get('title') or item.get('name') or q_lower
            meta['title_orig'] = item.get('original_title') or item.get('original_name') or q_lower
            dt = item.get('release_date') or item.get('first_air_date') or ''
            meta['year'] = dt[:4] if dt else ''; meta['overview'] = item.get('overview', '')
            meta['poster_url'] = f"https://image.tmdb.org/t/p/w500{item['poster_path']}" if item.get('poster_path') else ''
            if tid:
                dr = SESSION.get(f"https://api.themoviedb.org/3/{ct}/{tid}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=credits,external_ids,videos,translations,alternative_titles&include_video_language=es,en,null", headers=HEADERS, timeout=4.5)
                if dr.status_code == 200:
                    dj = dr.json()
                    if not meta['overview'] and dj.get('overview'): meta['overview'] = dj.get('overview')
                    meta["imdb_id"] = dj.get("imdb_id") or dj.get("external_ids", {}).get("imdb_id", "")
                    # Si el título original está en japonés/coreano/chino, buscar primero el título Romaji internacional (ej: Saint Seiya)
                    if not re.search(r"[a-zA-Z]{2,}", meta.get("title_orig", "")):
                        alt_arr = dj.get("alternative_titles", {}).get("results") or dj.get("alternative_titles", {}).get("titles") or []
                        romaji = ""
                        for at in alt_arr:
                            t_cand = (at.get("title") or "").strip()
                            if t_cand and re.match(r"^[a-zA-Z0-9\s:\-\'!]+$", t_cand):
                                if any(w in t_cand.lower() for w in qs.split() if len(w) >= 3):
                                    romaji = t_cand; break
                                if not romaji: romaji = t_cand
                        if romaji:
                            if ":" in romaji:
                                lp, rp = [x.strip() for x in romaji.split(":", 1)]
                                if len(lp) >= 4 and any(w in rp.lower().split() for w in ("los", "las", "del", "el", "la", "caballeros")):
                                    romaji = lp
                            meta["title_orig"] = romaji
                        else:
                            for tr in dj.get("translations", {}).get("translations", []):
                                if tr.get("iso_639_1") == "en":
                                    ent = tr.get("data", {}).get("title") or tr.get("data", {}).get("name")
                                    if ent and re.search(r"[a-zA-Z]{2,}", ent): meta["title_orig"] = ent; break
                        if not re.search(r"[a-zA-Z]{2,}", meta.get("title_orig", "")): meta["title_orig"] = meta.get("title_latino") or q_lower
                    meta["cast"], meta["saga"] = _extract_tmdb_extra(dj)
                    vids = [v for v in dj.get("videos", {}).get("results", []) if v.get("site") == "YouTube" and v.get("key")]
                    vids.sort(key=lambda v: (0 if v.get("iso_639_1") == "es" else 1, 0 if v.get("type") == "Trailer" else 1))
                    meta["trailer_key"] = vids[0]["key"] if vids else ""
    except Exception as e: print(f"[TMDB Error] {e}")
    return meta

def get_movie_metadata(query, force_type="", force_id=""):
    if not query: return {'found':False,'tmdb_id':'','title_latino':'','title_orig':'','year':'','overview':'','poster_url':'','imdb_id':'','media_type':'movie'}
    ql = f"{query.strip().lower()}|{force_type}|{force_id}"
    if ql in TMDB_META_CACHE: return dict(TMDB_META_CACHE[ql])
    res = _fetch_tmdb_metadata_uncached(query.strip().lower(), force_type, force_id)
    if res.get('found'):
        if len(TMDB_META_CACHE) > 150: TMDB_META_CACHE.pop(next(iter(TMDB_META_CACHE)), None)
        TMDB_META_CACHE[ql] = res
    return dict(res)

def extract_magnet_from_detail(url, source):
    if url.startswith('magnet:?'): return url
    try:
        resp = SESSION.get(url, headers=HEADERS, timeout=6, verify=False)
        soup = BeautifulSoup(resp.text, 'html.parser')
        
        m = soup.select_one('a[href^="magnet:"]')
        if m and m.get('href'): return m['href']
        
        raw = re.search(r'magnet:\?xt=urn:btih:[a-zA-Z0-9]+[^"\'\s<>&]*', resp.text)
        if raw: return raw.group(0)

        btn = soup.select_one('.descargas a, a.btn-torrent, .links-table a[href*="magnet"], a[href*="torrent"]')
        if btn and btn.get('href'):
            h = btn['href']
            return h if h.startswith('http') or h.startswith('magnet') else urllib.parse.urljoin(url, h)
    except Exception as e:
        print(f"[ERROR extract] {e}")
    return None

def fetch_yts_subtitles(imdb_id, movie_title="", media_type="movie", season=None, episode=None):
    subtitles = []
    seen_links = set()
    if not imdb_id and movie_title:
        try:
            s_url = f"https://yts-subs.com/search/{urllib.parse.quote(movie_title)}"
            s_res = scraper.get(s_url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=3.0)
            if s_res.status_code == 200:
                m = re.search(r'/movie-imdb/(tt\d+)', s_res.text)
                if m: imdb_id = m.group(1)
        except Exception:
            pass

    if not imdb_id:
        return subtitles

    # 1. YTS-Subs / YifySubtitles primero en películas (tienen el nombre exacto del release BluRay/WEBRip)
    if media_type != "tv":
        for base_domain in ("https://yts-subs.com", "https://yifysubtitles.ch"):
            try:
                url = f"{base_domain}/movie-imdb/{imdb_id}"
                resp = scraper.get(url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=3.0)
                if resp.status_code == 200:
                    rows = re.findall(r'<tr[^>]*>.*?</tr>', resp.text, re.DOTALL)
                    for r in rows:
                        if 'Spanish' in r or 'spanish' in r:
                            tds = re.findall(r'<td[^>]*>(.*?)</td>', r, re.DOTALL)
                            if len(tds) >= 4:
                                sub_text = re.sub(r'<[^>]+>', '', tds[2]).strip().replace('subtitle', '').strip()
                                uploader = re.sub(r'<[^>]+>', '', tds[3]).strip()
                                lk = re.search(r'href=[\'"](/subtitles/[^\'"]+)[\'"]', tds[2])
                                if lk and lk.group(1) not in seen_links:
                                    seen_links.add(lk.group(1))
                                    subtitles.append({
                                        'version': f"🎬 {sub_text}" if sub_text else '🎬 Versión WEB-DL / BluRay (YTS)',
                                        'uploader': f"YIFY · {uploader}" if uploader else 'YIFY Subs',
                                        'link': lk.group(1)
                                    })
                    if subtitles:
                        break
            except Exception:
                continue

    # 2. OpenSubtitles v3 Stremio API (Películas y Series, distingue Latino vs Español)
    try:
        if media_type == "tv":
            s_n = int(season) if season else 1
            e_n = int(episode) if episode else 1
            os_url = f"https://opensubtitles-v3.strem.io/subtitles/series/{imdb_id}:{s_n}:{e_n}.json"
        else:
            os_url = f"https://opensubtitles-v3.strem.io/subtitles/movie/{imdb_id}.json"
        os_resp = SESSION.get(os_url, headers=HEADERS, timeout=3.2)
        if os_resp.status_code == 200:
            os_subs = os_resp.json().get("subtitles", [])
            lat_list, es_list = [], []
            for sb in os_subs:
                lg = str(sb.get("lang", "")).lower()
                s_link = sb.get("url", "")
                if not s_link or s_link in seen_links:
                    continue
                if lg in ("spn", "spl") or "lat" in lg:
                    seen_links.add(s_link)
                    lat_list.append(s_link)
                elif lg in ("spa", "es") or "span" in lg:
                    seen_links.add(s_link)
                    es_list.append(s_link)
            for idx, lk in enumerate(lat_list[:6], 1):
                subtitles.append({
                    'version': f"🇲🇽 Español Latino — Opción #{idx} (UTF-8)",
                    'uploader': 'OpenSubtitles ES-LAT',
                    'link': lk
                })
            for idx, lk in enumerate(es_list[:8], 1):
                subtitles.append({
                    'version': f"🇪🇸 Español — Opción #{idx} (UTF-8)",
                    'uploader': 'OpenSubtitles ES',
                    'link': lk
                })
    except Exception as e:
        print(f"[OpenSubs v3 Error] {e}")

    return subtitles[:16]

import re, json, time, urllib.parse

def _check_rd_instant_cache(hashes_list):
    """Consulta directamente a la API de Real-Debrid qué hashes están en caché real."""
    if not hashes_list or not REAL_DEBRID_API_KEY:
        return set()
    valid_hashes = set()
    # RD permite consultar múltiples hashes separados por barra /hash1/hash2/...
    chunk_size = 40
    clean_hashes = [h.lower().strip() for h in hashes_list if re.match(r'^[a-f0-9]{40}$', h.lower().strip())]
    
    for i in range(0, len(clean_hashes), chunk_size):
        batch = clean_hashes[i:i + chunk_size]
        url = "https://api.real-debrid.com/rest/1.0/torrents/instantAvailability/" + "/".join(batch)
        try:
            r = SESSION.get(url, headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"}, timeout=7)
            if r.status_code == 200:
                data = r.json()
                for h, info in data.items():
                    if isinstance(info, dict) and info.get("rd"):
                        # Si tiene variantes de descarga en 'rd', está en caché listo para reproducir
                        if len(info["rd"]) > 0:
                            valid_hashes.add(h.lower())
        except Exception:
            pass
    return valid_hashes

def search_debrid_media_manager(imdb_id, title_orig="", media_type='movie', season=None, episode=None):
    results = []
    if not imdb_id:
        return results

    s_n = int(season) if season else 1
    e_n = int(episode) if episode else 1
    st_type = "series" if media_type == "tv" else "movie"
    q_id = f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else imdb_id

    # 1. CONSULTAR TORRENTIO RD CON TU CLAVE DE REAL-DEBRID (IGUAL QUE STREMIO)
    # Esto garantiza exactamente los mismos torrents [RD+] de tu captura
    if REAL_DEBRID_API_KEY:
        t_url = f"https://torrentio.strem.fun/realdebrid={REAL_DEBRID_API_KEY}/stream/{st_type}/{q_id}.json"
        try:
            r = SESSION.get(t_url, headers=HEADERS, timeout=6.5)
            if r.status_code == 200:
                streams = r.json().get("streams") or []
                for st in streams:
                    raw_title = st.get("title") or ""
                    name_tag = st.get("name") or ""
                    blob = f"{name_tag} {raw_title}".lower()
                    
                    # Si no es [RD+], saltar
                    if "[rd+]" not in blob and "rd+" not in blob and not st.get("url"):
                        continue
                        
                    lines = [ln.strip() for ln in raw_title.split("\n") if ln.strip()]
                    t_name = lines[0] if lines else title_orig
                    
                    ih = (st.get("infoHash") or "").lower().strip()
                    s_url = (st.get("url") or "").strip()
                    
                    if not ih and s_url:
                        m_hash = re.search(r"/d/[a-zA-Z0-9]+/(.+)", s_url)
                        # Si es link directo de RD, extraer o generar target
                        target = s_url
                    elif ih:
                        target = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(t_name)}{TRACKERS}"
                    else:
                        continue

                    # Tamaño
                    m_size = re.search(r"💾\s*([\d\.]+\s*(?:GB|MB|GiB|MiB))", raw_title, re.I)
                    size_str = m_size.group(1) if m_size else "1080p"

                    # Detección de idiomas
                    has_lat = ("🇲🇽" in raw_title) or bool(re.search(r"\b(latino|lat|dual-lat)\b", blob))
                    has_es = ("🇪🇸" in raw_title) or bool(re.search(r"\b(castellano|spanish|español|spa)\b", blob))
                    has_multi = ("multi" in blob) or ("dual" in blob) or (has_lat and "🇬🇧" in raw_title)

                    if has_lat and has_multi:
                        audio, is_lat, is_mul, prio = "Multi (Latino)", True, True, 1
                    elif has_lat:
                        audio, is_lat, is_mul, prio = "Latino", True, False, 1
                    elif has_multi:
                        audio, is_lat, is_mul, prio = "Multi (Dual)", False, True, 2
                    elif has_es:
                        audio, is_lat, is_mul, prio = "Castellano", False, False, 3
                    else:
                        audio, is_lat, is_mul, prio = "Original / VOSE", False, False, 4

                    qual = "1080p" if "1080" in blob else ("4K" if "2160" in blob or "4k" in blob else ("720p" if "720" in blob else "HD"))
                    
                    # Descartar 4K si está filtrado
                    if _is_excluded_4k_3d(t_name, qual):
                        continue

                    results.append({
                        "title": t_name,
                        "detail_url": target,
                        "hash": ih,
                        "size": size_str,
                        "seeds": "En Caché [RD+]",
                        "source": "Debrid Media Manager",
                        "quality": qual,
                        "audio": audio,
                        "is_multi": is_mul,
                        "is_latino": is_lat,
                        "instant_rd": True,
                        "priority": prio
                    })
        except Exception as e:
            print(f"[Torrentio RD Error] {e}")

    # 2. RESPALDO DMM CON COMPROBACIÓN REAL DE CACHÉ EN REAL-DEBRID
    if len(results) < 5:
        try:
            chal_resp = SESSION.get("https://debridmediamanager.com/api/challenge", headers=HEADERS, timeout=4)
            if chal_resp.status_code == 200:
                chal = chal_resp.json()
                token, chash = chal.get("token"), chal.get("hash")
                if token and chash:
                    endpoint = "series" if media_type == 'tv' else "movie"
                    dmm_url = f"https://debridmediamanager.com/api/torrents/{endpoint}?imdbId={imdb_id}&dmmProblemKey={token}&solution={chash}"
                    d_resp = SESSION.get(dmm_url, headers=HEADERS, timeout=5)
                    if d_resp.status_code == 200:
                        torrents = d_resp.json().get("results", []) or []
                        dmm_valid = [t for t in torrents if t.get("hash") and not _is_excluded_4k_3d(t.get("title", ""))]
                        
                        # Consultar caché directo de RD
                        hashes = [t["hash"].lower() for t in dmm_valid[:30]]
                        if hashes and REAL_DEBRID_API_KEY:
                            url_chk = "https://api.real-debrid.com/rest/1.0/torrents/instantAvailability/" + "/".join(hashes)
                            r_chk = SESSION.get(url_chk, headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"}, timeout=6)
                            cached_set = set()
                            if r_chk.status_code == 200:
                                for h_k, info in r_chk.json().items():
                                    if isinstance(info, dict) and info.get("rd") and len(info["rd"]) > 0:
                                        cached_set.add(h_k.lower())

                            for t in dmm_valid:
                                h = t["hash"].lower()
                                is_inst = h in cached_set
                                name = t.get("title") or title_orig
                                sz_mb = t.get("fileSize") or 0
                                sz_str = f"{sz_mb/1024:.2f} GB" if sz_mb >= 1024 else f"{sz_mb:.0f} MB"
                                mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(name)}{TRACKERS}"
                                nl = name.lower()
                                qual = "1080p" if "1080" in nl else ("720p" if "720" in nl else "HD")
                                
                                results.append({
                                    "title": name,
                                    "detail_url": mag,
                                    "hash": h,
                                    "size": sz_str,
                                    "seeds": "En Caché [RD+]" if is_inst else "No Cacheado",
                                    "source": "Debrid Media Manager",
                                    "quality": qual,
                                    "audio": "Original / VOSE",
                                    "is_multi": "multi" in nl or "dual" in nl,
                                    "is_latino": "latino" in nl or "lat" in nl,
                                    "instant_rd": is_inst,
                                    "priority": 1 if is_inst else 4
                                })
        except Exception:
            pass

    # Incluir también los enlaces BluRay directos de LAT-ADD arriba en la pestaña principal
    try:
        lat_items = search_lat_add(imdb_id, title_orig, media_type, season, episode)
        for li in lat_items:
            li_copy = dict(li)
            li_copy["source"] = "Debrid Media Manager (LAT-ADD)"
            results.insert(0, li_copy)
    except Exception:
        pass

    # Ordenar priorizando: 1) En caché, 2) Idioma (Latino/Multi), 3) BluRay y Mayor Peso (GB) primero (antes que webrips ligeros de Cinecalidad)
    results.sort(key=lambda x: (
        0 if x.get("instant_rd") else 1,
        x.get("priority", 4),
        0 if re.search(r"\b(bluray|blu-ray|bdremux|remux|truehd)\b", x.get("title", ""), re.I) else 1,
        -_parse_size_mb(x.get("size", ""))
    ))
    return results

CINECALIDAD_MIRRORS = [
    "https://cinecalidad.am",
    "https://cinecalidad.ro",
    "https://cinecalidad.lat",
    "https://cinecalidad.ms",
    "https://cinecalidad.fi",
    "https://cinecalidad.gg",
    "https://cinecalidad.ac"
]
_active_cinecalidad = {"domain": "https://cinecalidad.am", "checked": 0}

DONTORRENT_MIRRORS = [
    "https://dontorrent.supply",
    "https://dontorrent.lol",
    "https://dontorrent.fi",
    "https://dontorrent.re",
    "https://dontorrent.pe",
    "https://dontorrent.tf",
    "https://dontorrent.link",
    "https://dontorrent.xyz"
]
_active_dontorrent = {"domain": "https://dontorrent.supply", "checked": 0}

def _refresh_dontorrent_bg():
    now = time.time()
    current = _active_dontorrent["domain"]
    for d in [current] + [m for m in DONTORRENT_MIRRORS if m != current]:
        try:
            r = SESSION.get(d, headers=HEADERS, timeout=2.2, verify=False)
            if r.status_code in (200, 301, 302):
                _active_dontorrent["domain"] = d
                break
        except Exception:
            continue
    _active_dontorrent["checked"] = now

def get_active_dontorrent():
    now = time.time()
    if now - _active_dontorrent["checked"] >= 300:
        _active_dontorrent["checked"] = now
        DMCA_EXECUTOR.submit(_refresh_dontorrent_bg)
    return _active_dontorrent["domain"]



LAT_ADD_BASE = "https://lat-add.lzid.me/7HXUx2Nb0XQQpj0REIGDO31qHYQzBD1A"

def _parse_size_mb(text):
    m = re.search(r"([\d\.]+)\s*(GB|GiB|MB|MiB)", str(text or ""), re.I)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).upper()
    return val * 1024.0 if ("G" in unit) else val

def search_lat_add(imdb_id, title_display="", media_type="movie", season=None, episode=None, tmdb_id=""):
    results = []
    endpoint_type = "series" if media_type == "tv" else "movie"
    s_n, e_n = (season or 1), (episode or 1)
    ep_tag = f" S{int(s_n):02d}E{int(e_n):02d}" if media_type == "tv" else ""

    id_candidates = []
    if imdb_id:
        id_candidates.append(f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else imdb_id)
    if tmdb_id:
        id_candidates.append(f"tmdb:{tmdb_id}:{s_n}:{e_n}" if media_type == "tv" else f"tmdb:{tmdb_id}")

    for q_id in id_candidates:
        url = f"{LAT_ADD_BASE}/stream/{endpoint_type}/{urllib.parse.quote(str(q_id))}.json"
        try:
            resp = SESSION.get(url, headers=HEADERS, timeout=7.5)
            if resp.status_code != 200:
                resp = scraper.get(url, headers=HEADERS, timeout=7.5)
            if resp.status_code == 200:
                streams = resp.json().get("streams") or []
                for st in streams:
                    s_url = (st.get("url") or st.get("externalUrl") or "").strip()
                    ih = (st.get("infoHash") or "").strip().lower()
                    name_raw = (st.get("name") or "").replace("\n", " ").strip()
                    desc_raw = (st.get("title") or st.get("description") or "").replace("\n", " | ").strip()
                    blob = f"{name_raw} {desc_raw}".lower()

                    quality = "4K" if ("2160" in blob or "4k" in blob) else ("1080p" if "1080" in blob else ("720p" if "720" in blob else "1080p"))
                    if _is_excluded_4k_3d(f"{name_raw} {desc_raw}", quality):
                        continue

                    # Priorizar SIEMPRE la URL directa de LAT-ADD (igual que hace Stremio)
                    if s_url and s_url.startswith(("http://", "https://")):
                        target = s_url
                    elif ih:
                        target = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(title_display + ep_tag)}{TRACKERS}"
                    else:
                        continue

                    m_sz = re.search(r"([\d\.]+\s*(?:GB|MB|GiB|MiB))", f"{name_raw} {desc_raw}", re.I)
                    sz_str = m_sz.group(1) if m_sz else "BluRay / Directo"
                    sz_mb = _parse_size_mb(sz_str)

                    card_title = desc_raw if desc_raw else f"{title_display}{ep_tag} [{quality}]"

                    results.append({
                        'title': card_title,
                        'detail_url': target,
                        'hash': ih,
                        'size': sz_str,
                        'size_mb': sz_mb,
                        'seeds': 'En Caché [LAT-ADD]',
                        'source': 'LAT-ADD 1080p',
                        'quality': quality,
                        'audio': '🇲🇽 Latino (Original)',
                        'is_multi': ('multi' in blob or 'dual' in blob),
                        'is_latino': True,
                        'instant_rd': True,
                        'priority': 0
                    })
                if results:
                    break
        except Exception as e:
            print(f"[Lat-Add Error] {e}")
    # Ordenar primero el de mayor peso/bitrate (ej: 8.5 GB BluRay primero)
    results.sort(key=lambda x: -x.get('size_mb', 0))
    return results

ADDON_LATAM_BASE = "https://addonlatam.duckdns.org/A0wrYOb7z4LiG5vrhQwcb-g4"

def search_addon_latam(imdb_id, title_display="", media_type="movie", season=None, episode=None):
    results = []
    if not imdb_id: return results
    endpoint_type = "series" if media_type == "tv" else "movie"
    s_n, e_n = (season or 1), (episode or 1)
    ep_tag = f" S{int(s_n):02d}E{int(e_n):02d}" if media_type == "tv" else ""
    query_id = f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else imdb_id
    url = f"{ADDON_LATAM_BASE}/stream/{endpoint_type}/{query_id}.json"
    try:
        resp = SESSION.get(url, headers=HEADERS, timeout=4.5)
        if resp.status_code == 200:
            for st in resp.json().get("streams", []):
                s_url = st.get("url", "")
                ih = st.get("infoHash", "").strip().lower()
                blob = f"{st.get('name', '')} {st.get('title', '')}".lower()
                quality = "1080p" if "1080" in blob else ("720p" if "720" in blob else ("4K" if "2160" in blob or "4k" in blob else "HD"))
                if ih: target = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(title_display + ep_tag)}{TRACKERS}"
                elif s_url: target = s_url
                else: continue
                t_tag = st.get("title", "").split("\n")[0].strip()
                card_title = f"{title_display} - {t_tag}" if t_tag else f"{title_display} [{quality}] Latam"
                results.append({'title': card_title, 'detail_url': target, 'hash': ih, 'size': 'Stream Directo', 'seeds': 'Activo', 'source': 'Addon Latam', 'quality': quality, 'audio': 'Latino', 'is_multi': False, 'is_latino': True, 'instant_rd': False, 'priority': 1})
    except Exception: pass
    return results

def search_cinecalidad(query):
    results = []
    current_active = _active_cinecalidad.get("domain", CINECALIDAD_MIRRORS[0])
    ordered_mirrors = [current_active] + [m for m in CINECALIDAD_MIRRORS if m != current_active]
    for base_url in ordered_mirrors:
        try:
            url = f"{base_url}/?s={urllib.parse.quote(query)}"
            resp = None
            try:
                resp = scraper.get(url, headers=HEADERS, timeout=4.0)
            except Exception:
                resp = None
            if resp is None or resp.status_code not in (200, 301, 302):
                try:
                    resp = SESSION.get(url, headers=HEADERS, timeout=3.5, verify=False)
                except Exception:
                    resp = None
            if resp and resp.status_code == 200 and ('html' in resp.headers.get('Content-Type', '').lower() or '<html' in resp.text[:250].lower()):
                soup = BeautifulSoup(resp.text, 'html.parser')
                items = soup.select('div.home-post, article, div.item, .item-pelicula')
                for item in items:
                    a = item.select_one('a')
                    if a:
                        t = a.get('title') or a.get_text(strip=True)
                        href = a.get('href', '')
                        if href and not href.startswith('http'):
                            href = urllib.parse.urljoin(base_url, href)
                        if t and len(t) > 2:
                            results.append({
                                'title': t,
                                'detail_url': href,
                                'size': '1080p',
                                'seeds': 'Activo',
                                'source': 'Cinecalidad',
                                'quality': '1080p',
                                'audio': 'Latino',
                                'is_multi': False,
                                'is_latino': True,
                                'instant_rd': False,
                                'priority': 2
                            })
                if results:
                    _active_cinecalidad["domain"] = base_url
                    break
        except Exception:
            continue
    return results

NYAA_MIRRORS = [
    "https://nyaa.si",
    "https://nyaa.iss.ink",
    "https://nyaa.land",
    "https://nyaa.media"
]

def _nyaa_fetch_rss(q_str):
    q_enc = urllib.parse.quote(q_str)
    for domain in NYAA_MIRRORS:
        url = f"{domain}/?page=rss&q={q_enc}&c=1_0&f=0&s=seeders&o=desc"
        try:
            getter = scraper.get if "nyaa.media" in domain else SESSION.get
            resp = getter(url, headers=HEADERS, timeout=3.2)
            if resp.status_code == 200 and "<item>" in resp.text:
                return re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
        except Exception:
            pass
        try:
            resp = scraper.get(url, headers=HEADERS, timeout=3.5)
            if resp.status_code == 200 and "<item>" in resp.text:
                return re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
        except Exception:
            continue
    return []

def search_nyaa(query_en, *args):
    import html as _html
    results = []
    raw_q = (query_en or "").strip()
    if not raw_q:
        return results

    ep_m = re.search(r'\bs0*(\d+)e0*(\d+)\b', raw_q, re.I)
    req_s = int(ep_m.group(1)) if ep_m else None
    req_e = int(ep_m.group(2)) if ep_m else None

    base_q = re.sub(r'\bs\d+e\d+\b', '', raw_q, flags=re.I).strip()

    search_title = base_q
    try:
        m_info = get_movie_metadata(base_q)
        for cand in (m_info.get('title_orig', ''), m_info.get('title_latino', '')):
            if cand and re.search(r'[a-zA-Z]', cand):
                search_title = cand
                break
    except Exception:
        pass

    # Si el título tiene ":" con traducción en español pegada (ej: "Saint Seiya: Los Caballeros del Zodiaco"), quedarse solo con "Saint Seiya"
    if ":" in search_title:
        left_p, right_p = [x.strip() for x in search_title.split(":", 1)]
        if len(left_p) >= 4 and any(w in right_p.lower().split() for w in ("los", "las", "del", "el", "la", "caballeros", "guerreros")):
            search_title = left_p

    q_words = [w for w in re.findall(r'[a-z0-9]{2,}', search_title.lower()) if w not in ('the', 'season', 'part', 'los', 'las', 'del', 'caballeros', 'zodiaco')]
    if not q_words:
        q_words = [w for w in re.findall(r'[a-z0-9]{2,}', base_q.lower()) if len(w) >= 2]
    compact_title = re.sub(r'[^a-z0-9]+', '', search_title.lower())

    # Detectar spin-offs que NO deben mezclarse si el usuario no los pidió en su búsqueda
    spinoff_kws = ["battle for sanctuary", "soul of gold", "lost canvas", "saintia sho", "saint seiya omega", "knights of the zodiac"]
    q_low_full = (raw_q + " " + search_title).lower()
    forbidden_spinoffs = [sp for sp in spinoff_kws if sp not in q_low_full]

    raw_items = []
    # Siempre traer los resultados principales de la serie (donde están los Packs 1986 001-114) + búsqueda de episodio
    raw_items.extend(_nyaa_fetch_rss(search_title))
    if req_s is not None and req_e is not None:
        ep_query = f"{search_title} {req_e:02d}" if req_s == 1 else f"{search_title} {req_s} {req_e:02d}"
        raw_items.extend(_nyaa_fetch_rss(ep_query))

    seen_hashes = set()
    nyaa_trackers = "&tr=http%3A%2F%2Fnyaa.tracker.wf%3A7777%2Fannounce&tr=udp%3A%2F%2Ftracker.doko.moe%3A6969%2Fannounce"

    for item in raw_items:
        try:
            h_m = re.search(r'<nyaa:infoHash>(.*?)</nyaa:infoHash>', item)
            if not h_m:
                continue
            h = h_m.group(1).strip().lower()
            if not h or h in seen_hashes:
                continue

            title_m = re.search(r'<title><!\[CDATA\[(.*?)\]\]></title>', item)
            if not title_m:
                title_m = re.search(r'<title>(.*?)</title>', item)
            title = _html.unescape(title_m.group(1).strip()) if title_m else ''
            if not title:
                continue

            nl = title.lower()
            nl_compact = re.sub(r'[^a-z0-9]+', '', nl)

            # Excluir spin-offs distintos (como Battle for Sanctuary, Soul of Gold, Lost Canvas) cuando se busca la serie clásica
            if any(sp in nl for sp in forbidden_spinoffs):
                continue

            if q_words:
                if sum(1 for w in q_words if w in nl) < max(1, (len(q_words) + 1) // 2) and (len(compact_title) < 4 or compact_title not in nl_compact):
                    continue

            seen_hashes.add(h)

            is_film = bool(re.search(r'\b(film|movie|ova|pelicula|tenkai|abel|lucifer|eris|asgard)\s*\d*\b', nl))
            is_batch = any(k in nl for k in ('batch', 'complete', 'completa', 'collection', 'season', '1986', '01-', '001-', '1-114', '01-114', '001-114', 's01', 'box', 'bdrip', 'bluray', 'blu-ray')) and not is_film

            match_tier = 1
            if req_s is not None and req_e is not None:
                if req_s == 1:
                    other_season = bool(re.search(r'\b(s0*[2-9]|season\s*[2-9]|[2-9](?:nd|rd|th)\s+season)\b', nl))
                else:
                    other_season = not bool(re.search(rf'\b(s0*{req_s}|season\s*0*{req_s}|{req_s}(?:nd|rd|th)\s+season)\b', nl))

                has_ep = bool(re.search(rf'(?:s0*{req_s}[.\s_-]*e0*{req_e}\b|-\s*0*{req_e}\b|\bep(?:isode)?\s*0*{req_e}\b|\[\s*0*{req_e}\s*\]|\b0*{req_e}\s*\[)', nl))
                has_other_single_ep = bool(re.search(r'(?:-\s*\d{2,3}\b|\bs\d+e\d+\b|\bep(?:isode)?\s*\d{1,3}\b)', nl)) and not has_ep and not re.search(r'\d+\s*-\s*\d+', nl)

                if is_film or other_season or has_other_single_ep:
                    continue
                elif has_ep and not is_batch:
                    match_tier = 0
                elif is_batch:
                    match_tier = 1
                else:
                    match_tier = 2
            else:
                if is_film:
                    match_tier = 2
                elif is_batch:
                    match_tier = 0
                else:
                    match_tier = 1

            sz_m = re.search(r'<nyaa:size>(.*?)</nyaa:size>', item)
            sz_str = sz_m.group(1) if sz_m else 'N/D'
            sd_m = re.search(r'<nyaa:seeders>(.*?)</nyaa:seeders>', item)
            seeds = sd_m.group(1).strip() if sd_m else '0'
            try:
                seeds_int = int(seeds)
            except Exception:
                seeds_int = 0

            multi_kws = ["dual", "multisub", "multiple sub", "multi-sub", "multi-audio", "latino", "castellano", "spanish", "español", "spa", "esp"]
            multi_groups = ["erai-raws", "toonshub", "varyg", "dkb"]
            cjk_only = bool(re.search(r'(\[cht\]|\[chs\]|\[baha\]|\[big5\]|\[gb\]|\braw\b)', nl))
            french_only = bool(re.search(r'\b(vostfr|multi-french|vf|french)\b', nl)) and not any(w in nl for w in ("spa", "esp", "latino", "english", "multi-sub", "multi-audio"))

            if not french_only and (any(k in nl for k in multi_kws) or any(g in nl for g in multi_groups)):
                is_multi = True
                priority = 1
                if "dual" in nl or "multi-audio" in nl:
                    audio = "Dual Audio / Multi"
                elif any(w in nl for w in ("latino", "castellano", "spanish", "español", "spa", "esp")):
                    audio = "Español / Multi-Subs"
                else:
                    audio = "Multi (Audio/Subs)"
            elif not cjk_only and not french_only:
                is_multi = False
                priority = 2
                audio = "Japonés / Subs EN"
            else:
                is_multi = False
                priority = 3
                audio = "Japonés / Otros Subs"

            if is_batch:
                audio = f"📦 Pack Serie · {audio}"

            quality = '1080p' if '1080' in nl else ('4K' if '2160' in nl or '4k' in nl else ('720p' if '720' in nl else 'HD'))
            mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(title)}{TRACKERS}" + nyaa_trackers

            results.append({
                'title': title,
                'detail_url': mag,
                'hash': h,
                'size': sz_str,
                'seeds': seeds,
                'seeds_int': seeds_int,
                'source': 'Nyaa Anime',
                'quality': quality,
                'audio': audio,
                'is_multi': is_multi,
                'is_batch': is_batch,
                'match_tier': match_tier,
                'is_latino': False,
                'priority': priority,
                'instant_rd': False
            })
        except Exception:
            continue

    results.sort(key=lambda x: (
        0 if x.get('seeds_int', 0) > 0 else 1,
        x.get('match_tier', 1),
        x.get('priority', 3),
        -x.get('seeds_int', 0)
    ))
    return results[:60]

def search_thepiratebay(query, media_type='movie'):
    results = []
    try:
        category = '0' if media_type == 'all' else ('205' if media_type == 'tv' else '200')
        url = f"https://apibay.org/q.php?q={urllib.parse.quote(query)}&cat={category}"
        resp = scraper.get(url, headers=HEADERS, timeout=6)
        if resp.status_code == 200 and resp.text.strip() != 'no results':
            ep_m_tpb = re.search(r's0*(\d+)e0*(\d+)', query, re.I)
            for item in resp.json()[:45]:
                name = item.get('name', '')
                h = item.get('info_hash', '').lower()
                sz = int(item.get('size', 0))
                if name and h and h != '0'*40:
                    m = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(name)}{TRACKERS}"
                    sz_str = f"{sz/(1024**3):.2f} GB" if sz > 1024**3 else f"{sz/(1024**2):.1f} MB"
                    
                    nl = name.lower()
                    is_multi = False
                    is_latino = False
                    priority = 4

                    multi_kws = ["multi", "dual", "multi-audio", "multisubs", "multi-subs", "mvo"]
                    latino_kws = ["latino", "lat", "audio latino", "latin"]
                    castellano_kws = ["castellano", "spanish", "cast", "español", "spa"]

                    has_multi = any(k in nl for k in multi_kws)
                    has_latino = any(re.search(rf"(^|[^a-z0-9])({re.escape(k)})([^a-z0-9]|$)", nl) for k in latino_kws)
                    has_cast = any(re.search(rf"(^|[^a-z0-9])({re.escape(k)})([^a-z0-9]|$)", nl) for k in castellano_kws)

                    if has_multi and has_latino:
                        audio = 'Multi (Latino)'
                        is_multi = True
                        is_latino = True
                        priority = 1
                    elif has_multi:
                        audio = 'Multi (Dual)'
                        is_multi = True
                        priority = 1
                    elif has_latino:
                        audio = 'Latino'
                        is_latino = True
                        priority = 2
                    elif has_cast:
                        audio = 'Castellano'
                        priority = 3
                    else:
                        audio = 'Original / VOSE'
                        priority = 4

                    quality = '1080p' if '1080' in nl else ('4K' if '2160' in nl or '4k' in nl else 'HD')

                    results.append({
                        'title': name,
                        'detail_url': m,
                        'hash': h,
                        'size': sz_str,
                        'seeds': item.get('seeders', '0'),
                        'source': 'ThePirateBay',
                        'quality': quality,
                        'audio': audio,
                        'is_multi': is_multi,
                        'is_latino': is_latino,
                        'priority': priority,
                        'instant_rd': False
                    })
    except Exception: pass
    return results

def search_yts(query, imdb_id=""):
    results = []
    q_term = imdb_id if imdb_id else query
    if not q_term:
        return results
    for domain in ("https://yts.mx", "https://yts.lt"):
        try:
            url = f"{domain}/api/v2/list_movies.json?query_term={urllib.parse.quote(q_term)}&limit=10"
            resp = SESSION.get(url, headers=HEADERS, timeout=4.0)
            if resp.status_code == 200:
                movies = (resp.json().get("data") or {}).get("movies") or []
                for mv in movies[:10]:
                    m_title = mv.get("title") or query
                    m_year = mv.get("year") or ""
                    for tor in mv.get("torrents") or []:
                        h = (tor.get("hash") or "").lower().strip()
                        if not h:
                            continue
                        qual = tor.get("quality") or "1080p"
                        if qual == "2160p":
                            qual = "4K"
                        v_codec = tor.get("video_codec") or ""
                        t_type = tor.get("type") or "web"
                        size_str = tor.get("size") or "HD"
                        seeds = str(tor.get("seeds") or "Activo")
                        name = f"{m_title} ({m_year}) [{qual}.{t_type.upper()}.{v_codec}] - YTS"
                        mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(name)}{TRACKERS}"
                        results.append({
                            'title': name,
                            'detail_url': mag,
                            'hash': h,
                            'size': size_str,
                            'seeds': seeds,
                            'source': 'YTS Oficial',
                            'quality': qual,
                            'audio': 'Inglés / Subs',
                            'is_multi': False,
                            'is_latino': False,
                            'priority': 3 if qual == '1080p' else 4,
                            'instant_rd': False
                        })
                if results:
                    break
        except Exception as e:
            print(f"[YTS JSON API Error] {e}")
    return results

def search_torrentio(imdb_id, media_type="movie", season=None, episode=None):
    results = []
    if not imdb_id:
        return results
    st_type = "series" if media_type == "tv" else "movie"
    s_n = int(season) if season else 1
    e_n = int(episode) if episode else 1
    q_id = f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else imdb_id
    url = f"https://torrentio.strem.fun/stream/{st_type}/{q_id}.json"
    try:
        resp = scraper.get(url, headers=HEADERS, timeout=4.5)
        if resp.status_code != 200:
            resp = SESSION.get(url, headers=HEADERS, timeout=4.0)
        if resp.status_code == 200:
            streams = resp.json().get("streams") or []
            for st in streams[:55]:
                ih = (st.get("infoHash") or "").lower().strip()
                if not ih:
                    continue
                raw_title = st.get("title") or ""
                lines = [ln.strip() for ln in raw_title.split("\n") if ln.strip()]
                t_name = lines[0] if lines else "Torrent"
                meta_line = " ".join(lines[1:]) if len(lines) > 1 else raw_title
                blob = raw_title.lower()

                m_seeds = re.search(r"👤\s*(\d+)", raw_title)
                seeds = m_seeds.group(1) if m_seeds else "Activo"
                m_size = re.search(r"💾\s*([\d\.]+\s*(?:GB|MB))", raw_title, re.I)
                size_str = m_size.group(1) if m_size else "HD"
                m_src = re.search(r"⚙️\s*([^\n]+)", raw_title)
                src_tag = m_src.group(1).strip() if m_src else "Torrentio"

                has_lat = ("🇲🇽" in raw_title) or bool(re.search(r"\b(latino|lat|dual)\b", blob))
                has_es = ("🇪🇸" in raw_title) or bool(re.search(r"\b(castellano|spanish|español|spa)\b", blob))
                has_multi = ("multi" in blob) or ("dual" in blob) or (has_lat and "🇬🇧" in raw_title)

                if has_lat and has_multi:
                    audio, is_lat, is_mul, prio = "Multi (Latino)", True, True, 1
                elif has_lat:
                    audio, is_lat, is_mul, prio = "Latino", True, False, 1
                elif has_multi:
                    audio, is_lat, is_mul, prio = "Multi (Dual)", False, True, 1
                elif has_es:
                    audio, is_lat, is_mul, prio = "Castellano", False, False, 2
                else:
                    audio, is_lat, is_mul, prio = "Original / VOSE", False, False, 3

                qual = "1080p" if "1080" in blob else ("4K" if "2160" in blob or "4k" in blob else ("720p" if "720" in blob else "HD"))
                mag = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(t_name)}{TRACKERS}"
                results.append({
                    'title': t_name,
                    'detail_url': mag,
                    'hash': ih,
                    'size': size_str,
                    'seeds': seeds,
                    'source': f"Torrentio ({src_tag[:14]})",
                    'quality': qual,
                    'audio': audio,
                    'is_multi': is_mul,
                    'is_latino': is_lat,
                    'priority': prio,
                    'instant_rd': False
                })
    except Exception as e:
        print(f"[Torrentio Error] {e}")
    return results

HTML = """<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=5.0, viewport-fit=cover"><title>The Kop Cinema</title>
<meta name="theme-color" content="#0a0907">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="The Kop Cinema">
<meta name="description" content="The Kop Cinema - Cine, Películas y Catálogo Streaming Stremio">
<link rel="icon" type="image/svg+xml" href="/icon-192.png?v=lfc_gold_hd">
<link rel="apple-touch-icon" href="/icon-192.png?v=lfc_gold_hd">
<link rel="manifest" href="/manifest.json?v=lfc_gold_hd">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Permanent+Marker&family=Outfit:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
* { box-sizing: border-box; }
html,body{max-width:100%;overflow-x:hidden;}.hc-btns{display:flex;gap:5px;margin-top:8px;flex-wrap:wrap;}.hc-btns button{background:#1e293b;color:#fff;border:1px solid #334155;border-radius:7px;padding:5px 9px;font-size:0.73rem;font-weight:700;cursor:pointer;}.hc-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;}.hc-item{display:flex;align-items:center;gap:6px;background:#131b2e;border:1px solid #1e293b;border-radius:8px;padding:5px 7px;text-decoration:none;color:#e2e8f0;font-size:0.73rem;min-width:0;overflow:hidden;}.hc-item img{width:26px;height:26px;border-radius:50%;object-fit:cover;flex-shrink:0;}.hc-item span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}.hc-saga{display:block;margin-top:5px;background:rgba(230,26,56,0.14);border:1px solid rgba(230,26,56,0.35);color:#fecdd3;border-radius:7px;padding:6px 9px;font-size:0.72rem;font-weight:700;text-decoration:none;} #rd-files-btn{display:none;margin-top:8px;width:100%;padding:7px;background:#162035;border:1px solid #3b82f6;color:#93c5fd;border-radius:8px;font-size:0.75rem;font-weight:700;cursor:pointer;}#rd-files-box{display:none;max-height:150px;overflow-y:auto;margin-top:6px;background:#090d16;border:1px solid #1e293b;border-radius:8px;padding:6px;}.rdf-it{padding:6px 8px;margin-bottom:4px;background:#131b2e;border-radius:6px;color:#e2e8f0;font-size:0.72rem;cursor:pointer;display:flex;justify-content:space-between;gap:6px;} 
.wp-modal{display:none;position:fixed;inset:0;background:#000;z-index:10500;flex-direction:column;justify-content:space-between;backdrop-filter:none !important;-webkit-backdrop-filter:none !important;}
.wp-top{display:flex;align-items:center;justify-content:space-between;padding:12px 14px;background:#0a0f1d;border-bottom:1px solid #1e293b;gap:10px;}
.wp-title{color:#f8fafc;font-weight:800;font-size:0.92rem;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.wp-close{padding:7px 13px;border-radius:8px;border:1px solid #ef4444;background:#991b1b;color:#fff;font-weight:800;font-size:0.78rem;cursor:pointer;}
.wp-video-wrap{flex:1;display:flex;align-items:center;justify-content:center;background:#000;position:relative;overflow:hidden;width:100%;}
.wp-video{width:100%;max-height:100%;background:#000;outline:none;}
.wp-controls{display:flex;flex-direction:column;gap:8px;padding:12px 14px 20px 14px;background:#0a0f1d;border-top:1px solid #1e293b;}
.wp-row{display:flex;gap:6px;justify-content:center;flex-wrap:wrap;}
.wp-btn{flex:1;min-width:62px;padding:9px 8px;border-radius:9px;border:1px solid #334155;background:#151e33;color:#f1f5f9;font-weight:700;font-size:0.76rem;text-align:center;cursor:pointer;}
.wp-btn:active{transform:scale(0.96);background:#1e293b;}

body { font-family: -apple-system, sans-serif; background: #0b0f19; color: #f3f4f6; margin: 0; padding: 12px; }
.kop-header-bar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; padding: 4px 4px 2px 4px; position: relative; width: 100%; }
.kop-back-btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; background: rgba(255, 255, 255, 0.08); border: 1px solid rgba(255, 255, 255, 0.16); color: #f1f5f9; border-radius: 12px; padding: 8px 14px; font-size: 0.86rem; font-weight: 700; cursor: pointer; transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1); outline: none; box-shadow: 0 2px 8px rgba(0, 0, 0, 0.4); -webkit-tap-highlight-color: transparent; flex-shrink: 0; }
.kop-back-btn:hover, .kop-back-btn:active { background: rgba(230, 26, 56, 0.22); border-color: #e61a38; color: #ffffff; transform: translateY(-1px); box-shadow: 0 0 14px rgba(230, 26, 56, 0.45); }
.kop-back-icon { width: 18px; height: 18px; stroke: currentColor; }
.kop-back-text { font-family: 'Outfit', -apple-system, sans-serif; letter-spacing: 0.3px; }
.kop-header-center { flex: 1; display: flex; justify-content: center; align-items: center; }
.kop-header-spacer { width: 82px; flex-shrink: 0; }
@media (max-width: 480px) {
  .kop-back-btn { padding: 7px 11px; font-size: 0.8rem; gap: 5px; }
  .kop-header-spacer { width: 68px; }
}
.kop-brand-btn { display: inline-flex; align-items: center; justify-content: center; gap: 8px; background: transparent; border: none; padding: 6px 14px; border-radius: 12px; cursor: pointer; text-decoration: none; transition: all 0.22s cubic-bezier(0.4, 0, 0.2, 1); outline: none; -webkit-tap-highlight-color: transparent; }
.kop-brand-btn:hover, .kop-brand-btn:active { background: rgba(230,26,56,0.08); transform: translateY(-1px) scale(1.02); }
.kop-logo-text { font-size: 1.85rem; line-height: 1; letter-spacing: 2px; display: flex; align-items: center; gap: 8px; }
.kop-word-the-kop { font-family: 'Bebas Neue', Impact, sans-serif; color: #f8fafc; letter-spacing: 3px; font-size: 1.95rem; text-shadow: 0 0 12px rgba(255,255,255,0.25); }
.kop-word-cinema { font-family: 'Permanent Marker', 'Brush Script MT', cursive, sans-serif; color: #ff2a4b; font-style: italic; letter-spacing: 2.5px; font-size: 1.7rem; text-shadow: 0 0 16px rgba(255,42,75,0.75); }
.kop-modal-backdrop { position: fixed; inset: 0; background: #070a13; z-index: 10000; display: flex; flex-direction: column; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; overscroll-behavior-y: contain; will-change: scroll-position; }
@keyframes kopFadeIn { from { opacity: 0; } to { opacity: 1; } }
.kop-modal-card { width: 100%; min-height: 100vh; background: #070a13; border: none; border-radius: 0; box-shadow: none; display: flex; flex-direction: column; position: relative; }
.kop-modal-top-line { height: 3px; width: 100%; background: linear-gradient(90deg, #c8102e, #e61a38, #f59e0b, #e61a38, #c8102e); }
.kop-modal-header { position: sticky; top: 0; z-index: 40; padding: 10px 12px; border-bottom: 1px solid rgba(255,255,255,0.08); display: flex; flex-direction: column; gap: 8px; background: #070a13; transform: translateZ(0); }
.kop-modal-header-top { display: flex; align-items: center; justify-content: space-between; width: 100%; }
.kop-modal-search-row { display: flex; width: 100%; }
.kop-modal-search-bar { display: flex; gap: 8px; width: 100%; position: relative; }
.kop-modal-close-btn { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12); color: #cbd5e1; border-radius: 10px; padding: 6px 14px; display: inline-flex; align-items: center; gap: 6px; font-size: 0.82rem; font-weight: 600; cursor: pointer; transition: all 0.2s; }
.kop-modal-close-btn:hover { background: rgba(230,26,56,0.2); color: #fff; border-color: #e61a38; }
.kop-scroll-top-btn { position: fixed; bottom: 24px; right: 20px; width: 48px; height: 48px; border-radius: 50%; background: rgba(17, 24, 39, 0.92); border: 1.5px solid rgba(244, 63, 94, 0.45); color: #fff; display: flex; align-items: center; justify-content: center; box-shadow: 0 6px 20px rgba(0, 0, 0, 0.65), 0 0 16px rgba(225, 29, 72, 0.35); cursor: pointer; z-index: 10005; opacity: 0; pointer-events: none; transform: translateY(18px) scale(0.9); transition: opacity 0.25s cubic-bezier(0.16, 1, 0.3, 1), transform 0.25s cubic-bezier(0.16, 1, 0.3, 1), background 0.18s, border-color 0.18s; backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); -webkit-tap-highlight-color: transparent; }
.kop-scroll-top-btn.visible { opacity: 1; pointer-events: auto; transform: translateY(0) scale(1); }
.kop-scroll-top-btn:active { transform: scale(0.92); background: #e11d48; border-color: #f43f5e; }
.kop-scroll-top-btn svg { width: 22px; height: 22px; stroke: #ffffff; stroke-width: 2.6; fill: none; stroke-linecap: round; stroke-linejoin: round; }
.kop-filters-bar { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px 10px; padding: 10px 12px; background: rgba(7,10,19,0.96); border-bottom: 1px solid rgba(255,255,255,0.08); position: sticky; top: 106px; z-index: 25; width: 100%; box-sizing: border-box; background: #070a13; transform: translateZ(0); }
@media (min-width: 680px) {
  .kop-filters-bar { grid-template-columns: repeat(4, 1fr); gap: 12px; padding: 12px 18px; top: 110px; }
}
.kop-filter-chip { width: 100%; height: 48px; padding: 0 14px; border-radius: 14px; background: #111827; border: 1.5px solid rgba(255,255,255,0.12); color: #f8fafc; font-size: 0.95rem; font-weight: 700; display: inline-flex; align-items: center; justify-content: space-between; gap: 6px; cursor: pointer; transition: transform 0.06s ease; user-select: none; touch-action: manipulation; font-family: inherit; box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
.kop-filter-chip:active { transform: scale(0.97); background: #182238; }
.kop-filter-chip.active { background: rgba(225,29,72,0.2); border-color: #f43f5e; color: #fecdd3; box-shadow: 0 0 14px rgba(244,63,94,0.3); }
.kop-filter-chip span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.94rem; font-weight: 700; letter-spacing: 0.2px; }
.kop-filter-arrow { width: 18px; height: 18px; flex-shrink: 0; opacity: 0.75; fill: currentColor; }
.kop-filter-chip.active .kop-filter-arrow { opacity: 1; color: #fecdd3; }
.kop-catalog-container { padding: 14px 10px 60px; flex: 1; }
.kop-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; contain: layout style; }
@media (min-width: 640px) { .kop-grid { grid-template-columns: repeat(4, 1fr); gap: 14px; } }
@media (min-width: 1024px) { .kop-grid { grid-template-columns: repeat(6, 1fr); gap: 16px; } }
.kop-card { position: relative; border-radius: 12px; overflow: hidden; background: #111726; aspect-ratio: 2/3; cursor: pointer; transition: transform 0.06s ease; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; contain: layout paint; touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
.kop-card-btn-info { position: absolute; bottom: 8px; right: 8px; width: 28px; height: 28px; border-radius: 50%; background: rgba(15,23,42,0.85); backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px); border: 1px solid rgba(255,255,255,0.25); color: #38bdf8; display: flex; align-items: center; justify-content: center; font-size: 0.8rem; font-weight: 800; z-index: 5; cursor: pointer; box-shadow: 0 2px 8px rgba(0,0,0,0.5); transition: transform 0.15s ease, background 0.15s ease; }
.kop-card-btn-info:active { transform: scale(0.9); background: #0284c7; color: #fff; }
.kop-card:active { transform: scale(0.96) translateZ(0); }
.kop-card img { width: 100%; height: 100%; object-fit: cover; display: block; background: #182238; image-rendering: auto; pointer-events: none; -webkit-user-drag: none; user-select: none; -webkit-touch-callout: none; }
.kop-card-tag { position: absolute; top: 6px; left: 6px; padding: 3px 6px; border-radius: 6px; font-size: 0.62rem; font-weight: 800; letter-spacing: 0.3px; background: rgba(15,23,42,0.85); color: #f1f5f9; background: rgba(11,15,25,0.92); border: 1px solid rgba(255,255,255,0.18); z-index: 2; pointer-events: none; }
.kop-card-badge { position: absolute; top: 6px; right: 6px; padding: 2.5px 6px; border-radius: 6px; font-size: 0.64rem; font-weight: 700; background: rgba(0,0,0,0.8); color: #fbbf24; background: rgba(11,15,25,0.92); display: flex; align-items: center; gap: 3px; border: 0.5px solid rgba(251,191,36,0.35); z-index: 2; pointer-events: none; }
.kop-card-overlay { position: absolute; inset: auto 0 0 0; background: linear-gradient(180deg, transparent 0%, rgba(0,0,0,0.85) 60%, rgba(0,0,0,0.96) 100%); padding: 18px 7px 7px; display: flex; flex-direction: column; justify-content: flex-end; pointer-events: none; }
.kop-card-title { font-size: 0.78rem; font-weight: 700; color: #f8fafc; line-height: 1.25; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; text-shadow: 0 1px 4px rgba(0,0,0,0.8); }
.kop-card-meta { font-size: 0.66rem; color: #94a3b8; margin-top: 2px; }
.kop-infinite-loading { text-align: center; padding: 20px 10px 40px; color: #94a3b8; font-size: 0.88rem; font-weight: 500; }
.kop-sheet-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.75); z-index: 10050; display: flex; align-items: flex-end; opacity: 0; pointer-events: none; transition: opacity 0.08s ease; }
.kop-sheet-backdrop.open { opacity: 1; pointer-events: auto; }
.kop-sheet-panel { width: 100%; max-height: 80vh; background: #0e1424; border-top: 1.5px solid rgba(255,255,255,0.12); border-radius: 24px 24px 0 0; display: flex; flex-direction: column; transform: translateY(100%); will-change: transform; contain: content; transition: transform 0.11s cubic-bezier(0.2, 0, 0, 1); }
.kop-sheet-backdrop.open .kop-sheet-panel { transform: translateY(0); }
.kop-sheet-handle-bar { width: 44px; height: 5px; border-radius: 3px; background: rgba(255,255,255,0.3); margin: 12px auto 4px; }
.kop-sheet-header { padding: 14px 20px 16px; border-bottom: 1px solid rgba(255,255,255,0.08); font-family: 'Outfit', sans-serif; font-size: 1.15rem; font-weight: 700; color: #f8fafc; display: flex; align-items: center; justify-content: space-between; }
.kop-sheet-list { overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior: contain; max-height: 65vh; padding: 6px 0 34px; scrollbar-width: thin; scrollbar-color: rgba(230,26,56,0.5) transparent; }
.kop-sheet-list::-webkit-scrollbar { width: 5px; }
.kop-sheet-list::-webkit-scrollbar-thumb { background: rgba(230,26,56,0.4); border-radius: 4px; }
.kop-sheet-item { display: flex; align-items: center; justify-content: space-between; padding: 16px 20px; font-size: 1.05rem; font-weight: 600; color: #cbd5e1; cursor: pointer; border-bottom: 1px solid rgba(255,255,255,0.04); user-select: none; min-height: 52px; touch-action: manipulation; }
.kop-sheet-item:active { background: rgba(255,255,255,0.08); }
.kop-sheet-item.selected { color: #f43f5e; font-weight: 800; background: rgba(244,63,94,0.12); }
.kop-sheet-check { color: #f43f5e; font-weight: bold; font-size: 1.25rem; }
.kop-preview-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.88); backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px); z-index: 10100; display: flex; align-items: center; justify-content: center; padding: 14px; opacity: 0; pointer-events: none; transition: opacity 0.22s ease; }
.kop-preview-backdrop.open { opacity: 1; pointer-events: auto; }
.kop-preview-dialog { width: 100%; max-width: 500px; max-height: 88vh; background: #0c1220; border: 1.5px solid rgba(230,26,56,0.35); border-radius: 20px; box-shadow: 0 0 50px rgba(230,26,56,0.25); display: flex; flex-direction: column; overflow: hidden; transform: scale(0.93) translateY(12px); transition: transform 0.25s cubic-bezier(0.16, 1, 0.3, 1); }
.kop-preview-backdrop.open .kop-preview-dialog { transform: scale(1) translateY(0); }
.kop-preview-video-container { width: 100%; aspect-ratio: 16/9; background: #000; position: relative; }
.kop-preview-video-container iframe { width: 100%; height: 100%; border: none; }
.kop-preview-body { padding: 16px; overflow-y: auto; -webkit-overflow-scrolling: touch; display: flex; flex-direction: column; gap: 10px; }
.kop-preview-title { font-family: 'Outfit', sans-serif; font-size: 1.25rem; font-weight: 800; color: #f8fafc; line-height: 1.3; }
.kop-preview-meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.kop-preview-badge { padding: 3px 8px; border-radius: 6px; font-size: 0.72rem; font-weight: 700; background: rgba(255,255,255,0.08); color: #cbd5e1; }
.kop-preview-synopsis { font-size: 0.85rem; color: #94a3b8; line-height: 1.55; margin-top: 4px; }
.kop-preview-actions { display: flex; gap: 8px; margin-top: 12px; }
.kop-preview-btn-search { flex: 1; padding: 12px; border-radius: 12px; background: #e61a38; border: none; color: #fff; font-weight: 700; font-size: 0.88rem; cursor: pointer; display: flex; align-items: center; justify-content: center; gap: 6px; box-shadow: 0 4px 18px rgba(230,26,56,0.4); }
.kop-preview-btn-search:hover { background: #ff2a4b; }
.kop-preview-btn-close { padding: 12px 18px; border-radius: 12px; background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.12); color: #cbd5e1; font-weight: 600; font-size: 0.88rem; cursor: pointer; }
.search-bar { display: flex; gap: 8px; margin-bottom: 16px; position: relative; }
.search-wrapper { position: relative; flex: 1; display: flex; align-items: center; }
.search-wrapper input.search-inp { width: 100%; padding: 12px 38px 12px 14px; border-radius: 10px; border: 1px solid #1f293d; background: #131b2e; color: #fff; font-size: 0.95rem; outline: none; transition: border-color 0.2s; }
.search-wrapper input.search-inp:focus { border-color: #10b981; }
.search-clear-btn { position: absolute; right: 10px; background: none; border: none; color: #9ca3af; font-size: 1.1rem; cursor: pointer; display: none; line-height: 1; padding: 4px; border-radius: 50%; }
.search-clear-btn:hover { color: #fff; background: rgba(255,255,255,0.1); }
button.s { padding: 12px 20px; border-radius: 10px; border: none; background: #10b981; color: #000; font-weight: bold; font-size: 0.95rem; cursor: pointer; flex-shrink: 0; }
.gemini-btn { display: flex; align-items: center; justify-content: center; gap: 6px; padding: 0 14px; border-radius: 10px; background: linear-gradient(135deg, rgba(30,27,75,0.95), rgba(49,46,129,0.9)); border: 1.5px solid rgba(139,92,246,0.55); color: #e0e7ff; cursor: pointer; flex-shrink: 0; transition: all 0.2s ease; box-shadow: 0 0 14px rgba(99,102,241,0.25); }
.gemini-btn:hover { background: linear-gradient(135deg, rgba(49,46,129,0.95), rgba(88,28,135,0.95)); border-color: #c084fc; box-shadow: 0 0 20px rgba(192,132,252,0.45); transform: translateY(-1px); }
.gemini-icon { width: 20px; height: 20px; flex-shrink: 0; }
.gemini-btn-text { font-weight: 700; font-size: 0.82rem; background: linear-gradient(90deg, #38bdf8, #818cf8, #c084fc); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
@media (max-width: 480px) { .gemini-btn { padding: 0 12px; } .gemini-btn-text { display: none; } }
.gemini-modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.8); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); z-index: 9999; display: flex; align-items: center; justify-content: center; padding: 12px; }
.gemini-modal-card { width: 100%; max-width: 600px; max-height: 90vh; background: #0d121f; border: 1px solid rgba(139,92,246,0.45); border-radius: 16px; box-shadow: 0 0 45px rgba(99,102,241,0.3); display: flex; flex-direction: column; overflow: hidden; position: relative; }
.gemini-modal-top-accent { height: 4px; width: 100%; background: linear-gradient(90deg, #38bdf8, #818cf8, #c084fc); }
.gemini-modal-header { padding: 14px 16px; border-bottom: 1px solid #1e293b; display: flex; align-items: center; justify-content: space-between; background: linear-gradient(180deg, rgba(30,27,75,0.35), transparent); }
.gemini-modal-title-box { display: flex; align-items: center; gap: 10px; }
.gemini-modal-badge { width: 36px; height: 36px; border-radius: 10px; background: linear-gradient(135deg, #1e1b4b, #312e81); border: 1px solid rgba(129,140,248,0.4); display: flex; align-items: center; justify-content: center; box-shadow: 0 0 12px rgba(129,140,248,0.3); flex-shrink: 0; }
.gemini-modal-h2 { font-size: 1.05rem; font-weight: bold; background: linear-gradient(90deg, #bae6fd, #e0e7ff, #f5d0fe); -webkit-background-clip: text; -webkit-text-fill-color: transparent; margin: 0; }
.gemini-modal-sub { font-size: 0.75rem; color: #94a3b8; margin-top: 2px; }
.gemini-modal-close { background: none; border: none; color: #94a3b8; font-size: 1.2rem; cursor: pointer; padding: 4px 8px; border-radius: 6px; }
.gemini-modal-close:hover { color: #fff; background: rgba(255,255,255,0.1); }
.gemini-modal-tabs { display: flex; border-bottom: 1px solid #1e293b; background: #090d18; padding: 4px 10px 0 10px; gap: 4px; }
.gemini-tab-btn { background: none; border: none; border-bottom: 2px solid transparent; color: #94a3b8; padding: 8px 12px; font-size: 0.8rem; font-weight: 600; cursor: pointer; display: flex; align-items: center; gap: 6px; }
.gemini-tab-btn.active { color: #38bdf8; border-bottom-color: #818cf8; background: rgba(30,27,75,0.3); border-top-left-radius: 8px; border-top-right-radius: 8px; }
.gemini-modal-body { padding: 14px; overflow-y: auto; flex: 1; display: flex; flex-direction: column; gap: 12px; }
.gemini-recom-card { background: #111827; border: 1px solid #1f293d; border-radius: 12px; padding: 12px; transition: border-color 0.2s; }
.gemini-recom-card:hover { border-color: rgba(139,92,246,0.6); }
.gemini-recom-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; }
.gemini-recom-title { font-weight: bold; font-size: 0.88rem; color: #fff; }
.gemini-recom-match { font-size: 0.68rem; font-weight: bold; background: rgba(16,185,129,0.2); color: #34d399; padding: 2px 6px; border-radius: 4px; border: 1px solid rgba(16,185,129,0.3); }
.gemini-recom-search-btn { background: rgba(79,70,229,0.3); border: 1px solid rgba(129,140,248,0.5); color: #c7d2fe; border-radius: 6px; padding: 4px 10px; font-size: 0.72rem; font-weight: 600; cursor: pointer; display: flex; align-items: center; gap: 4px; }
.gemini-recom-search-btn:hover { background: #4f46e5; color: #fff; }
.gemini-recom-reason { font-size: 0.76rem; color: #cbd5e1; line-height: 1.4; background: rgba(0,0,0,0.3); padding: 8px 10px; border-radius: 8px; border: 1px solid #172033; }
.gemini-info-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.gemini-info-item { background: #111827; border: 1px solid #1f293d; border-radius: 10px; padding: 10px; }
.gemini-info-label { font-size: 0.7rem; color: #94a3b8; text-transform: uppercase; font-weight: bold; letter-spacing: 0.5px; }
.gemini-info-val { font-size: 0.86rem; color: #fff; font-weight: bold; margin-top: 3px; }
.gemini-chat-box { height: 210px; overflow-y: auto; background: #060913; border: 1px solid #1f293d; border-radius: 10px; padding: 10px; display: flex; flex-direction: column; gap: 8px; font-size: 0.78rem; }
.gemini-msg-user { align-self: flex-end; background: #4f46e5; color: #fff; padding: 8px 12px; border-radius: 10px; border-top-right-radius: 2px; max-width: 85%; }
.gemini-msg-ai { align-self: flex-start; background: #131b2e; color: #e2e8f0; padding: 8px 12px; border-radius: 10px; border-top-left-radius: 2px; border: 1px solid #22314d; max-width: 90%; line-height: 1.45; white-space: pre-line; }
.gemini-quick-chips { display: flex; flex-wrap: wrap; gap: 5px; }
.gemini-chip { background: #161f33; border: 1px solid #233352; color: #cbd5e1; padding: 4px 8px; border-radius: 6px; font-size: 0.7rem; cursor: pointer; }
.gemini-chip:hover { background: #233352; color: #38bdf8; }
.gemini-input-row { display: flex; gap: 6px; margin-top: 6px; }
.gemini-input-row input { flex: 1; background: #111827; border: 1px solid #1f293d; border-radius: 8px; padding: 8px 12px; color: #fff; font-size: 0.8rem; outline: none; }
.gemini-input-row input:focus { border-color: #818cf8; }
.gemini-input-row button { background: linear-gradient(90deg, #38bdf8, #6366f1); border: none; border-radius: 8px; color: #fff; font-weight: bold; padding: 0 14px; font-size: 0.8rem; cursor: pointer; }
.suggest-box { position: absolute; top: calc(100% + 4px); left: 0; right: 0; background: #111827; border: 1px solid #263554; border-radius: 10px; box-shadow: 0 12px 30px rgba(0,0,0,0.8); z-index: 1000; overflow: hidden; display: none; }
.suggest-item { display: flex; align-items: center; gap: 10px; padding: 8px 10px; cursor: pointer; border-bottom: 1px solid #1c273d; transition: background 0.15s; }
.suggest-item:last-child { border-bottom: none; }
.suggest-item:hover, .suggest-item.active { background: #1a263d; border-left: 3px solid #10b981; }
.suggest-poster { width: 32px; height: 46px; object-fit: cover; border-radius: 4px; background: #1f293d; flex-shrink: 0; }
.suggest-info { flex: 1; min-width: 0; }
.suggest-title { font-weight: bold; font-size: 0.86rem; color: #fff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.suggest-meta { font-size: 0.72rem; color: #9ca3af; margin-top: 2px; display: flex; gap: 6px; align-items: center; }
.suggest-badge { background: #1f293d; padding: 1px 5px; border-radius: 3px; font-size: 0.68rem; color: #cbd5e1; }
.suggest-type-movie { background: rgba(16,185,129,0.2); color: #34d399; }
.suggest-type-tv { background: rgba(59,130,246,0.2); color: #60a5fa; }
.suggest-type-actor { background: rgba(168,85,247,0.22); color: #d8b4fe; border: 1px solid rgba(168,85,247,0.4); }
.suggest-fill-btn { background: #1e293b; color: #34d399; border: 1px solid #2a3a54; border-radius: 6px; padding: 4px 8px; font-size: 0.7rem; font-weight: bold; cursor: pointer; flex-shrink: 0; }
.suggest-fill-btn:hover { background: #2a3a54; }
.suggest-hint { font-size: 0.68rem; color: #6b7280; padding: 4px 10px; background: #0c121e; text-align: right; }

.movie-hero { display: flex; gap: 12px; max-width: 100%; overflow: hidden; background: #131b2e; border: 1px solid #243049; border-radius: 12px; padding: 12px; margin-bottom: 16px; }
.movie-hero img { width: 80px; height: 120px; object-fit: cover; border-radius: 8px; flex-shrink: 0; background: #1f293d; }
.hero-info { display: flex; flex-direction: column; justify-content: center; flex: 1; min-width: 0; max-width: 100%; overflow: hidden; }
.hero-title { font-size: 1.15rem; font-weight: bold; color: #fff; margin-bottom: 3px; }
.hero-orig { font-size: 0.8rem; color: #9ca3af; margin-bottom: 4px; }
.hero-year { display: inline-block; background: #2563eb; color: #fff; padding: 2px 7px; border-radius: 5px; font-size: 0.75rem; font-weight: bold; width: fit-content; margin-bottom: 5px; }
.hero-desc { font-size: 0.75rem; color: #d1d5db; line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }

.section-title { font-size: 1rem; font-weight: bold; margin: 16px 0 10px 0; color: #60a5fa; }
.grid-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 16px; }
.ext-form { margin: 0; padding: 0; flex: 1; min-width: 0; }
.ext-btn-card { width: 100%; min-height: 82px; background: #151e33; border: 1px solid #263554; border-radius: 9px; padding: 9px; text-align: left; color: inherit; display: flex; flex-direction: column; justify-content: space-between; text-decoration: none; }
.ext-site { font-weight: bold; font-size: 0.88rem; color: #38bdf8; margin-bottom: 2px; }
.ext-query { font-size: 0.72rem; color: #9ca3af; margin-bottom: 6px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

.portal-badges-row { display: flex; align-items: center; gap: 4px; width: 100%; flex-wrap: nowrap; }

.ext-badge { flex: 1; min-width: 0; text-align: center; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; background: #10b981; color: #000; font-size: 0.68rem; padding: 6px 2px; border-radius: 5px; font-weight: bold; border: none; cursor: pointer; text-decoration: none; display: block; }
.ext-badge:active { background: #059669; }

.ext-badge-multi { flex: 1; min-width: 0; text-align: center; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; background: #f59e0b; color: #000; font-size: 0.68rem; padding: 6px 2px; border-radius: 5px; font-weight: bold; border: none; cursor: pointer; text-decoration: none; display: block; }
.ext-badge-multi:active { background: #d97706; }

.filter-container { display: flex; gap: 8px; margin: 10px 0 14px 0; }
.filter-btn { background: #1e293b; border: 1px solid #334155; color: #cbd5e1; padding: 7px 14px; border-radius: 18px; font-size: 0.8rem; font-weight: bold; cursor: pointer; }
.filter-btn.active { background: #10b981; color: #000; border-color: #10b981; }
.filter-btn.multi { border-color: #f59e0b; color: #fbbf24; }
.filter-btn.multi.active { background: #f59e0b; color: #000; }

.torrent-card { background: #131b2e; border: 1px solid #222e47; border-radius: 10px; padding: 12px; margin-bottom: 12px; }
.torrent-card.highlight-multi { border: 1px solid #f59e0b; background: #162035; }
.torrent-title { font-weight: bold; color: #93c5fd; font-size: 0.88rem; margin-bottom: 6px; word-break: break-all; }
.badge { background: #1f293d; padding: 3px 6px; border-radius: 4px; font-size: 0.7rem; color: #d1d5db; }
.badge-source { background: #10b981; color: #000; font-weight: bold; }
.badge-multi { background: #f59e0b; color: #000; font-weight: bold; }

.actions-row { display: flex; align-items: center; gap: 6px; margin-top: 8px; flex-wrap: wrap; }
.btn-open { display: inline-block; background: #059669; color: #fff; padding: 8px 12px; border-radius: 7px; text-decoration: none; font-weight: bold; font-size: 0.82rem; cursor: pointer; border: none; }

.btn-sub-toggle { display: inline-flex; align-items: center; gap: 4px; background: #1d4ed8; color: #fff; padding: 8px 12px; border-radius: 7px; font-weight: bold; font-size: 0.82rem; cursor: pointer; border: 1px solid #3b82f6; }
.btn-sub-toggle:active { background: #2563eb; }

.btn-subdivx { display: inline-flex; align-items: center; gap: 4px; background: #f59e0b; color: #000; padding: 8px 12px; border-radius: 7px; font-weight: bold; font-size: 0.82rem; text-decoration: none; cursor: pointer; border: none; }
.btn-subdivx:active { background: #d97706; }

.sub-vertical-menu { display: none; margin-top: 10px; background: #0b111e; border: 1px solid #2b3954; border-radius: 8px; padding: 10px; max-height: 250px; overflow-y: auto; overflow-x: hidden; }
.sub-item-card { background: #141c2c; border: 1px solid #222e47; border-radius: 6px; padding: 9px; margin-bottom: 7px; }
.sub-item-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 5px; }
.sub-item-uploader { background: #f59e0b; color: #000; font-size: 0.7rem; font-weight: bold; padding: 2px 6px; border-radius: 4px; }
.sub-item-version { font-size: 0.76rem; color: #cbd5e1; line-height: 1.3; margin-bottom: 7px; word-break: break-word; }
.sub-dl-btn { display: inline-block; background: #10b981; color: #000; padding: 5px 10px; border-radius: 5px; font-weight: bold; font-size: 0.7rem; text-decoration: none; }

.tabs-nav { display: flex; gap: 8px; margin: 20px 0 14px 0; border-bottom: 2px solid #1e293b; padding-bottom: 2px; }
.tab-nav-btn { background: transparent; border: none; color: #94a3b8; font-size: 0.92rem; font-weight: bold; padding: 9px 15px; cursor: pointer; border-radius: 8px 8px 0 0; display: inline-flex; align-items: center; gap: 6px; transition: all 0.2s; border-bottom: 3px solid transparent; margin-bottom: -4px; }
.tab-nav-btn:hover { color: #f1f5f9; }
.tab-nav-btn.active-dmm { color: #c084fc; border-bottom: 3px solid #a855f7; }
.tab-nav-btn.active-direct { color: #34d399; border-bottom: 3px solid #10b981; }
.tab-count { font-size: 0.72rem; background: #1e293b; color: #cbd5e1; padding: 2px 7px; border-radius: 10px; }
.tab-nav-btn.active-dmm .tab-count { background: rgba(168,85,247,0.25); color: #d8b4fe; }
.tab-nav-btn.active-direct .tab-count { background: rgba(16,185,129,0.25); color: #6ee7b7; }
.tab-nav-btn.active-nyaa { color: #f472b6; border-bottom: 3px solid #ec4899; }
.tab-nav-btn.active-nyaa .tab-count { background: rgba(236,72,153,0.25); color: #fbcfe8; }

#toast { display:none; position:fixed; bottom:20px; left:50%; transform:translateX(-50%); background:#10b981; color:#000; font-weight:bold; padding:8px 15px; border-radius:8px; box-shadow:0 4px 12px rgba(0,0,0,0.5); z-index:999; font-size:0.8rem; }


/* === KOP GLASSMORPHISM THEME: AURORA IMPERIAL GOLD === */
html, body {
  background: #080705 !important;
  color: #fafaf9 !important;
}
body::before {
  content: "";
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: -1;
  background:
    radial-gradient(circle at 18% 12%, rgba(180, 138, 62, 0.30), transparent 44%),
    radial-gradient(circle at 84% 26%, rgba(120, 53, 15, 0.38), transparent 50%),
    radial-gradient(circle at 50% 88%, rgba(202, 138, 4, 0.16), transparent 52%);
}

/* 1. Las 6 tarjetas superiores de portales iguales a las de torrents */
.grid-cards > div, .card, .portal-card {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(20, 16, 10, 0.96)) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 10px 26px -8px rgba(0, 0, 0, 0.8) !important;
  contain: layout paint;
}

/* Título azul claro y subtítulo de las 6 tarjetas superiores igual que las de torrents */
.grid-cards > div h3, .grid-cards > div h4, .grid-cards > div .card-title, .grid-cards > div > div:first-child {
  color: #93c5fd !important;
  font-weight: 700 !important;
}
.grid-cards > div p, .grid-cards > div small {
  color: #9ca3af !important;
}

/* Los 2 botones dentro de cada tarjeta de portal iguales al botón Copiar Magnet */
.grid-cards a, .grid-cards button, .card a, .card button {
  background: rgba(69, 26, 3, 0.65) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.16) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 2. Tarjetas de Torrents optimizadas para Scroll a 60/120 FPS (0 Lag) */
.torrent-card {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(20, 16, 10, 0.96)) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 10px 26px -8px rgba(0, 0, 0, 0.8) !important;
  contain: layout paint;
}
.actions-row > button:first-child, .btn-play {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.78), rgba(161, 98, 7, 0.78)) !important;
  color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.55) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.3) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.actions-row .btn-open, .btn-open {
  background: rgba(255, 255, 255, 0.08) !important;
  color: #f5f5f4 !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 11px !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.actions-row .btn-copy-magnet, .btn-copy-magnet {
  background: rgba(69, 26, 3, 0.65) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.16) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.modal-box, #stream-modal > div {
  background: rgba(20, 16, 10, 0.92) !important;
  backdrop-filter: blur(20px) !important;
  -webkit-backdrop-filter: blur(20px) !important;
  border: 1px solid rgba(253, 230, 138, 0.26) !important;
  border-radius: 24px !important;
}
/* === END KOP GLASSMORPHISM THEME === */





/* === KOP LOGO & JARVIS THEME === */
/* 1. Quitar cualquier marco/recuadro dorado exterior que rodee toda la página */
html, body, .container, main, #app {
  border: none !important;
  outline: none !important;
  box-shadow: none !important;
}
.container, main {
  background: transparent !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 2. Logo THE KOP CINEMA siempre en 1 sola línea horizontal y en paleta Imperial Gold */
.kop-logo-inline {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: baseline !important;
  justify-content: center !important;
  gap: 7px !important;
  white-space: nowrap !important;
  flex-wrap: nowrap !important;
  max-width: 100% !important;
}
.kop-t1 {
  font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important;
  font-size: clamp(1.08rem, 4.2vw, 1.65rem) !important;
  letter-spacing: 0.08em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  background: linear-gradient(180deg, #fef3c7 0%, #fbbf24 55%, #b45309 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  text-shadow: none !important;
  filter: drop-shadow(0 2px 8px rgba(251, 191, 36, 0.28)) !important;
}
.kop-t2 {
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-style: normal !important;
  font-size: clamp(0.72rem, 2.7vw, 0.98rem) !important;
  letter-spacing: 0.22em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  background: none !important;
  text-shadow: none !important;
  margin-left: 0 !important;
}

/* 3. Tarjetas unificadas con Cristal Esmerilado Real (Blur profundo) y Cero Azules */
.kop-gold-card {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.68), rgba(18, 14, 9, 0.78)) !important;
  backdrop-filter: blur(26px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(26px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 12px 28px -8px rgba(0, 0, 0, 0.82) !important;
}

/* 4. Botones estilo DonTorrent / Copiar Magnet */
.kop-amber-btn {
  background: rgba(69, 26, 3, 0.74) !important;
  backdrop-filter: blur(14px) !important;
  -webkit-backdrop-filter: blur(14px) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.18) !important;
  font-weight: 700 !important;
}

/* 5. Botones principales dorados (Ver / Smart Play) */
.kop-gold-btn {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.88), rgba(161, 98, 7, 0.88)) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.58) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.32) !important;
  font-weight: 700 !important;
}

/* 6. Barra de pegar magnet, pestañas y filtros unificados con Blur */
#portal-magnet-inp, input[placeholder*="magnet"], .search-box input, #search-inp {
  background: rgba(24, 19, 12, 0.72) !important;
  backdrop-filter: blur(20px) !important;
  -webkit-backdrop-filter: blur(20px) !important;
  border: 1px solid rgba(253, 230, 138, 0.25) !important;
  color: #fffbeb !important;
  border-radius: 12px !important;
}
.tabs-nav {
  background: rgba(24, 19, 12, 0.72) !important;
  backdrop-filter: blur(24px) saturate(160%) !important;
  -webkit-backdrop-filter: blur(24px) saturate(160%) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 16px !important;
}
.tab-btn {
  color: #d6d3d1 !important;
  border-radius: 12px !important;
}
.tab-btn.active {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.45), rgba(120, 53, 15, 0.55)) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  color: #fde68a !important;
}
.filter-btn {
  background: rgba(26, 21, 14, 0.72) !important;
  backdrop-filter: blur(16px) !important;
  -webkit-backdrop-filter: blur(16px) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  color: #e7e5e4 !important;
  border-radius: 12px !important;
}
.filter-btn.active {
  background: rgba(69, 26, 3, 0.85) !important;
  border-color: rgba(252, 211, 77, 0.55) !important;
  color: #fde68a !important;
}

/* 7. Fondo detrás de la ventana abierta de J.A.R.V.I.S. con desenfoque (Blur) real y sin borde dorado */
.kop-jarvis-backdrop {
  background: rgba(6, 5, 3, 0.56) !important;
  backdrop-filter: blur(22px) saturate(150%) !important;
  -webkit-backdrop-filter: blur(22px) saturate(150%) !important;
  border: none !important;
  outline: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
}

/* 8. Ventana principal abierta de J.A.R.V.I.S. y sus tarjetas internas */
.kop-jarvis-dialog {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.84), rgba(16, 12, 8, 0.90)) !important;
  backdrop-filter: blur(28px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(28px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  border-radius: 22px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.25), 0 25px 65px rgba(0, 0, 0, 0.92) !important;
}
.kop-jarvis-inner-card {
  background: linear-gradient(180deg, rgba(38, 30, 20, 0.76), rgba(22, 17, 11, 0.84)) !important;
  backdrop-filter: blur(18px) !important;
  -webkit-backdrop-filter: blur(18px) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  border-radius: 14px !important;
}
.kop-jarvis-reason-box {
  background: rgba(14, 11, 7, 0.78) !important;
  border: 1px solid rgba(253, 230, 138, 0.14) !important;
  border-radius: 10px !important;
  color: #e7e5e4 !important;
}

/* Títulos unificados en oro champagne (cero azules antiguos) */
.portal-title, .torrent-title, .card-title, h1, h2, h3 {
  color: #fde68a !important;
}
/* === END KOP LOGO & JARVIS THEME === */





/* === ESTILO EXACTO BOTON J.A.R.V.I.S AI === */
#gemini-btn,
button#gemini-btn.gemini-btn,
button#gemini-btn.kop-gold-card {
  background: linear-gradient(180deg, #1b150d 0%, #110d08 100%) !important;
  border: 1.5px solid rgba(175, 145, 78, 0.42) !important;
  border-radius: 16px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.16), 0 6px 18px rgba(0, 0, 0, 0.75) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
#gemini-btn .gemini-btn-text {
  background: linear-gradient(90deg, #f5b82e 0%, #d8a84e 22%, #a8a3b5 48%, #8b8df2 74%, #b37cf8 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  font-weight: 700 !important;
}
/* === FIN BOTON J.A.R.V.I.S AI === */


/* === MENUS DE CATEGORIAS Y CAJON DE ACTORES EN IMPERIAL GOLD === */
.kop-filter-chip {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.92), rgba(20, 16, 10, 0.96)) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  color: #f5f5f4 !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.14) !important;
}
.kop-filter-chip.active {
  background: rgba(69, 26, 3, 0.78) !important;
  border-color: rgba(252, 211, 77, 0.55) !important;
  color: #fde68a !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.22), 0 4px 14px rgba(180, 83, 9, 0.28) !important;
}
.kop-filter-chip.active .kop-filter-arrow {
  color: #fbbf24 !important;
}

/* Panel desplegable inferior (Tipo de Contenido, Categorías, Plataformas) */
.kop-sheet-backdrop {
  background: rgba(6, 5, 3, 0.76) !important;
  backdrop-filter: blur(8px) !important;
  -webkit-backdrop-filter: blur(8px) !important;
}
.kop-sheet-panel {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.97), rgba(14, 11, 7, 0.99)) !important;
  border-top: 1.5px solid rgba(252, 211, 77, 0.38) !important;
  box-shadow: 0 -12px 40px rgba(0, 0, 0, 0.9), inset 0 1px 1px rgba(253, 230, 138, 0.22) !important;
}
.kop-sheet-handle-bar {
  background: rgba(253, 230, 138, 0.35) !important;
}
.kop-sheet-header {
  border-bottom: 1px solid rgba(253, 230, 138, 0.16) !important;
  color: #fde68a !important;
}
.kop-sheet-list {
  scrollbar-color: rgba(251, 191, 36, 0.45) transparent !important;
}
.kop-sheet-item {
  color: #e7e5e4 !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.07) !important;
  transition: background 0.15s ease !important;
}
.kop-sheet-item:active {
  background: rgba(253, 230, 138, 0.10) !important;
}
.kop-sheet-item.selected {
  color: #fde68a !important;
  background: linear-gradient(90deg, rgba(180, 83, 9, 0.30), rgba(69, 26, 3, 0.45)) !important;
  border-left: 3.5px solid #fbbf24 !important;
}
.kop-sheet-check {
  color: #fbbf24 !important;
}

/* Cajón desplegable de Actores y Sagas en la vista de Torrents (#hc-box) */
#hc-box.sub-vertical-menu {
  margin: 8px 0 18px 0 !important;
  padding: 14px !important;
  max-height: 300px !important;
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(18, 14, 9, 0.97)) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.2), 0 10px 26px -8px rgba(0, 0, 0, 0.85) !important;
}
#hc-box .hc-grid {
  display: grid !important;
  grid-template-columns: repeat(2, 1fr) !important;
  gap: 10px 12px !important;
}
#hc-box .hc-item {
  display: flex !important;
  align-items: center !important;
  gap: 10px !important;
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  border-radius: 12px !important;
  padding: 8px 10px !important;
  color: #f5f5f4 !important;
  font-size: 0.80rem !important;
  text-decoration: none !important;
  transition: transform 0.12s ease, background 0.15s ease !important;
}
#hc-box .hc-item:active {
  background: rgba(69, 26, 3, 0.72) !important;
  border-color: rgba(252, 211, 77, 0.48) !important;
  transform: scale(0.97) !important;
}
#hc-box .hc-item img {
  width: 34px !important;
  height: 34px !important;
  border-radius: 50% !important;
  object-fit: cover !important;
  border: 1.5px solid rgba(252, 211, 77, 0.45) !important;
  flex-shrink: 0 !important;
}
#hc-box .hc-item span b {
  color: #fde68a !important;
}
#hc-box .hc-saga {
  display: block !important;
  margin-top: 10px !important;
  padding: 9px 12px !important;
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.38) !important;
  border-radius: 11px !important;
  color: #fde68a !important;
  font-size: 0.78rem !important;
  font-weight: 700 !important;
}
.sub-vertical-menu {
  background: rgba(20, 16, 10, 0.95) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 14px !important;
}
.sub-item-card {
  background: rgba(34, 28, 19, 0.9) !important;
  border: 1px solid rgba(253, 230, 138, 0.16) !important;
  border-radius: 10px !important;
}
/* === FIN MENUS Y ACTORES IMPERIAL GOLD === */


/* === PANTALLA DE CARGA VIP (POSTER EN VIVO + CHECKLIST MOTORES) === */
.kop-vip-loader {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 18px 12px 36px;
  animation: kopVipFadeIn 0.22s ease-out;
}
@keyframes kopVipFadeIn {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}
.kop-vip-hero-card {
  width: 100%;
  max-width: 420px;
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(18, 14, 9, 0.98)) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  border-radius: 22px !important;
  padding: 20px 16px 18px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 16px 38px rgba(0, 0, 0, 0.85) !important;
  position: relative;
  overflow: hidden;
}
.kop-vip-poster-wrap {
  position: relative;
  width: 118px;
  height: 174px;
  border-radius: 14px;
  margin-bottom: 14px;
  box-shadow: 0 0 32px rgba(251, 191, 36, 0.28), 0 10px 22px rgba(0, 0, 0, 0.8);
  border: 1.5px solid rgba(252, 211, 77, 0.5);
  overflow: hidden;
  background: #14100a;
  display: flex;
  align-items: center;
  justify-content: center;
}
.kop-vip-poster-wrap img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.kop-vip-poster-fallback {
  font-size: 2.8rem;
  color: #fbbf24;
}
.kop-vip-title {
  font-size: 1.18rem;
  font-weight: 800;
  color: #fde68a !important;
  line-height: 1.25;
  margin-bottom: 8px;
}
.kop-vip-badges {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.kop-vip-badge {
  background: rgba(69, 26, 3, 0.75);
  border: 1px solid rgba(252, 211, 77, 0.4);
  color: #fde68a;
  font-size: 0.74rem;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 20px;
}
.kop-vip-bar-bg {
  width: 100%;
  height: 6px;
  background: rgba(255, 255, 255, 0.08);
  border-radius: 99px;
  overflow: hidden;
  margin-bottom: 16px;
}
.kop-vip-bar-fill {
  height: 100%;
  width: 18%;
  background: linear-gradient(90deg, #b45309, #fbbf24, #fef3c7);
  border-radius: 99px;
  box-shadow: 0 0 12px rgba(251, 191, 36, 0.8);
  transition: width 0.45s cubic-bezier(0.22, 1, 0.36, 1);
}
.kop-vip-steps {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
  text-align: left;
}
.kop-vip-step {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(253, 230, 138, 0.12);
  font-size: 0.80rem;
  color: #a8a29e;
  transition: all 0.25s ease;
}
.kop-vip-step.active {
  background: rgba(69, 26, 3, 0.55);
  border-color: rgba(252, 211, 77, 0.42);
  color: #fffbeb;
  font-weight: 700;
}
.kop-vip-step.done {
  background: rgba(255, 255, 255, 0.06);
  border-color: rgba(253, 230, 138, 0.24);
  color: #fde68a;
}
.kop-step-icon {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  font-weight: 900;
  font-size: 0.85rem;
}
.kop-step-spinner {
  width: 15px;
  height: 15px;
  border: 2.2px solid rgba(251, 191, 36, 0.25);
  border-top-color: #fbbf24;
  border-radius: 50%;
  animation: kopVipSpin 0.65s linear infinite;
}
@keyframes kopVipSpin {
  to { transform: rotate(360deg); }
}
/* === FIN PANTALLA DE CARGA VIP === */


/* === FONDO UNIFORME OBSIDIANA AHUMADO CON BLUR (SIN CORTE A MITAD) === */
html {
  background: #0a0907 !important;
  min-height: 100% !important;
}
body {
  background: transparent !important;
  min-height: 100vh !important;
  position: relative !important;
}
body::before {
  content: "" !important;
  position: fixed !important;
  inset: 0 !important;
  pointer-events: none !important;
  z-index: -1 !important;
  background:
    radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.42) 0%, rgba(16, 13, 10, 0.88) 55%, #090806 100%) !important;
  backdrop-filter: blur(28px) !important;
  -webkit-backdrop-filter: blur(28px) !important;
}
#kop-search-results-view {
  min-height: calc(100vh - 24px) !important;
  display: flex;
  flex-direction: column;
}
#search-skeleton-container {
  flex: 1 !important;
  min-height: calc(100vh - 95px) !important;
  display: none;
  align-items: center !important;
  justify-content: center !important;
}
.kop-vip-loader {
  width: 100% !important;
  min-height: calc(100vh - 110px) !important;
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: center !important;
  padding: 10px 12px 28px !important;
}
.kop-vip-hero-card {
  background: linear-gradient(180deg, rgba(26, 22, 16, 0.78), rgba(14, 12, 9, 0.88)) !important;
  backdrop-filter: blur(24px) saturate(150%) !important;
  -webkit-backdrop-filter: blur(24px) saturate(150%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.18), 0 24px 60px rgba(0, 0, 0, 0.92) !important;
}
/* === FIN FONDO UNIFORME OBSIDIANA === */


/* === BOTONES DE TORRENTS RESALTADOS CON TIPOGRAFIA DEL TITULO === */
.torrent-card .actions-row {
  gap: 6px !important;
  margin-top: 8px !important;
}
.torrent-card .actions-row > button,
.torrent-card .actions-row > a,
.torrent-card .actions-row .btn-play-stream,
.torrent-card .actions-row .btn-open,
.torrent-card .actions-row .btn-copy-magnet,
.torrent-card .actions-row .btn-sub-toggle,
.torrent-card .actions-row .btn-subdivx,
.torrent-card .sub-vertical-menu .sub-dl-btn,
button[onclick*="pasteAndOpenPortalMagnet"] {
  background: linear-gradient(180deg, rgba(82, 40, 9, 0.85) 0%, rgba(46, 20, 4, 0.94) 100%) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.50) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 1px rgba(254, 243, 199, 0.28), 0 4px 12px rgba(0, 0, 0, 0.65) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  font-family: inherit !important;
  font-size: 0.82rem !important;
  font-weight: 700 !important;
  padding: 8px 12px !important;
  text-decoration: none !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  gap: 4px !important;
  cursor: pointer !important;
  transition: transform 0.12s ease, border-color 0.15s ease !important;
}
.torrent-card .actions-row > button:active,
.torrent-card .actions-row > a:active,
button[onclick*="pasteAndOpenPortalMagnet"]:active {
  background: linear-gradient(180deg, rgba(120, 58, 12, 0.95) 0%, rgba(69, 26, 3, 0.98) 100%) !important;
  border-color: #fbbf24 !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  transform: scale(0.96) !important;
}
/* === FIN BOTONES DE TORRENTS RESALTADOS === */


/* === FONDO OBSIDIANA AHUMADO EN PAGINA PRINCIPAL ATRAS DE LAS PELICULAS === */
#kop-modal,
.kop-modal-backdrop {
  background:
    radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.42) 0%, rgba(16, 13, 10, 0.88) 55%, #090806 100%),
    #0a0907 !important;
}
.kop-modal-card,
.kop-catalog-container {
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.kop-modal-header,
.kop-filters-bar {
  background: rgba(12, 10, 8, 0.80) !important;
  backdrop-filter: blur(20px) saturate(140%) !important;
  -webkit-backdrop-filter: blur(20px) saturate(140%) !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.12) !important;
}
/* === FIN FONDO PAGINA PRINCIPAL === */


/* === ESTETICA IMPERIAL GOLD PARA EL MENU DE REPRODUCTORES === */
#stream-modal {
  background: rgba(6, 5, 3, 0.76) !important;
  backdrop-filter: blur(18px) saturate(140%) !important;
  -webkit-backdrop-filter: blur(18px) saturate(140%) !important;
}
#stream-modal > div {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.96) 0%, rgba(15, 12, 8, 0.99) 100%) !important;
  border: 1.5px solid rgba(252, 211, 77, 0.38) !important;
  border-radius: 24px !important;
  padding: 22px 20px !important;
  box-shadow: inset 0 1px 1px rgba(254, 243, 199, 0.25), 0 24px 60px rgba(0, 0, 0, 0.92) !important;
}
#stream-modal h3 {
  color: #fde68a !important;
  font-size: 1.18rem !important;
  font-weight: 800 !important;
  letter-spacing: 0.02em !important;
  margin: 0 0 12px 0 !important;
}
#stream-modal-movie {
  background: rgba(255, 255, 255, 0.04) !important;
  border: 1px solid rgba(253, 230, 138, 0.18) !important;
  border-radius: 13px !important;
  padding: 10px 12px !important;
  color: #f5f5f4 !important;
  font-size: 0.83rem !important;
  line-height: 1.4 !important;
  margin: 0 0 10px 0 !important;
}
#stream-modal-status {
  min-height: 0 !important;
  margin: 0 0 10px 0 !important;
  font-weight: 600 !important;
  text-align: center !important;
}
#stream-modal-status:empty {
  display: none !important;
}

/* Botones VLC, Just, MX + Estrellas de Favorito */
#stream-modal button[onclick*="startStreamAndOpen('vlc')"],
#stream-modal button[onclick*="startStreamAndOpen('just')"],
#stream-modal button[onclick*="startStreamAndOpen('mx')"] {
  background: linear-gradient(180deg, rgba(82, 40, 9, 0.85) 0%, rgba(46, 20, 4, 0.95) 100%) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  border-radius: 12px 0 0 12px !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  font-weight: 800 !important;
  font-size: 0.86rem !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.24), 0 4px 10px rgba(0, 0, 0, 0.5) !important;
  transition: transform 0.12s ease, background 0.15s ease !important;
}
#stream-modal #fav-p-vlc,
#stream-modal #fav-p-just,
#stream-modal #fav-p-mx {
  background: rgba(28, 16, 6, 0.95) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  border-left: none !important;
  border-radius: 0 12px 12px 0 !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.14), 0 4px 10px rgba(0, 0, 0, 0.5) !important;
}

/* Selector de archivos RD dentro del modal */
#rd-files-btn {
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.40) !important;
  color: #fde68a !important;
  border-radius: 11px !important;
  padding: 9px 12px !important;
  margin-top: 10px !important;
}
#rd-files-box {
  background: rgba(14, 11, 7, 0.95) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 12px !important;
}
.rdf-it {
  background: rgba(34, 28, 19, 0.9) !important;
  border: 1px solid rgba(253, 230, 138, 0.14) !important;
  color: #f5f5f4 !important;
  border-radius: 8px !important;
}

/* Boton Reproductor Integrado (Web / Audio Dual) en Oro Imperial */
#stream-modal button[onclick*="startStreamAndOpen('web')"] {
  margin-top: 12px !important;
  padding: 12px 14px !important;
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.92) 0%, rgba(202, 138, 4, 0.88) 50%, rgba(146, 64, 14, 0.94) 100%) !important;
  border: 1.5px solid rgba(254, 243, 199, 0.60) !important;
  border-radius: 13px !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  font-weight: 800 !important;
  font-size: 0.86rem !important;
  box-shadow: inset 0 1px 1px rgba(255, 255, 255, 0.35), 0 6px 18px rgba(180, 83, 9, 0.35) !important;
}

/* Boton Cerrar */
#stream-modal button[onclick*="closeStreamModal"] {
  margin-top: 10px !important;
  padding: 10px !important;
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 12px !important;
  color: #e7e5e4 !important;
  -webkit-text-fill-color: #e7e5e4 !important;
  font-weight: 700 !important;
}

/* Controles del Reproductor Web Integrado (#kop-tv-modal) en Imperial Gold */
.wp-top, .wp-controls {
  background: rgba(14, 11, 7, 0.96) !important;
  border-color: rgba(253, 230, 138, 0.20) !important;
}
.wp-title {
  color: #fde68a !important;
}
.wp-btn {
  background: linear-gradient(180deg, rgba(56, 30, 9, 0.85), rgba(30, 16, 5, 0.95)) !important;
  border: 1px solid rgba(252, 211, 77, 0.40) !important;
  color: #fde68a !important;
  border-radius: 10px !important;
}
#kop-tv-slider {
  accent-color: #fbbf24 !important;
}
#kop-tv-cur-lbl {
  color: #fbbf24 !important;
}
/* === FIN ESTETICA MENU DE REPRODUCTORES === */


/* === CAMINO 1: FORMATO DE PANTALLA, MINI-REPRODUCTOR Y SUBTITULOS PRO === */
#kop-sub-overlay {
  position: absolute;
  left: 6%;
  right: 6%;
  bottom: 9%;
  text-align: center;
  pointer-events: none;
  z-index: 25;
  font-family: 'Plus Jakarta Sans', 'Outfit', sans-serif;
  font-weight: 800;
  font-size: 1.15rem;
  line-height: 1.35;
  color: #fde047;
  text-shadow: 0 2px 4px rgba(0,0,0,0.95), 0 0 8px rgba(0,0,0,0.9), -1px -1px 0 #000, 1px -1px 0 #000, -1px 1px 0 #000, 1px 1px 0 #000;
}
#kop-sub-overlay span {
  background: rgba(8, 7, 5, 0.65);
  padding: 2px 8px;
  border-radius: 6px;
}
#kop-sub-tools {
  display: none;
  gap: 5px;
  justify-content: center;
  flex-wrap: wrap;
  padding: 6px 8px;
  background: rgba(24, 19, 12, 0.94);
  border: 1px solid rgba(253, 230, 138, 0.25);
  border-radius: 10px;
}
#kop-sub-tools.open {
  display: flex;
}
#kop-tv-modal.kop-mini-mode {
  inset: auto 12px 16px auto !important;
  width: 245px !important;
  height: 142px !important;
  border-radius: 16px !important;
  border: 1.5px solid rgba(252, 211, 77, 0.65) !important;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.92), 0 0 18px rgba(180, 83, 9, 0.35) !important;
  overflow: hidden !important;
  background: #000 !important;
  backdrop-filter: none !important;
}
#kop-tv-modal.kop-mini-mode .wp-top,
#kop-tv-modal.kop-mini-mode .wp-controls {
  display: none !important;
}
#kop-tv-modal.kop-mini-mode #kop-sub-overlay {
  font-size: 0.68rem !important;
  bottom: 6% !important;
}
#kop-mini-bar {
  display: none;
  position: absolute;
  top: 6px;
  right: 6px;
  left: 6px;
  z-index: 35;
  justify-content: space-between;
  pointer-events: none;
}
#kop-tv-modal.kop-mini-mode #kop-mini-bar {
  display: flex;
}
.kop-mini-btn {
  pointer-events: auto;
  background: rgba(14, 11, 7, 0.85);
  border: 1px solid rgba(252, 211, 77, 0.55);
  color: #fde68a;
  border-radius: 8px;
  padding: 4px 8px;
  font-size: 0.72rem;
  font-weight: 800;
  cursor: pointer;
}
#kop-tv-modal .wp-top, #kop-tv-modal .wp-controls {
  transition: opacity 0.28s ease !important;
}
#kop-tv-modal.kop-fs-idle .wp-top,
#kop-tv-modal.kop-fs-idle .wp-controls {
  opacity: 0 !important;
  pointer-events: none !important;
}
/* === FIN CAMINO 1 CSS === */


/* === PANTALLA COMPLETA REAL CON CONTROLES FLOTANTES Y SUBTITULOS VISIBLES === */
#kop-tv-modal:not(.kop-mini-mode) {
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  background: #000 !important;
  overflow: hidden !important;
  display: none;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-video-wrap {
  position: absolute !important;
  inset: 0 !important;
  width: 100% !important;
  height: 100% !important;
  background: #000 !important;
  z-index: 1 !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-video {
  width: 100% !important;
  height: 100% !important;
  max-height: 100% !important;
  max-width: 100% !important;
  object-fit: contain;
  background: #000 !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-top {
  position: absolute !important;
  top: 0 !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 30 !important;
  background: linear-gradient(180deg, rgba(10, 8, 5, 0.92) 0%, rgba(10, 8, 5, 0.55) 75%, transparent 100%) !important;
  border-bottom: none !important;
  padding: 12px 16px 20px 16px !important;
  transition: opacity 0.25s ease, transform 0.25s ease !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-controls {
  position: absolute !important;
  bottom: 0 !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 30 !important;
  background: linear-gradient(0deg, rgba(10, 8, 5, 0.95) 0%, rgba(10, 8, 5, 0.78) 75%, transparent 100%) !important;
  border-top: none !important;
  padding: 18px 14px 14px 14px !important;
  transition: opacity 0.25s ease, transform 0.25s ease !important;
}
#kop-tv-modal:not(.kop-mini-mode) #kop-sub-overlay {
  position: absolute !important;
  left: 5% !important;
  right: 5% !important;
  bottom: 22% !important;
  z-index: 20 !important;
  pointer-events: none !important;
  transition: bottom 0.25s ease !important;
}
/* Cuando los controles se ocultan automaticamente, los subtitulos bajan a su posicion de cine */
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) .wp-top {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(-100%) !important;
}
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) .wp-controls {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(100%) !important;
}
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) #kop-sub-overlay {
  bottom: 7% !important;
}
/* === FIN PANTALLA COMPLETA REAL === */


#kop-tv-modal:fullscreen,
#kop-tv-modal:-webkit-full-screen {
  width: 100vw !important;
  height: 100vh !important;
  max-width: 100vw !important;
  max-height: 100vh !important;
  inset: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
  background: #000 !important;
}


/* === CARGA INSTANTANEA IMPERIAL GOLD (CERO PARPADEO AL ACTUALIZAR) === */
.kop-logo-text {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: baseline !important;
  justify-content: center !important;
  gap: 7px !important;
  white-space: nowrap !important;
  flex-wrap: nowrap !important;
}
.kop-word-the-kop {
  font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important;
  font-size: clamp(1.08rem, 4.2vw, 1.65rem) !important;
  letter-spacing: 0.08em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  background: linear-gradient(180deg, #fef3c7 0%, #fbbf24 55%, #b45309 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  text-shadow: none !important;
  filter: drop-shadow(0 2px 8px rgba(251, 191, 36, 0.28)) !important;
}
.kop-word-cinema {
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-style: normal !important;
  font-size: clamp(0.72rem, 2.7vw, 0.98rem) !important;
  letter-spacing: 0.22em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  background: none !important;
  text-shadow: none !important;
}

/* Boton Atras, Guardar y Actores desde el primer fotograma */
.kop-back-btn,
.kop-modal-close-btn,
.hc-btns button:not([onclick*="kopSmartPlay"]) {
  background: rgba(69, 26, 3, 0.74) !important;
  backdrop-filter: blur(14px) !important;
  -webkit-backdrop-filter: blur(14px) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.18) !important;
  font-weight: 700 !important;
}

/* Ficha de la pelicula y etiqueta del año (2026) sin destello azul */
.movie-hero {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.68), rgba(18, 14, 9, 0.78)) !important;
  backdrop-filter: blur(26px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(26px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 12px 28px -8px rgba(0, 0, 0, 0.82) !important;
}
.hero-year {
  background: rgba(69, 26, 3, 0.78) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 6px !important;
}

/* Botones Smart Play y boton Ver de la barra Magnet sin destello verde */
.hc-btns button[onclick*="kopSmartPlay"],
form.search-bar button.s {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.88), rgba(161, 98, 7, 0.88)) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.58) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.32) !important;
  font-weight: 700 !important;
}
/* === FIN CARGA INSTANTANEA IMPERIAL GOLD === */


#kop-sub-picker {
  display: none;
  position: absolute;
  bottom: 92px;
  left: 50%;
  transform: translateX(-50%);
  width: 90%;
  max-width: 340px;
  max-height: 55vh;
  overflow-y: auto;
  background: rgba(16, 13, 9, 0.96);
  border: 1.5px solid rgba(252, 211, 77, 0.55);
  border-radius: 16px;
  padding: 10px;
  z-index: 45;
  box-shadow: 0 16px 40px rgba(0,0,0,0.95);
}
#kop-sub-picker.open { display: block; }
.kop-sp-item {
  padding: 10px 12px;
  margin-bottom: 5px;
  border-radius: 10px;
  background: rgba(255,255,255,0.05);
  border: 1px solid rgba(253,230,138,0.14);
  color: #f5f5f4;
  font-size: 0.82rem;
  font-weight: 700;
  cursor: pointer;
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.kop-sp-item.active {
  background: rgba(180, 83, 9, 0.45);
  border-color: #fbbf24;
  color: #fde68a;
}

</style>
<link id="kop-google-fonts" rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Cinzel+Decorative:wght@700;900&family=Plus+Jakarta+Sans:wght@700;800&display=swap">
<script id="kop-logo-enhancer">
(function(){
  var oldBlueBgRegex = /#131b2e|#0f172a|#1e293b|#162032|#1a2333|#111827|#1e1b4b|#312e81|rgb\\(\\s*(19,\\s*27,\\s*46|15,\\s*23,\\s*42|30,\\s*41,\\s*59|17,\\s*24,\\s*39|22,\\s*32,\\s*50|30,\\s*27,\\s*75)/i;
  var oldPurpleBtnRegex = /#6d28d9|#7c3aed|#8b5cf6|#9333ea|#4f46e5|#6366f1|#3b82f6|#2563eb|rgb\\(\\s*(109,\\s*40,\\s*217|124,\\s*58,\\s*237|139,\\s*92,\\s*246|99,\\s*102,\\s*241|59,\\s*130,\\s*246|37,\\s*99,\\s*235)/i;

  function unifyKopTheme(){
    // 0. Asegurar que .container nunca tenga borde dorado ni fondo sólido
    document.querySelectorAll('.container, main, #app').forEach(function(c){
      c.classList.remove('kop-gold-card', 'kop-jarvis-card', 'kop-jarvis-banner', 'kop-jarvis-dialog');
      c.style.setProperty('border', 'none', 'important');
      c.style.setProperty('box-shadow', 'none', 'important');
      c.style.setProperty('background', 'transparent', 'important');
    });

    // 1. Logo THE KOP CINEMA siempre en 1 sola línea horizontal
    document.querySelectorAll('span, h1, h2, a, div').forEach(function(el){
      if (el.children.length === 0) {
        var t = (el.textContent || '').trim().toUpperCase();
        if (t === 'CINEMA') {
          el.classList.add('kop-t2');
          var parent = el.parentElement;
          if (parent) {
            parent.classList.add('kop-logo-inline');
            if (!parent.querySelector('.kop-t1')) {
              Array.from(parent.childNodes).forEach(function(node){
                if (node.nodeType === 3 && node.nodeValue && node.nodeValue.toUpperCase().indexOf('THE KOP') !== -1) {
                  var s = document.createElement('span');
                  s.className = 'kop-t1';
                  s.textContent = 'THE KOP';
                  parent.replaceChild(s, node);
                }
              });
            }
          }
        } else if (t === 'THE KOP') {
          el.classList.add('kop-t1');
          if (el.parentElement) el.parentElement.classList.add('kop-logo-inline');
        }
      }
    });

    // 2. Barra cerrada de J.A.R.V.I.S AI
    document.querySelectorAll('button, a, div').forEach(function(el){
      var txt = (el.textContent || '').trim();
      if (txt.indexOf('J.A.R.V.I.S') !== -1 && txt.indexOf('Recomendaciones') !== -1 && txt.length < 95 && el.children.length <= 3 && !el.classList.contains('container')) {
        el.classList.add('kop-gold-card');
        el.style.setProperty('color', '#fde68a', 'important');
      }
    });

    // 3. Ficha de la película (póster, año, Smart Play, Guardar, Actores) + Barra Magnet
    document.querySelectorAll('button, a').forEach(function(btn){
      var btxt = (btn.textContent || '').trim();
      if (btxt.indexOf('Guardar') !== -1 || btxt.indexOf('Actores') !== -1 || btxt.indexOf('Atrás') !== -1 || btxt.indexOf('Catálogo') !== -1) {
        btn.classList.add('kop-amber-btn');
      }
      if (btxt.indexOf('Smart Play') !== -1 || (btxt === 'Ver' && !btn.closest('.actions-row'))) {
        btn.classList.add('kop-gold-btn');
      }
      if (btxt.indexOf('Smart Play') !== -1) {
        var p = btn.parentElement;
        while (p && p !== document.body && !p.classList.contains('container')) {
          if (p.tagName === 'DIV' && p.querySelector('img')) {
            p.classList.add('kop-gold-card');
            break;
          }
          p = p.parentElement;
        }
      }
    });

    // 4. Convertir cualquier contenedor con fondo azul/morado antiguo (Ficha, barra magnet, cajón de actores) a cristal Imperial Gold con Blur
    document.querySelectorAll('div, section, article').forEach(function(el){
      if (el.classList.contains('container') || el === document.body || el.closest('#kop-modal') || el.closest('#kop-vault-backdrop')) return;
      var st = el.getAttribute('style') || '';
      var compBg = window.getComputedStyle(el).backgroundColor || '';
      if (oldBlueBgRegex.test(st) || oldBlueBgRegex.test(compBg)) {
        if (window.getComputedStyle(el).position !== 'fixed') {
          el.classList.add('kop-gold-card');
        }
      }
    });

    // 5. Ventana abierta de J.A.R.V.I.S. (Fondo con Blur real + Tarjetas internas + Botones Buscar)
    document.querySelectorAll('div').forEach(function(el){
      var st = el.getAttribute('style') || '';
      var txt = (el.textContent || '');
      if ((st.indexOf('fixed') !== -1 || window.getComputedStyle(el).position === 'fixed') && txt.indexOf('J.A.R.V.I.S') !== -1) {
        el.classList.remove('kop-gold-card', 'kop-jarvis-card', 'kop-jarvis-banner', 'kop-jarvis-dialog');
        el.classList.add('kop-jarvis-backdrop');
        var dialog = el.firstElementChild;
        if (dialog) {
          dialog.classList.remove('kop-gold-card', 'kop-jarvis-backdrop');
          dialog.classList.add('kop-jarvis-dialog');
          dialog.querySelectorAll('div').forEach(function(d){
            d.classList.remove('kop-jarvis-banner', 'kop-jarvis-card', 'kop-gold-card');
            var dst = (d.getAttribute('style') || '');
            var dcomp = window.getComputedStyle(d).backgroundColor || '';
            var dtxt = (d.textContent || '').trim();
            // Franja superior neón -> dorada suave
            if (d.offsetHeight > 0 && d.offsetHeight <= 6) {
              d.style.setProperty('background', 'linear-gradient(90deg, transparent, #fbbf24, transparent)', 'important');
            }
            // Cuadro del icono ✦
            if (dtxt === '✦' || dtxt === '✨') {
              d.classList.add('kop-amber-btn');
            }
            // Recuadro interior de la bombilla 💡
            if (dtxt.indexOf('💡') === 0 && d.children.length <= 2) {
              d.classList.add('kop-jarvis-reason-box');
            } else if ((d.querySelector('button, a') && dtxt.indexOf('Match') !== -1 && d.children.length >= 2 && d.children.length <= 5) || oldBlueBgRegex.test(dst) || oldBlueBgRegex.test(dcomp)) {
              // Tarjetas internas de películas recomendadas o cajas de ficha/chat
              if (d !== dialog && d.offsetHeight > 36) {
                d.classList.add('kop-jarvis-inner-card');
              }
            }
          });
          dialog.querySelectorAll('button, a').forEach(function(b){
            b.classList.add('kop-amber-btn');
          });
          dialog.querySelectorAll('input, textarea').forEach(function(inp){
            inp.style.setProperty('background', 'rgba(18, 14, 9, 0.85)', 'important');
            inp.style.setProperty('border', '1px solid rgba(253, 230, 138, 0.28)', 'important');
            inp.style.setProperty('color', '#fffbeb', 'important');
          });
        }
      }
    });

    // 6. Limpiar textos o botones morados/azules sueltos (como el año 2026 o botones secundarios)
    document.querySelectorAll('span, b, strong, p, h1, h2, h3, h4, button, a').forEach(function(el){
      var st = el.getAttribute('style') || '';
      if (oldPurpleBtnRegex.test(st)) {
        if (el.tagName === 'BUTTON' || el.tagName === 'A') {
          el.classList.add('kop-amber-btn');
        } else {
          el.style.setProperty('color', '#fde68a', 'important');
        }
      }
    });
  }

  unifyKopTheme();
  document.addEventListener('DOMContentLoaded', unifyKopTheme);
  window.addEventListener('load', unifyKopTheme);

  var kopThemeTimer = null;
  var obs = new MutationObserver(function(){
    if (kopThemeTimer) return;
    kopThemeTimer = setTimeout(function(){
      obs.disconnect();
      try { unifyKopTheme(); } catch(e){}
      kopThemeTimer = null;
      if (document.body) obs.observe(document.body, { childList: true, subtree: false });
    }, 350);
  });
  document.addEventListener('DOMContentLoaded', function(){
    if (document.body) obs.observe(document.body, { childList: true, subtree: false });
  });
})();
</script><script>
function switchSectionTab(tab) {
  const tabs = ['dmm', 'direct', 'nyaa'];
  tabs.forEach(t => {
    const sec = document.getElementById('section-' + t);
    const btn = document.getElementById('tab-btn-' + t);
    if (sec) sec.style.display = (tab === t) ? 'block' : 'none';
    if (btn) {
      if (tab === t) btn.classList.add('active-' + t);
      else btn.classList.remove('active-' + t);
    }
  });
}

function toggleFilter(type, scopeId) {
  const container = scopeId ? document.getElementById(scopeId) : document;
  if (!container) return;
  const cards = container.querySelectorAll('.torrent-card');
  const btn = container.querySelector('.filter-btn-' + type);
  const allBtns = container.querySelectorAll('.filter-btn');

  const isActive = btn && btn.classList.contains('active');
  allBtns.forEach(b => b.classList.remove('active'));

  if (isActive) {
    cards.forEach(c => c.style.display = 'block');
    return;
  }

  if (btn) btn.classList.add('active');

  cards.forEach(c => {
    if (type === 'instant_rd') {
      c.style.display = c.dataset.instant === 'true' ? 'block' : 'none';
    } else if (type === '1080') {
      c.style.display = c.dataset.quality === '1080p' ? 'block' : 'none';
    } else if (type === 'multi') {
      c.style.display = c.dataset.multi === 'true' ? 'block' : 'none';
    } else if (type === 'latino') {
      c.style.display = c.dataset.latino === 'true' ? 'block' : 'none';
    }
  });
}

function toggleSubs(cardId) {
  const el = document.getElementById('subs-' + cardId);
  if (el) {
    el.style.display = (el.style.display === 'block') ? 'none' : 'block';
  }
}

function toggleSubsDirect(cardId) {
  const el = document.getElementById('subs-direct-' + cardId);
  if (el) {
    el.style.display = (el.style.display === 'block') ? 'none' : 'block';
  }
}

function openSubdivxWithCopy(textToCopy) {
  let finalCopy = (textToCopy || '').trim();
  const urlQ = new URLSearchParams(window.location.search).get('q') || '';
  const epMatch = urlQ.match(/\bS\d{1,2}E\d{1,2}\b/i);
  if (epMatch && !/S\d{1,2}E\d{1,2}/i.test(finalCopy)) {
    finalCopy = finalCopy.replace(/\b(19|20)\d{2}\b/, '').trim() + ' ' + epMatch[0].toUpperCase();
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(finalCopy).catch(()=>{});
  } else {
    const ta = document.createElement('textarea');
    ta.value = finalCopy; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch(e){}
    document.body.removeChild(ta);
  }
  const t = document.getElementById('toast');
  if (t) {
    t.innerText = '📋 Copiado "' + finalCopy + '". ¡Pégalo en SubDivX!';
    t.style.display = 'block';
    setTimeout(() => { t.style.display = 'none'; }, 3500);
  }
  window.open('https://subdivx.com/', '_blank');
}
let debounceTimer = null;
let currentSuggestions = [];
let selectedSuggestIndex = -1;

function kopEscapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function setupSuggest() {
  const inp = document.getElementById('search-inp');
  const clearBtn = document.getElementById('clear-btn');
  const sBox = document.getElementById('suggest-box');
  if (!inp || !sBox) return;

  function updateClearBtn() {
    if (clearBtn) clearBtn.style.display = inp.value ? 'block' : 'none';
  }
  updateClearBtn();

  inp.addEventListener('input', function() {
    updateClearBtn();
    const val = inp.value.trim();
    if (val.length < 2 || /^magnet:[?]/i.test(val)) {
      sBox.style.display = 'none';
      currentSuggestions = [];
      selectedSuggestIndex = -1;
      return;
    }
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      fetch('/api/suggest?q=' + encodeURIComponent(val))
        .then(r => r.json())
        .then(d => {
          currentSuggestions = d.suggestions || [];
          renderSuggestions(currentSuggestions);
        })
        .catch(() => {});
    }, 220);
  });

  inp.addEventListener('keydown', function(e) {
    if (sBox.style.display === 'none' || currentSuggestions.length === 0) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      selectedSuggestIndex = (selectedSuggestIndex + 1) % currentSuggestions.length;
      highlightSuggestion();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      selectedSuggestIndex = (selectedSuggestIndex - 1 + currentSuggestions.length) % currentSuggestions.length;
      highlightSuggestion();
    } else if (e.key === 'Escape') {
      sBox.style.display = 'none';
      selectedSuggestIndex = -1;
    } else if (e.key === 'Tab') {
      if (currentSuggestions.length > 0) {
        e.preventDefault();
        const chosen = selectedSuggestIndex >= 0 ? currentSuggestions[selectedSuggestIndex] : currentSuggestions[0];
        inp.value = chosen.title_orig || chosen.title_es;
        sBox.style.display = 'none';
      }
    }
  });

  document.addEventListener('click', function(e) {
    if (!inp.contains(e.target) && !sBox.contains(e.target)) {
      sBox.style.display = 'none';
    }
  });

  const sForm = document.getElementById('search-form');
  if (sForm) {
    sForm.addEventListener('submit', function(e) {
      return handleKopMagnetOrSearch(e);
    });
  }
}

function renderSuggestions(list) {
  const sBox = document.getElementById('suggest-box');
  if (!sBox) return;
  if (!list || list.length === 0) {
    sBox.style.display = 'none';
    return;
  }
  selectedSuggestIndex = -1;
  let html = '';
  let hasShownActorDivider = false;
  list.forEach((item, idx) => {
    const isActor = item.media_type === 'Actor';
    if (isActor && !hasShownActorDivider && idx > 0) {
      hasShownActorDivider = true;
      html += `<div style="font-size:0.68rem;font-weight:700;color:#c084fc;padding:5px 12px;background:#0d1424;border-top:1px solid rgba(255,255,255,0.07);border-bottom:1px solid rgba(255,255,255,0.05);display:flex;align-items:center;gap:6px;letter-spacing:0.04em;text-transform:uppercase;"><span>🎭 Actores y Directores</span></div>`;
    }
    const safeTitleEs = kopEscapeHtml(item.title_es);
    const safeTitleOrig = kopEscapeHtml(item.title_orig);
    const safeKnownFor = kopEscapeHtml(item.known_for || '');
    const poster = item.poster ? `<img src="${kopEscapeHtml(item.poster)}" class="suggest-poster" style="${isActor ? 'border-radius:50%;object-fit:cover;object-position:top;' : ''}">` : `<div class="suggest-poster" style="display:flex;align-items:center;justify-content:center;font-size:1.1rem;background:#1f293d;${isActor ? 'border-radius:50%;' : ''}">${isActor ? '🎭' : '🎬'}</div>`;
    const typeClass = isActor ? 'suggest-type-actor' : (item.media_type === 'Serie' ? 'suggest-type-tv' : 'suggest-type-movie');
    const badgeLabel = isActor ? '🎭 Actor' : kopEscapeHtml(item.media_type);
    const subTitle = isActor 
      ? (safeKnownFor ? `<span style="color:#94a3b8;font-size:0.72rem;">Obras: ${safeKnownFor}</span>` : '')
      : ((item.title_orig && item.title_orig !== item.title_es) ? `<span style="font-style:italic;">${safeTitleOrig}</span>` : '');
    const yr = (!isActor && item.year) ? `<span class="suggest-badge">${kopEscapeHtml(item.year)}</span>` : '';
    const tp = `<span class="suggest-badge ${typeClass}">${badgeLabel}</span>`;

    const actionBtn = isActor 
      ? `<button type="button" class="suggest-fill-btn" style="color:#c084fc;border-color:rgba(168,85,247,0.4);" onclick="openActorDirect(event, ${item.person_id})" title="Ver filmografía">Ver obras →</button>`
      : `<button type="button" class="suggest-fill-btn" onclick="fillSuggestion(event, ${idx})" title="Rellenar en el buscador">Rellenar →</button>`;

    html += `
      <div class="suggest-item" data-idx="${idx}" onclick="selectSuggestion(${idx})">
        ${poster}
        <div class="suggest-info">
          <div class="suggest-title">${safeTitleEs}</div>
          <div class="suggest-meta">${subTitle} ${yr} ${tp}</div>
        </div>
        ${actionBtn}
      </div>
    `;
  });
  html += `<div class="suggest-hint">Usa ↑ ↓ para navegar · Enter para abrir</div>`;
  sBox.innerHTML = html;
  sBox.style.display = 'block';
}

function openActorDirect(e, personId) {
  e.stopPropagation();
  if (personId) {
    location.href = '/actor/' + personId;
  }
}

function highlightSuggestion() {
  const items = document.querySelectorAll('.suggest-item');
  const inp = document.getElementById('search-inp');
  items.forEach((it, idx) => {
    if (idx === selectedSuggestIndex) {
      it.classList.add('active');
      const chosen = currentSuggestions[idx];
      if (chosen && inp) {
        inp.value = chosen.title_orig || chosen.title_es;
      }
    } else {
      it.classList.remove('active');
    }
  });
}

function handleKopMagnetOrSearch(e) {
  const inp = document.getElementById('search-inp');
  const val = (inp ? inp.value : '').trim();
  if (/^magnet:[?]/i.test(val)) {
    if (e && e.preventDefault) e.preventDefault();
    if (e && e.stopPropagation) e.stopPropagation();
    const sBox = document.getElementById('suggest-box');
    if (sBox) sBox.style.display = 'none';
    let mag = val;
    if (true) {
      mag += '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce';
    }
    let title = 'Enlace Magnet Directo';
    try {
      const qStr = mag.split('?')[1] || '';
      const dn = new URLSearchParams(qStr).get('dn');
      if (dn) title = decodeURIComponent(dn.replace(/[+]/g, ' '));
    } catch(err) {}
    openStreamMenu(mag, title, false, true);
    return false;
  }
  triggerSearchLoading(val);
  return true;
}

window.kopLoadingMeta = { poster: '', year: '', rating: '' };
function triggerSearchLoading(targetText) {
  const _mCheck = (targetText || document.getElementById('search-inp')?.value || '').trim();
  if (/^magnet:[?]/i.test(_mCheck)) return false;
  const qVal = _mCheck || 'Película';
  const meta = window.kopLoadingMeta || {};
  const tEl = document.getElementById('vip-load-title');
  if (tEl) tEl.textContent = qVal;
  const pBox = document.getElementById('vip-load-poster-box');
  const heroPoster = document.querySelector('.movie-hero img')?.src || '';
  const posterUrl = meta.poster || heroPoster || '';
  if (pBox) {
    pBox.innerHTML = posterUrl
      ? '<img src="' + posterUrl + '" alt="Poster" />'
      : '<div class="kop-vip-poster-fallback">🎬</div>';
  }
  const yEl = document.getElementById('vip-load-year');
  if (yEl) {
    if (meta.year) { yEl.textContent = meta.year; yEl.style.display = 'inline-block'; }
    else { yEl.style.display = 'none'; }
  }
  const rEl = document.getElementById('vip-load-rating');
  if (rEl) {
    if (meta.rating) { rEl.textContent = meta.rating; rEl.style.display = 'inline-block'; }
    else { rEl.style.display = 'none'; }
  }
  const vBar = document.getElementById('vip-load-bar');
  if (vBar) vBar.style.width = '22%';
  const setStep = (idx, state) => {
    const s = document.getElementById('vip-step-' + idx);
    const ic = document.getElementById('vip-ico-' + idx);
    if (!s || !ic) return;
    s.className = 'kop-vip-step ' + state;
    if (state === 'active') ic.innerHTML = '<span class="kop-step-spinner"></span>';
    else if (state === 'done') ic.innerHTML = '<span style="color:#fbbf24;">✓</span>';
    else ic.textContent = '⏳';
  };
  setStep(1, 'active'); setStep(2, ''); setStep(3, ''); setStep(4, '');
  setTimeout(() => { setStep(1, 'done'); setStep(2, 'active'); if (vBar) vBar.style.width = '52%'; }, 550);
  setTimeout(() => { setStep(2, 'done'); setStep(3, 'active'); if (vBar) vBar.style.width = '78%'; }, 1200);
  setTimeout(() => { setStep(3, 'done'); setStep(4, 'active'); if (vBar) vBar.style.width = '94%'; }, 1950);

  const aiBar = document.querySelector('.search-view-ai-bar');
  if (aiBar) aiBar.style.display = 'none';
  const mainCont = document.getElementById('main-search-content');
  if (mainCont) mainCont.style.display = 'none';
  const skel = document.getElementById('search-skeleton-container');
  if (skel) skel.style.display = 'flex';
  const stBtn = document.getElementById('kop-scroll-top');
  if (stBtn) stBtn.classList.remove('visible');
  window.scrollTo({ top: 0, behavior: 'instant' });
}

function selectSuggestion(idx) {
  const item = currentSuggestions[idx];
  if (!item) return;
  if (item.media_type === 'Actor' && item.person_id) {
    location.href = '/actor/' + item.person_id;
    return;
  }
  window.kopLoadingMeta = {
    poster: item.poster ? item.poster.replace('/w92/', '/w500/') : '',
    year: item.year || '',
    rating: item.media_type || ''
  };
  const inp = document.getElementById('search-inp');
  const target = item.title_orig || item.title_es;
  if (inp) inp.value = target;
  document.getElementById('suggest-box').style.display = 'none';
  triggerSearchLoading(target);
  let u = '/?q=' + encodeURIComponent(target) + '&picked=1';
  if (item.raw_type) u += '&type=' + encodeURIComponent(item.raw_type);
  if (item.tmdb_id) u += '&tmdb_id=' + encodeURIComponent(item.tmdb_id);
  location.href = u;
}

function fillSuggestion(e, idx) {
  e.stopPropagation();
  const item = currentSuggestions[idx];
  if (!item) return;
  const inp = document.getElementById('search-inp');
  if (inp) {
    inp.value = item.title_orig || item.title_es;
    inp.focus();
  }
}

function clearSearch() {
  const inp = document.getElementById('search-inp');
  const clearBtn = document.getElementById('clear-btn');
  const sBox = document.getElementById('suggest-box');
  if (inp) {
    inp.value = '';
    inp.focus();
  }
  if (clearBtn) clearBtn.style.display = 'none';
  if (sBox) sBox.style.display = 'none';
}

function openGeminiModal() {
  const m = document.getElementById('gemini-modal');
  if (!m) return;
  m.style.display = 'flex';
  const inp = document.getElementById('search-inp');
  const queryVal = (inp && inp.value.trim()) || {{ query|tojson }};
  const titleEl = document.getElementById('gemini-current-title');
  if (titleEl) titleEl.textContent = queryVal;
  fetchGeminiData(queryVal);
}

function closeGeminiModal() {
  const m = document.getElementById('gemini-modal');
  if (m) m.style.display = 'none';
}

function switchGeminiTab(tabName) {
  document.querySelectorAll('.gemini-tab-btn').forEach(btn => btn.classList.remove('active'));
  document.querySelectorAll('.gemini-tab-content').forEach(c => c.style.display = 'none');
  const activeBtn = document.getElementById('tab-btn-' + tabName);
  const activeContent = document.getElementById('tab-content-' + tabName);
  if (activeBtn) activeBtn.classList.add('active');
  if (activeContent) activeContent.style.display = 'flex';
}

function selectGeminiMovie(movieTitle) {
  closeGeminiModal();
  const inp = document.getElementById('search-inp');
  if (inp) inp.value = movieTitle;
  const f = document.getElementById('search-form');
  if (f) {
    triggerSearchLoading();
    f.submit();
  }
}

function fetchGeminiData(movieQuery) {
  const listEl = document.getElementById('gemini-similar-list');
  const infoEl = document.getElementById('gemini-info-content');
  if (listEl) listEl.innerHTML = '<div style="color:#94a3b8; font-size:0.8rem; text-align:center; padding:20px;">Consultando a J.A.R.V.I.S...</div>';
  
  fetch('/api/gemini', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'overview', q: movieQuery })
  })
  .then(r => r.json())
  .then(data => {
    if (listEl && data.similar) {
      let html = '';
      data.similar.forEach(s => {
        html += `<div class="gemini-recom-card">
          <div class="gemini-recom-header">
            <div>
              <span class="gemini-recom-title">${s.title}</span>
              <span style="color:#94a3b8; font-size:0.75rem; margin-left:4px;">(${s.year})</span>
              <span class="gemini-recom-match">${s.match}% Match</span>
            </div>
            <button type="button" class="gemini-recom-search-btn" onclick="selectGeminiMovie('${s.title.replace(/'/g, "\\'")}')">
              Buscar →
            </button>
          </div>
          <div class="gemini-recom-reason">💡 ${s.reason}</div>
        </div>`;
      });
      listEl.innerHTML = html;
    }

    if (infoEl && data.details) {
      infoEl.innerHTML = `
        <div class="gemini-info-grid">
          <div class="gemini-info-item">
            <div class="gemini-info-label">⏱️ Duración</div>
            <div class="gemini-info-val">${data.details.duration}</div>
          </div>
          <div class="gemini-info-item">
            <div class="gemini-info-label">🎬 Dirección</div>
            <div class="gemini-info-val">${data.details.director}</div>
          </div>
        </div>
        <div class="gemini-info-item" style="margin-top:8px;">
          <div class="gemini-info-label">🎭 Actores Principales</div>
          <div class="gemini-info-val" style="font-size:0.8rem; font-weight:normal; line-height:1.4; color:#e2e8f0; margin-top:4px;">
            ${data.details.cast}
          </div>
        </div>
        <div class="gemini-info-item" style="margin-top:8px;">
          <div class="gemini-info-label">💡 Curiosidad de Producción</div>
          <div class="gemini-info-val" style="font-size:0.78rem; font-weight:normal; color:#cbd5e1; margin-top:4px;">
            ${data.details.curiosity}
          </div>
        </div>
      `;
    }
  })
  .catch(err => {
    if (listEl) listEl.innerHTML = '<div style="color:#f87171; font-size:0.8rem;">Error al conectar con J.A.R.V.I.S. Revisa tu conexión.</div>';
  });
}

function sendGeminiChat(quickQ) {
  const inp = document.getElementById('gemini-chat-inp');
  const chatBox = document.getElementById('gemini-chat-box');
  const q = quickQ || (inp ? inp.value.trim() : '');
  if (!q || !chatBox) return;
  if (inp) inp.value = '';

  const userDiv = document.createElement('div');
  userDiv.className = 'gemini-msg-user';
  userDiv.textContent = q;
  chatBox.appendChild(userDiv);
  chatBox.scrollTop = chatBox.scrollHeight;

  const currentMovie = document.getElementById('gemini-current-title')?.textContent || document.getElementById('search-inp')?.value || 'Dune: Part Two';

  const aiLoading = document.createElement('div');
  aiLoading.className = 'gemini-msg-ai';
  aiLoading.textContent = 'Pensando...';
  chatBox.appendChild(aiLoading);
  chatBox.scrollTop = chatBox.scrollHeight;

  fetch('/api/gemini', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'chat', q: currentMovie, question: q })
  })
  .then(r => r.json())
  .then(data => {
    aiLoading.textContent = data.answer || 'No se obtuvo respuesta de J.A.R.V.I.S.';
    chatBox.scrollTop = chatBox.scrollHeight;
  })
  .catch(() => {
    aiLoading.textContent = 'Hubo un error al consultar con J.A.R.V.I.S.';
  });
}
let kopState = {
  type: 'movie',
  catalog: 'popular',
  genre: 'all',
  provider: 'all'
};
let kopCurrentPage = 1;
let kopIsLoading = false;
let kopHasMore = true;
let kopLoadedIds = new Set();
let kopObserver = null;
let kopScrollInited = false;
let kopSheetActive = null;
let kopPressTimer = null;
let kopPressTriggered = false;
let kopTouchStartX = 0;
let kopTouchStartY = 0;
let kopCurrentPreviewTitle = "";

const KOP_OPTIONS = {
  type: {
    title: 'Tipo de Contenido',
    items: [
      { id: 'movie', label: '🎬 Películas' },
      { id: 'tv', label: '📺 Series de TV' },
      { id: 'anime', label: '🎌 Anime & Animación Japonesa' },
      { id: 'kdrama', label: '🇰🇷 K-Dramas & Doramas' },
      { id: 'docu', label: '🌍 Documentales' },
      { id: 'animation', label: '🖌️ Animación & Cartoon' },
      { id: 'spanish', label: '🇪🇸 Cine & Series en Español' },
      { id: 'scifi', label: '👽 Ciencia Ficción & Fantasía' },
      { id: 'horror', label: '🧟 Terror & Suspenso' },
      { id: 'classic_cinema', label: '🏛️ Cine Clásico (Pre-2000)' },
      { id: 'action', label: '💥 Acción & Aventura' },
      { id: 'comedy', label: '😂 Comedia & Humor' }
    ]
  },
  catalog: {
    title: 'Catálogo / Criterio',
    items: [
      { id: 'popular', label: '🔥 Popular' },
      { id: 'watchlist', label: '❤️ Mi Lista (Guardados)' },
      { id: 'continue', label: '🕒 Continuar Viendo' },
      { id: 'now_playing', label: '🎟️ En Cines / En Emisión' },
      { id: 'new', label: '✨ Novedades Recientes' },
      { id: 'top_rated', label: '🏆 Mejor Valoradas' },
      { id: 'trending_day', label: '⚡ Tendencias de Hoy' },
      { id: 'classics', label: '🏛️ Clásicos de Culto' },
      { id: 'hidden_gems', label: '💎 Joyas Ocultas' },
      { id: 'most_voted', label: '🗳️ Más Votadas de la Historia' },
      { id: 'blockbusters', label: '🍿 Taquillazos & Blockbusters' },
      { id: 'family_favorites', label: '👨‍👩‍👧‍👦 Para Toda la Familia' },
      { id: 'upcoming', label: '⏳ Próximos Estrenos' }
    ]
  },
  genre: {
    title: 'Categorías y Géneros',
    items: [
      { id: 'all', label: '✨ Por Defecto' },
      { id: '27', label: '🧟 Terror' },
      { id: '28', label: '💥 Acción' },
      { id: '35', label: '😂 Comedia' },
      { id: '878', label: '👽 Ciencia Ficción' },
      { id: '53', label: '🔪 Suspenso / Thriller' },
      { id: '18', label: '🎭 Drama' },
      { id: '12', label: '🗺️ Aventura' },
      { id: '16', label: '🖌️ Animación' },
      { id: '80', label: '🕵️ Crimen & Policial' },
      { id: '10749', label: '❤️ Romance' },
      { id: '14', label: '🧙 Fantasía' },
      { id: '9648', label: '🔍 Misterio' },
      { id: '10752', label: '🎖️ Bélica & Guerra' },
      { id: '10751', label: '🎈 Familia & Infantil' },
      { id: '99', label: '🎥 Documental' },
      { id: '37', label: '🤠 Western' },
      { id: '36', label: '📜 Historia' },
      { id: '10402', label: '🎵 Música & Conciertos' },
      { id: '10770', label: '📺 Película para TV' }
    ]
  },
  provider: {
    title: 'Plataformas de Streaming',
    items: [
      { id: 'all', label: '🌐 Todas las Plataformas' },
      { id: '8', label: '🔴 Netflix' },
      { id: '1899|384', label: '🟣 HBO Max / Max' },
      { id: '337', label: '✨ Disney+' },
      { id: '119|9', label: '📦 Amazon Prime Video' },
      { id: '350', label: '🍏 Apple TV+' },
      { id: '531', label: '⛰️ Paramount+' },
      { id: '283', label: '🍥 Crunchyroll' },
      { id: '619', label: '⭐ Star+' },
      { id: '386', label: '🦚 Peacock' },
      { id: '15', label: '🟢 Hulu' },
      { id: '149', label: '🔵 Movistar Plus+' },
      { id: '63', label: '🎞️ Filmin' },
      { id: '300', label: '🪐 Pluto TV' }
    ]
  }
};

function initKopScrollListeners() {
  if (kopScrollInited) return;
  kopScrollInited = true;
  const modalEl = document.getElementById('kop-modal');
  let kopScrollTicking = false;

  const onScrollCheck = (targetEl, isWindow = false) => {
    const scrollTop = isWindow ? window.scrollY : targetEl.scrollTop;
    const scrollBtn = document.getElementById('kop-scroll-top');
    if (scrollBtn) {
      if (scrollTop > 450) {
        scrollBtn.classList.add('visible');
      } else {
        scrollBtn.classList.remove('visible');
      }
    }

    if (kopIsLoading || !kopHasMore) return;
    const scrollBottom = isWindow
      ? (window.innerHeight + window.scrollY)
      : (targetEl.scrollTop + targetEl.clientHeight);
    const scrollHeight = isWindow
      ? document.documentElement.scrollHeight
      : targetEl.scrollHeight;

    if (scrollBottom >= scrollHeight - 450) {
      kopCurrentPage++;
      loadKopCatalog(true);
    }
  };

  if (modalEl) {
    modalEl.addEventListener('scroll', () => {
      if (!kopScrollTicking) {
        requestAnimationFrame(() => {
          onScrollCheck(modalEl, false);
          kopScrollTicking = false;
        });
        kopScrollTicking = true;
      }
    }, { passive: true });
  }

  window.addEventListener('scroll', () => {
    if (!kopScrollTicking) {
      requestAnimationFrame(() => {
        onScrollCheck(window, true);
        kopScrollTicking = false;
      });
      kopScrollTicking = true;
    }
  }, { passive: true });
}

function openKopModal() {
  const m = document.getElementById('kop-modal');
  if (m) {
    m.style.display = 'flex';
    document.body.style.overflow = 'hidden';
    initKopScrollListeners();
    initKopGridInteractions();
    if (kopLoadedIds.size === 0) {
      loadKopCatalog(false);
    }
  }
}

function kopScrollToTop() {
  const modalEl = document.getElementById('kop-modal');
  if (modalEl && modalEl.style.display !== 'none') {
    modalEl.scrollTo({ top: 0, behavior: 'smooth' });
  } else {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
}

function closeKopModal() {
  const m = document.getElementById('kop-modal');
  if (m) {
    m.style.display = 'none';
    document.body.style.overflow = '';
  }
  const sView = document.getElementById('kop-search-results-view');
  if (sView) {
    sView.style.display = 'block';
  }
  closeKopSheet();
  closeKopPreview();
}

function setupKopInfiniteObserver() {
  if (kopObserver) {
    kopObserver.disconnect();
  }
  const sentinel = document.getElementById('kop-infinite-sentinel');
  if (!sentinel) return;

  const modalEl = document.getElementById('kop-modal');
  kopObserver = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
      if (entry.isIntersecting && !kopIsLoading && kopHasMore) {
        kopCurrentPage++;
        loadKopCatalog(true);
      }
    });
  }, {
    root: modalEl,
    rootMargin: '450px 0px 450px 0px',
    threshold: 0
  });
  kopObserver.observe(sentinel);
}

function loadKopCatalog(isAppend = false) {
  const grid = document.getElementById('kop-grid');
  const loading = document.getElementById('kop-loading');
  const infLoading = document.getElementById('kop-infinite-loading');
  const sentinel = document.getElementById('kop-infinite-sentinel');
  if (!grid) return;

  if (isAppend) {
    if (kopIsLoading || !kopHasMore) return;
    kopIsLoading = true;
    if (infLoading) infLoading.style.display = 'block';
  } else {
    kopCurrentPage = 1;
    kopHasMore = true;
    kopLoadedIds.clear();
    kopIsLoading = true;
    if (loading) loading.style.display = 'block';
    if (infLoading) infLoading.style.display = 'none';
    grid.style.opacity = '0.35';
  }

  if (kopState.catalog === 'watchlist' || kopState.catalog === 'continue') {
    if (loading) loading.style.display = 'none';
    if (infLoading) infLoading.style.display = 'none';
    grid.style.opacity = '1'; kopIsLoading = false; kopHasMore = false;
    renderKopGrid(window.kopGetList('kop_' + kopState.catalog), false);
    return;
  }
  const params = new URLSearchParams({
    type: kopState.type,
    catalog: kopState.catalog,
    genre: kopState.genre,
    provider: kopState.provider,
    page: kopCurrentPage
  });

  fetch('/api/kop/discover?' + params.toString())
    .then(r => {
      if (!r.ok) throw new Error('Status ' + r.status);
      return r.json();
    })
    .then(data => {
      if (loading) loading.style.display = 'none';
      if (infLoading) infLoading.style.display = 'none';
      grid.style.opacity = '1';
      kopIsLoading = false;

      const rawItems = data.results || [];
      const newItems = [];
      rawItems.forEach(it => {
        const uKey = `${it.type || 'm'}_${it.id}`;
        if (!kopLoadedIds.has(uKey)) {
          kopLoadedIds.add(uKey);
          newItems.push(it);
        }
      });

      if (!isAppend) {
        renderKopGrid(newItems, false);
      } else if (newItems.length > 0) {
        renderKopGrid(newItems, true);
      }

      if (rawItems.length < 8 || kopCurrentPage >= 40) {
        kopHasMore = false;
        if (sentinel) sentinel.style.display = 'none';
      } else {
        kopHasMore = true;
        if (sentinel) sentinel.style.display = 'block';
      }

      setupKopInfiniteObserver();
    })
    .catch(err => {
      console.warn('[Kop Discover Backend Fail, trying browser TMDB]', err);
      const tType = (kopState.type === 'tv' || kopState.type === 'anime' || kopState.type === 'kdrama') ? 'tv' : 'movie';
      let genreParam = '';
      if (kopState.genre && kopState.genre !== 'all') {
        genreParam = `&with_genres=${encodeURIComponent(kopState.genre)}`;
      }
      let providerParam = '';
      if (kopState.provider && kopState.provider !== 'all') {
        const pReg = (kopState.provider === '15' || kopState.provider === '386') ? 'US' : (kopState.provider === '149' || kopState.provider === '63' ? 'ES' : 'MX');
        providerParam = `&with_watch_providers=${encodeURIComponent(kopState.provider)}&watch_region=${pReg}`;
      }
      fetch(`https://api.themoviedb.org/3/discover/${tType}?api_key=15d2ea6d0dc1d476efbca3eba2b9bbfb&language=es-MX&page=${kopCurrentPage}&include_adult=false&sort_by=popularity.desc${genreParam}${providerParam}`)
        .then(r => r.json())
        .then(d => {
          if (loading) loading.style.display = 'none';
          if (infLoading) infLoading.style.display = 'none';
          grid.style.opacity = '1';
          kopIsLoading = false;

          const mapped = (d.results || []).map(r => ({
            id: r.id,
            title: r.title || r.name,
            original_title: r.original_title || r.original_name,
            poster: r.poster_path ? `https://image.tmdb.org/t/p/w500${r.poster_path}` : '',
            year: (r.release_date || r.first_air_date || '').substring(0, 4),
            rating: Number((r.vote_average || 0).toFixed(1)),
            overview: r.overview || '',
            type: tType
          }));

          const newItems = [];
          mapped.forEach(it => {
            const uKey = `${it.type || 'm'}_${it.id}`;
            if (!kopLoadedIds.has(uKey)) {
              kopLoadedIds.add(uKey);
              newItems.push(it);
            }
          });

          if (!isAppend) {
            renderKopGrid(newItems, false);
          } else if (newItems.length > 0) {
            renderKopGrid(newItems, true);
          }

          if (mapped.length < 8) {
            kopHasMore = false;
          }
          setupKopInfiniteObserver();
        })
        .catch(err2 => {
          if (loading) loading.style.display = 'none';
          if (infLoading) infLoading.style.display = 'none';
          grid.style.opacity = '1';
          kopIsLoading = false;
          kopHasMore = false;
        });
    });
}

function renderKopGrid(items, append = false) {
  const grid = document.getElementById("kop-grid");
  if (!grid) return;

  if (!append && (!items || items.length === 0)) {
    grid.innerHTML = '<div style="grid-column:1/-1; text-align:center; padding:60px 20px; color:#94a3b8; font-size:0.92rem;">No se encontraron títulos para esta categoría.</div>';
    return;
  }

  let html = "";
  items.forEach(it => {
    const rawTitle = it.title || "";
    const safeAttr = kopEscapeHtml(rawTitle);
    const safeId = kopEscapeHtml(it.id);
    const safeType = kopEscapeHtml(it.type);
    const posterImg = kopEscapeHtml((it.poster||"").replace("/w500/","/w342/")) || "https://placehold.co/300x450/111827/475569?text=Sin+Poster";
    const isList = (kopState.catalog === "watchlist" || kopState.catalog === "continue"); const ratingHtml = isList ? `<div class="kop-card-badge" onclick="event.stopPropagation();window.kopRemoveFromList('${kopState.catalog}','${safeAttr.replace(/'/g,"")}')" style="background:#ef4444;color:#fff;pointer-events:auto;padding:3px 7px;">✕</div>` : (it.rating > 0 ? `<div class="kop-card-badge">★ ${kopEscapeHtml(it.rating)}</div>` : "");
    const isNowPlaying = (kopState.catalog === "now_playing" || it.year === "2024" || it.year === "2025" || it.year === "2026");
    const badgeTagHtml = isNowPlaying ? `<div class="kop-card-tag">EN CINES</div>` : "";

    html += `
      <div class="kop-card"
           data-id="${safeId}"
           data-type="${safeType}"
           data-title="${safeAttr}">
        <img src="${posterImg}" alt="${safeAttr}" loading="lazy" decoding="async" draggable="false" style="pointer-events:none;-webkit-user-drag:none;user-select:none;" />
        ${badgeTagHtml}
        ${ratingHtml}
        <div class="kop-card-overlay">
          <div class="kop-card-title">${safeAttr}</div>
          <div class="kop-card-meta">${kopEscapeHtml(it.year || "")}</div>
        </div>
      </div>
    `;
  });

  if (append) {
    grid.insertAdjacentHTML("beforeend", html);
  } else {
    grid.innerHTML = html;
  }

  initKopGridInteractions();
}

function initKopGridInteractions() {
  const grid = document.getElementById("kop-grid");
  if (!grid || grid.dataset.interactionsInited) return;
  grid.dataset.interactionsInited = "true";

  // Evitar menú contextual nativo de Android Chrome al mantener presionado
  grid.addEventListener("contextmenu", (e) => {
    const card = e.target.closest(".kop-card");
    if (card) {
      e.preventDefault();
      return false;
    }
  });

  // Inicio de toque (Móvil)
  grid.addEventListener("touchstart", (e) => {
    const card = e.target.closest(".kop-card");
    if (!card) return;

    kopPressTriggered = false;
    if (kopPressTimer) clearTimeout(kopPressTimer);

    if (e.touches && e.touches[0]) {
      kopTouchStartX = e.touches[0].clientX;
      kopTouchStartY = e.touches[0].clientY;
    }

    const id = card.dataset.id;
    const type = card.dataset.type;
    const title = card.dataset.title;

    // Temporizador de pulsación prolongada (460ms)
    kopPressTimer = setTimeout(() => {
      kopPressTriggered = true;
      try { if (navigator.vibrate) navigator.vibrate(45); } catch(ve) {}
      openKopPreview(id, type, title);
    }, 460);
  }, { passive: true });

  // Movimiento de toque: si desliza más de 20px, está scrolleando el catálogo -> cancelar
  grid.addEventListener("touchmove", (e) => {
    if (!kopPressTimer) return;
    if (e.touches && e.touches[0]) {
      const diffX = Math.abs(e.touches[0].clientX - kopTouchStartX);
      const diffY = Math.abs(e.touches[0].clientY - kopTouchStartY);
      if (diffX > 20 || diffY > 20) {
        clearTimeout(kopPressTimer);
        kopPressTimer = null;
      }
    }
  }, { passive: true });

  grid.addEventListener("touchend", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  grid.addEventListener("touchcancel", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  // Ratón (PC / Desktop)
  grid.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const card = e.target.closest(".kop-card");
    if (!card) return;

    kopPressTriggered = false;
    if (kopPressTimer) clearTimeout(kopPressTimer);

    const id = card.dataset.id;
    const type = card.dataset.type;
    const title = card.dataset.title;

    kopPressTimer = setTimeout(() => {
      kopPressTriggered = true;
      openKopPreview(id, type, title);
    }, 460);
  });

  grid.addEventListener("mouseup", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  grid.addEventListener("mouseleave", () => {
    if (kopPressTimer) {
      clearTimeout(kopPressTimer);
      kopPressTimer = null;
    }
  });

  // Clic (Toque simple o clic de ratón = Búsqueda directa de Torrents)
  grid.addEventListener("click", (e) => {
    const card = e.target.closest(".kop-card");
    if (!card) return;

    // Si fue una pulsación prolongada que abrió la interfaz del tráiler, evitar buscar
    if (kopPressTriggered) {
      kopPressTriggered = false;
      e.preventDefault();
      e.stopPropagation();
      return;
    }

    const title = card.dataset.title;
    if (title) {
      window.kopLoadingMeta = {
        poster: card.querySelector('img')?.src || '',
        year: card.querySelector('.kop-card-meta')?.textContent || '',
        rating: card.querySelector('.kop-card-badge')?.textContent || ''
      };
      executeKopSearch(title);
    }
  });
}

function executeKopSearch(title) {
  if (!title || !title.trim()) return;
  title = title.replace(/\\[([sS]\\d+[eE]\\d+)\\]/g, "$1").trim();

  try { closeKopPreview(); } catch(e) {}
  try { closeKopSheet(); } catch(e) {}
  try { closeKopModal(); } catch(e) {}

  var searchInp = document.getElementById("search-inp");
  if (searchInp) searchInp.value = title;

  try { triggerSearchLoading(title); } catch(e) {}

  var u="/?q="+encodeURIComponent(title); if(window.kopTargetType==="tv"||window.kopTargetType==="anime"||window.kopTargetType==="kdrama")u+="&type=tv"; else if(window.kopTargetType==="movie")u+="&type=movie"; if(window.kopTargetId)u+="&tmdb_id="+encodeURIComponent(window.kopTargetId); window.location.href=u;
}

function openKopPreview(id, type, title) {
  if (kopPressTimer) clearTimeout(kopPressTimer);
  kopPressTimer = null;
  kopCurrentPreviewTitle = title; window.kopTargetType = (type === 'tv' || type === 'anime' || type === 'kdrama') ? 'tv' : 'movie'; window.kopTargetId = id || '';
  const p = document.getElementById("kop-preview");
  const tEl = document.getElementById("kop-preview-title");
  const rEl = document.getElementById("kop-preview-rating");
  const yEl = document.getElementById("kop-preview-year");
  const gEl = document.getElementById("kop-preview-genres");
  const sEl = document.getElementById("kop-preview-synopsis");
  const vBox = document.getElementById("kop-preview-video-box");

  if (tEl) tEl.textContent = title;
  if (rEl) rEl.textContent = "⭐ Cargando...";
  if (yEl) yEl.textContent = "...";
  if (gEl) gEl.textContent = "";
  if (sEl) sEl.textContent = "Buscando tráiler oficial...";
  if (vBox) vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#94a3b8;font-size:0.85rem;">Cargando tráiler...</div>';
  if (p) p.classList.add("open");

  const mType = (type === 'tv' || type === 'anime' || type === 'kdrama') ? 'tv' : 'movie';
  const tmdbKey = '15d2ea6d0dc1d476efbca3eba2b9bbfb';

  function applyPreview(d) {
    if (tEl) tEl.textContent = d.title || title;
    const score = (d.rating && d.rating > 0) ? (d.rating + ' / 10') : 'N/A';
    if (rEl) rEl.textContent = '⭐ ' + score + ' (IMDb/TMDB)';
    if (yEl) yEl.textContent = d.year || '';
    if (gEl) gEl.textContent = d.genres || '';
    if (sEl) { let extra = ''; if (d.cast && d.cast.length) { extra += '<div style="display:flex;gap:6px;overflow-x:auto;margin-top:10px;padding-bottom:4px;">' + d.cast.map(c => `<a href="/actor/${c.id}" style="display:flex;align-items:center;gap:5px;background:#161f33;border:1px solid #263554;border-radius:16px;padding:3px 8px 3px 3px;color:#e2e8f0;font-size:0.7rem;text-decoration:none;white-space:nowrap;flex-shrink:0;">${c.photo ? `<img src="${c.photo}" style="width:22px;height:22px;border-radius:50%;object-fit:cover;">` : ''}<span>${c.name}</span></a>`).join('') + '</div>'; } if (d.saga && d.saga.length) { extra += '<div style="display:flex;gap:5px;overflow-x:auto;margin-top:6px;">' + d.saga.map(sg => `<a href="/?q=${encodeURIComponent(sg.title)}" style="background:rgba(230,26,56,0.16);border:1px solid rgba(230,26,56,0.35);color:#fecdd3;border-radius:6px;padding:3px 7px;font-size:0.68rem;text-decoration:none;white-space:nowrap;">🎞️ ${sg.title}</a>`).join('') + '</div>'; } extra += `<button type="button" onclick="this.textContent=window.kopToggleWatchlistItem({id:${d.id||0},title:'${(d.title||title).replace(/'/g,'')}',poster:'${d.poster||''}',year:'${d.year||''}',rating:${d.rating||0},type:'${mType}'})?'💖 Guardado en Mi Lista':'❤️ Guardar en Mi Lista'" style="margin-top:8px;width:100%;padding:8px;border-radius:10px;background:#1e293b;border:1px solid #334155;color:#f8fafc;font-weight:700;font-size:0.78rem;cursor:pointer;">❤️ Guardar en Mi Lista</button>`; sEl.innerHTML = kopEscapeHtml(d.overview || 'Sin sinopsis disponible.') + extra; }
    if (vBox) {
      if (d.trailer_key) {
        vBox.innerHTML = '<iframe src="https://www.youtube.com/embed/' + d.trailer_key + '?autoplay=1&rel=0" allowfullscreen style="width:100%;height:100%;border:none;"></iframe><a href="https://www.youtube.com/watch?v=' + d.trailer_key + '" target="_blank" style="position:absolute;bottom:6px;right:6px;background:rgba(0,0,0,0.85);color:#ff2a4b;font-size:0.72rem;font-weight:700;padding:4px 8px;border-radius:6px;text-decoration:none;border:1px solid rgba(255,42,75,0.4);">▶ YouTube</a>';
      } else if (d.backdrop || d.poster) {
        vBox.innerHTML = '<img src="' + (d.backdrop || d.poster) + '" style="width:100%;height:100%;object-fit:cover;" /><div style="position:absolute;bottom:8px;right:8px;background:rgba(0,0,0,0.8);padding:4px 10px;border-radius:6px;font-size:0.75rem;color:#f8fafc;">Tráiler no disponible</div>';
      } else {
        vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#64748b;">No hay tráiler</div>';
      }
    }
  }

  fetch('/api/kop/details?id=' + id + '&type=' + mType)
    .then(r => { if (!r.ok) throw new Error('err'); return r.json(); })
    .then(d => applyPreview(d))
    .catch(() => {
      fetch('https://api.themoviedb.org/3/' + mType + '/' + id + '?api_key=' + tmdbKey + '&language=es-MX&append_to_response=videos')
        .then(r => r.json())
        .then(async td => {
          let ytKey = '';
          const vids = (td.videos && td.videos.results) || [];
          for (let v of vids) {
            if (v.site === 'YouTube' && (v.type === 'Trailer' || !ytKey)) { ytKey = v.key; if (v.type === 'Trailer') break; }
          }
          if (!ytKey) {
            try {
              const vr = await fetch('https://api.themoviedb.org/3/' + mType + '/' + id + '/videos?api_key=' + tmdbKey);
              const vd = await vr.json();
              for (let v of (vd.results || [])) {
                if (v.site === 'YouTube' && (v.type === 'Trailer' || !ytKey)) { ytKey = v.key; if (v.type === 'Trailer') break; }
              }
            } catch(e){}
          }
          applyPreview({
            title: td.title || td.name || title,
            year: (td.release_date || td.first_air_date || '').substring(0, 4),
            rating: Number((td.vote_average || 0).toFixed(1)),
            overview: td.overview || 'Sin sinopsis',
            genres: (td.genres || []).map(g => g.name).slice(0, 3).join(' • '),
            trailer_key: ytKey,
            backdrop: td.backdrop_path ? ('https://image.tmdb.org/t/p/w780' + td.backdrop_path) : '',
            poster: td.poster_path ? ('https://image.tmdb.org/t/p/w500' + td.poster_path) : ''
          });
        }).catch(() => {
          if (sEl) sEl.textContent = 'Error al cargar';
          if (vBox) vBox.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#64748b;">Tráiler no disponible</div>';
        });
    });
}

function closeKopPreview() {
  const p = document.getElementById("kop-preview");
  if (p) p.classList.remove("open");
  const vBox = document.getElementById("kop-preview-video-box");
  if (vBox) vBox.innerHTML = "";
}

function executeKopSearchFromPreview() {
  const title = kopCurrentPreviewTitle;
  closeKopPreview();
  if (title) {
    executeKopSearch(title);
  }
}
function openKopSheet(filterKey) {
  kopSheetActive = filterKey;
  const sheet = document.getElementById('kop-sheet');
  const titleEl = document.getElementById('kop-sheet-title');
  const listEl = document.getElementById('kop-sheet-list');
  const cfg = KOP_OPTIONS[filterKey];
  if (!cfg || !sheet) return;

  if (titleEl) {
    titleEl.innerHTML = `<span>${cfg.title}</span> <span style="font-size:0.75rem; color:#fde68a; background:rgba(69,26,3,0.75); border:1px solid rgba(252,211,77,0.38); padding:3px 8px; border-radius:12px; font-weight:600;">${cfg.items.length} opciones ↕</span>`;
  }

  let html = '';
  const curVal = kopState[filterKey];
  cfg.items.forEach(it => {
    const isSelected = curVal === it.id;
    html += `
      <div class="kop-sheet-item ${isSelected ? 'selected' : ''}" onclick="selectKopFilter('${filterKey}', '${it.id}', '${it.label.replace(/'/g, "\\'")}')">
        <span>${it.label}</span>
        ${isSelected ? '<span class="kop-sheet-check">✓</span>' : ''}
      </div>
    `;
  });
  if (listEl) {
    listEl.innerHTML = html;
    listEl.scrollTop = 0;
  }
  sheet.classList.add('open');
}

function closeKopSheet() {
  const sheet = document.getElementById('kop-sheet');
  if (sheet) sheet.classList.remove('open');
  kopSheetActive = null;
}

function selectKopFilter(filterKey, id, label) {
  kopState[filterKey] = id;
  const lblEl = document.getElementById('kop-label-' + filterKey);
  if (lblEl) {
    if (filterKey === 'genre' && id === 'all') {
      lblEl.textContent = 'Por Defecto';
    } else if (filterKey === 'provider' && id === 'all') {
      lblEl.textContent = 'Plataformas';
    } else {
      const cleanLabel = label.replace(/^[^\\w\\s\\u00C0-\\u017F\\+]+/, '').trim();
      lblEl.textContent = cleanLabel || label;
    }
  }
  const btnEl = document.getElementById('kop-btn-' + filterKey);
  if (btnEl) {
    if (id !== 'all' && !(id === 'movie' && filterKey === 'type') && !(id === 'popular' && filterKey === 'catalog')) {
      btnEl.classList.add('active');
    } else {
      btnEl.classList.remove('active');
    }
  }
  closeKopSheet();

  kopCurrentPage = 1;
  kopHasMore = true;
  kopLoadedIds.clear();
  const m = document.getElementById('kop-modal');
  if (m) m.scrollTop = 0;
  loadKopCatalog(false);
}

function handleKopBackNav() { window.location.href = "/"; }

document.addEventListener('DOMContentLoaded', () => {
  setupSuggest();
  initKopScrollListeners();
  initKopGridInteractions();
  const urlParams = new URLSearchParams(window.location.search);
  const q = urlParams.get('q');
  if (!q || !q.trim()) {
    setTimeout(openKopModal, 3200);
  }
});
</script>


    
    




<link rel="stylesheet" href="/kop_series.css?v=1791929064">
</head><body>
<div id="toast"></div>
<!-- === KOP NETFLIX INTRO START === -->
<style>
#kop-nf-intro {
  position: fixed !important; inset: 0 !important; z-index: 999999 !important;
  background: #000 !important; display: flex; align-items: center;
  justify-content: center; overflow: hidden; perspective: 1000px;
  user-select: none; will-change: opacity; opacity: 1;
  transition: opacity 0.6s cubic-bezier(0.22, 1, 0.36, 1);
}
#kop-nf-intro.knf-fadeout { opacity: 0 !important; pointer-events: none !important; }
.knf-ambient {
  position: absolute; width: 90vw; height: 90vw; max-width: 520px; max-height: 520px;
  border-radius: 50%; pointer-events: none; opacity: 0;
  will-change: transform, opacity; backface-visibility: hidden;
  background: radial-gradient(circle, rgba(245,158,11,0.22) 0%, rgba(225,29,72,0.09) 42%, transparent 70%);
}
.knf-flare {
  position: absolute; width: 130vw; height: 2.5px; z-index: 6; pointer-events: none;
  opacity: 0; will-change: transform, opacity; backface-visibility: hidden;
  background: linear-gradient(90deg, transparent 0%, #e11d48 18%, #f59e0b 35%, #fffbeb 50%, #f59e0b 65%, #e11d48 82%, transparent 100%);
}
.knf-stage {
  position: relative; z-index: 5; display: flex !important;
  flex-direction: column !important; align-items: center !important;
  justify-content: center !important; transform-style: preserve-3d;
  will-change: transform, opacity; backface-visibility: hidden; opacity: 0;
}
.knf-word-row {
  display: flex !important; flex-direction: row !important; align-items: center !important;
  justify-content: center !important; gap: clamp(2px, 0.8vw, 8px); transform-style: preserve-3d;
}
.knf-space { width: clamp(14px, 4vw, 30px); }
.knf-ch {
  display: inline-block !important; font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important; font-size: clamp(3rem, 13vw, 6.2rem) !important;
  line-height: 1.05 !important; color: transparent !important;
  background: linear-gradient(180deg, #fffbeb 0%, #fde68a 30%, #f59e0b 68%, #92400e 100%) !important;
  -webkit-background-clip: text !important; background-clip: text !important;
  text-shadow: 0 4px 22px rgba(245, 158, 11, 0.4);
  opacity: 0; will-change: transform, opacity; backface-visibility: hidden;
}
.knf-sub-cin {
  font-family: 'Plus Jakarta Sans', sans-serif !important; font-weight: 800 !important;
  font-size: clamp(0.8rem, 3vw, 1.22rem) !important; color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important; margin: 12px -0.72em 0 0 !important;
  letter-spacing: 0.72em !important; opacity: 0;
  will-change: transform, opacity; backface-visibility: hidden;
  text-shadow: 0 0 14px rgba(251, 191, 36, 0.75) !important;
}
.knf-beams-box {
  position: absolute; inset: 0; z-index: 8; pointer-events: none;
  display: flex; align-items: center; justify-content: center; overflow: hidden;
}
.knf-beam {
  position: absolute; width: 6px; height: 120vh; border-radius: 99px;
  opacity: 0; will-change: transform, opacity; backface-visibility: hidden;
}

/* Coreografía 100% GPU (Solo transform3d y opacity = 120 FPS reales) */
#kop-nf-intro.knf-run .knf-ambient { animation: knfAmb 3.2s ease-out forwards; }
#kop-nf-intro.knf-run .knf-flare-off { animation: knfFlr 1.2s cubic-bezier(0.16, 1, 0.3, 1) 0.23s forwards; }
#kop-nf-intro.knf-run .knf-stage { animation: knfDolly 2.65s cubic-bezier(0.62, 0, 0.12, 1) forwards; }
#kop-nf-intro.knf-run .knf-ch {
  animation: knfCh 0.62s cubic-bezier(0.16, 1, 0.3, 1) calc(0.23s + var(--d) * 0.038s) forwards;
}
#kop-nf-intro.knf-run .knf-sub-cin {
  animation: knfSubG 1.95s cubic-bezier(0.16, 1, 0.3, 1) 0.48s forwards;
}
#kop-nf-intro.knf-run .knf-beam {
  animation: knfBeamFly 1.55s cubic-bezier(0.5, 0, 0.15, 1) calc(1.62s + var(--bd)) forwards;
}

@keyframes knfAmb {
  0%, 8% { opacity: 0; transform: scale3d(0.4, 0.4, 1); }
  22%, 65% { opacity: 1; transform: scale3d(1.15, 1.15, 1); }
  100% { opacity: 0; transform: scale3d(1.7, 1.7, 1); }
}
@keyframes knfFlr {
  0% { opacity: 0; transform: scale3d(0, 1, 1); }
  18% { opacity: 1; transform: scale3d(1, 1.4, 1); }
  45% { opacity: 0.7; transform: scale3d(1.1, 1, 1); }
  100% { opacity: 0; transform: scale3d(0.2, 0.5, 1); }
}
@keyframes knfCh {
  0% { opacity: 0; transform: translate3d(0, 16px, -110px) rotateY(-55deg) scale3d(0.55, 0.55, 1); }
  65% { opacity: 1; transform: translate3d(0, -1px, 10px) rotateY(6deg) scale3d(1.03, 1.03, 1); }
  100% { opacity: 1; transform: translate3d(0, 0, 0) rotateY(0deg) scale3d(1, 1, 1); }
}
@keyframes knfSubG {
  0% { opacity: 0; transform: translate3d(0, 10px, 0) scale3d(0.65, 1, 1); }
  24% { opacity: 1; transform: translate3d(0, 0, 0) scale3d(1, 1, 1); }
  78% { opacity: 1; transform: translate3d(0, 0, 0) scale3d(1.06, 1.06, 1); }
  100% { opacity: 0; transform: translate3d(0, -6px, 0) scale3d(1.35, 1.35, 1); }
}
@keyframes knfDolly {
  0%, 10% { opacity: 1; transform: scale3d(0.92, 0.92, 1); }
  66% { opacity: 1; transform: scale3d(1.08, 1.08, 1); }
  88% { opacity: 0; transform: scale3d(4.4, 2.9, 1); }
  100% { opacity: 0; transform: scale3d(5.6, 3.5, 1); }
}
@keyframes knfBeamFly {
  0% { opacity: 0; transform: translate3d(var(--x0), 0, 0) scale3d(0.3, 0.35, 1); }
  28% { opacity: var(--op); transform: translate3d(var(--x1), 0, 0) scale3d(var(--sw), 0.95, 1); }
  68% { opacity: var(--op); transform: translate3d(var(--x2), 0, 0) scale3d(calc(var(--sw) * 1.4), 1.15, 1); }
  100% { opacity: 0; transform: translate3d(var(--x3), 0, 0) scale3d(calc(var(--sw) * 2.0), 1.25, 1); }
}
</style>
<div id="kop-nf-intro">
  <div class="knf-ambient"></div>
  
  <div class="knf-stage">
    <div class="knf-word-row">
      <span class="knf-ch" style="--d:0"><b>T</b></span>
      <span class="knf-ch" style="--d:1"><b>H</b></span>
      <span class="knf-ch" style="--d:2"><b>E</b></span>
      <span class="knf-space"></span>
      <span class="knf-ch" style="--d:3"><b>K</b></span>
      <span class="knf-ch" style="--d:4"><b>O</b></span>
      <span class="knf-ch" style="--d:5"><b>P</b></span>
    </div>
    <div class="knf-sub-cin"><i>CINEMA</i></div>
  </div>
  <div class="knf-beams-box" id="knf-beams-box"></div>
  <button type="button" onclick="endKopIntro(event)" style="position:absolute;bottom:26px;right:22px;z-index:30;background:rgba(20,16,10,0.8);border:1px solid rgba(253,230,138,0.35);color:#fde68a;font-size:0.74rem;font-weight:700;padding:7px 15px;border-radius:20px;">SALTAR ✕</button>
</div>

<script>
(function(){
  var el = document.getElementById('kop-nf-intro');
  var box = document.getElementById('knf-beams-box');
  if(!el || !box) return;
  if(location.search.indexOf('q=') !== -1){ el.style.display = 'none'; return; }

  // Pre-construir 30 rayos GPU una sola vez antes de arrancar (0 lag durante la animación)
  var cols = ['#e11d48','#fbbf24','#fffbeb','#f59e0b','#d97706','#fb7185','#fde68a','#b45309'];
  var frag = document.createDocumentFragment();
  for(var i=0; i<30; i++){
    var d = document.createElement('div');
    d.className = 'knf-beam';
    var side = (i % 2 === 0) ? 1 : -1;
    var norm = (Math.floor(i / 2) + 0.5) / 15; // de 0.03 a 0.97
    var x0 = (side * norm * 18).toFixed(1) + 'vw';
    var x1 = (side * norm * 28).toFixed(1) + 'vw';
    var x2 = (side * Math.pow(norm, 0.85) * 48).toFixed(1) + 'vw';
    var x3 = (side * (12 + Math.pow(norm, 0.8) * 68)).toFixed(1) + 'vw';
    var sw = (0.45 + (i % 4) * 0.35).toFixed(2);
    var op = (0.65 + (i % 3) * 0.15).toFixed(2);
    var bd = ((norm * 0.14)).toFixed(3) + 's';
    var c = cols[i % cols.length];
    d.style.cssText = '--x0:' + x0 + ';--x1:' + x1 + ';--x2:' + x2 + ';--x3:' + x3 + ';--sw:' + sw + ';--op:' + op + ';--bd:' + bd + ';background:linear-gradient(180deg,transparent 0%,' + c + ' 22%,#fffbeb 50%,' + c + ' 78%,transparent 100%);';
    frag.appendChild(d);
  }
  box.appendChild(frag);

  var audio = new Audio("data:audio/mp3;base64,SUQzBAAAAAN9dlRQRTEAAAAJAAADTmV0ZmxpeABUSVQyAAAAIQAAA05ldGZsaXggTmV3IExvZ28gQW5pbWF0aW9uIDIwMTkAVERSQwAAAAoAAAMyMDE5MDIwNgBUWFhYAAAGSwAAA2Rlc2NyaXB0aW9uAFNVQlNDUklCRTogaHR0cDovL2JpdC5seS8yOXFCVXQ3CgpBYm91dCBOZXRmbGl4OgpOZXRmbGl4IGlzIHRoZSB3b3JsZCdzIGxlYWRpbmcgaW50ZXJuZXQgZW50ZXJ0YWlubWVudCBzZXJ2aWNlIHdpdGggMTMwIG1pbGxpb24gbWVtYmVyc2hpcHMgaW4gb3ZlciAxOTAgY291bnRyaWVzIGVuam95aW5nIFRWIHNlcmllcywgZG9jdW1lbnRhcmllcyBhbmQgZmVhdHVyZSBmaWxtcyBhY3Jvc3MgYSB3aWRlIHZhcmlldHkgb2YgZ2VucmVzIGFuZCBsYW5ndWFnZXMuIE1lbWJlcnMgY2FuIHdhdGNoIGFzIG11Y2ggYXMgdGhleSB3YW50LCBhbnl0aW1lLCBhbnl3aGVyZSwgb24gYW55IGludGVybmV0LWNvbm5lY3RlZCBzY3JlZW4uIE1lbWJlcnMgY2FuIHBsYXksIHBhdXNlIGFuZCByZXN1bWUgd2F0Y2hpbmcsIGFsbCB3aXRob3V0IGNvbW1lcmNpYWxzIG9yIGNvbW1pdG1lbnRzLgoKQ29ubmVjdCB3aXRoIE5ldGZsaXggT25saW5lOgpWaXNpdCBOZXRmbGl4IFdFQlNJVEU6IGh0dHA6Ly9uZmx4Lml0LzI5QmNXYjUKTGlrZSBOZXRmbGl4IEtpZHMgb24gRkFDRUJPT0s6IGh0dHA6Ly9iaXQubHkvTmV0ZmxpeEZhbWlseQpMaWtlIE5ldGZsaXggb24gRkFDRUJPT0s6IGh0dHA6Ly9iaXQubHkvMjlra0F0TgpGb2xsb3cgTmV0ZmxpeCBvbiBUV0lUVEVSOiBodHRwOi8vYml0Lmx5LzI5Z3N3cWQKRm9sbG93IE5ldGZsaXggb24gSU5TVEFHUkFNOiBodHRwOi8vYml0Lmx5LzI5b080VVAKRm9sbG93IE5ldGZsaXggb24gVFVNQkxSOiBodHRwOi8vYml0Lmx5LzI5a2tlbVQKCk5ldGZsaXggTmV3IExvZ28gQW5pbWF0aW9uIDIwMTkKaHR0cDovL3lvdXR1YmUuY29tL25ldGZsaXgAVFhYWAAABkgAAANzeW5vcHNpcwBTVUJTQ1JJQkU6IGh0dHA6Ly9iaXQubHkvMjlxQlV0NwoKQWJvdXQgTmV0ZmxpeDoKTmV0ZmxpeCBpcyB0aGUgd29ybGQncyBsZWFkaW5nIGludGVybmV0IGVudGVydGFpbm1lbnQgc2VydmljZSB3aXRoIDEzMCBtaWxsaW9uIG1lbWJlcnNoaXBzIGluIG92ZXIgMTkwIGNvdW50cmllcyBlbmpveWluZyBUViBzZXJpZXMsIGRvY3VtZW50YXJpZXMgYW5kIGZlYXR1cmUgZmlsbXMgYWNyb3NzIGEgd2lkZSB2YXJpZXR5IG9mIGdlbnJlcyBhbmQgbGFuZ3VhZ2VzLiBNZW1iZXJzIGNhbiB3YXRjaCBhcyBtdWNoIGFzIHRoZXkgd2FudCwgYW55dGltZSwgYW55d2hlcmUsIG9uIGFueSBpbnRlcm5ldC1jb25uZWN0ZWQgc2NyZWVuLiBNZW1iZXJzIGNhbiBwbGF5LCBwYXVzZSBhbmQgcmVzdW1lIHdhdGNoaW5nLCBhbGwgd2l0aG91dCBjb21tZXJjaWFscyBvciBjb21taXRtZW50cy4KCkNvbm5lY3Qgd2l0aCBOZXRmbGl4IE9ubGluZToKVmlzaXQgTmV0ZmxpeCBXRUJTSVRFOiBodHRwOi8vbmZseC5pdC8yOUJjV2I1Ckxpa2UgTmV0ZmxpeCBLaWRzIG9uIEZBQ0VCT09LOiBodHRwOi8vYml0Lmx5L05ldGZsaXhGYW1pbHkKTGlrZSBOZXRmbGl4IG9uIEZBQ0VCT09LOiBodHRwOi8vYml0Lmx5LzI5a2tBdE4KRm9sbG93IE5ldGZsaXggb24gVFdJVFRFUjogaHR0cDovL2JpdC5seS8yOWdzd3FkCkZvbGxvdyBOZXRmbGl4IG9uIElOU1RBR1JBTTogaHR0cDovL2JpdC5seS8yOW9PNFVQCkZvbGxvdyBOZXRmbGl4IG9uIFRVTUJMUjogaHR0cDovL2JpdC5seS8yOWtrZW1UCgpOZXRmbGl4IE5ldyBMb2dvIEFuaW1hdGlvbiAyMDE5Cmh0dHA6Ly95b3V0dWJlLmNvbS9uZXRmbGl4AFRYWFgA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APAggAAGAAAAAAAAAPAggAAGAAAAAAAAAPAggAAGAAAAAAAAAPAggAAGAAAAAAAAAPAggAAGAAAAwL0mJTT5BQAA8H6AAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAAAAAAAA8CCAAAYAAPD/t18HAgAAAACC/K0HuSwCAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYEGAAAgAUBBgAAYEGAAQAAWBBgAAAAFgQYAACABQEGAABgQYABAABYEGAAAAAWBBgAAIAFAQYAAGBBgAEAAFgQYAAAABYCiW1aBi3H5CoAAAAASUVORK5CYIIAAAAAAAAAAAAA//uUAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAASW5mbwAAAA8AAACiAAD0gAAEBwkMDxEUFRkcHSAkJSgqLTAyNTg6PT5BRUZJS05RU1ZZW15fYmZnam1vcnR3enx/goOHiIuOkJOVmJudoKOkqKmsr7G0t7m8vsHExcnKzdDS1dja3d/i5ebq7e7x8/b5+/4AAAAATGF2YzYzLjEuAAAAAAAAAAAAAAAAJATgAAAAAAAA9IC0MGwSAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA//uUZAAP8AAAaQAAAAgAAA0gAAABAAABpAAAACAAADSAAAAETEFNRTQuMFVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVMQU1FNC4wVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV//uUZFGP8AAAaQAAAAgAAA0gAAABAAABpAAAACAAADSAAAAEVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVMQU1FNC4wVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV//uUZFGP8AAAaQAAAAgAAA0gAAABAAABpAAAACAAADSAAAAEVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVMQU1FNC4wVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV//uUZFGP8AAAaQAAAAgAAA0gAAABAAABpAAAACAAADSAAAAEVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVMQU1FNC4wVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV//uUZFGP8AAAaQAAAAgAAA0gAAABAAABpAAAACAAADSAAAAEVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVMQU1FNC4wVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVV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");
  var started = false, tFade = null, tEnd = null, vInterval = null;

  window.endKopIntro = function(e){
    if(e) e.stopPropagation();
    clearTimeout(tFade); clearTimeout(tEnd); clearInterval(vInterval);
    try { audio.pause(); } catch(err){}
    if(el){
      el.classList.add('knf-fadeout');
      setTimeout(function(){ el.style.display = 'none'; }, 600);
    }
  };

  function runGpuShow(){
    if(started) return;
    started = true;
    el.classList.remove('knf-fadeout', 'knf-run');
    void el.offsetWidth;
    el.classList.add('knf-run');

    vInterval = setInterval(function(){
      if(audio && !audio.paused && audio.currentTime >= 2.65){
        var r = Math.max(0, (3.80 - audio.currentTime) / 1.15);
        audio.volume = Math.min(1, Math.max(0, r * r));
      }
    }, 50);

    tFade = setTimeout(function(){ el.classList.add('knf-fadeout'); }, 3180);
    tEnd = setTimeout(function(){ window.endKopIntro(); }, 3800);
  }

  document.addEventListener('DOMContentLoaded', function(){
    audio.currentTime = 0; audio.volume = 1.0;
    var p = audio.play();
    if(p && p.then){
      p.then(runGpuShow).catch(function(){
        runGpuShow();
        var unlock = function(){ audio.play().catch(function(){}); };
        document.addEventListener('touchstart', unlock, {once:true, passive:true});
        document.addEventListener('click', unlock, {once:true});
      });
    } else { runGpuShow(); }
  });
})();
</script>
<!-- === KOP NETFLIX INTRO END === -->











<div id="search-progress-bar" class="search-progress-bar"></div>

<div id="kop-search-results-view" style="{% if not query %}display:none;{% endif %}">
<div class="kop-header-bar">
  <button type="button" id="kop-back-btn" class="kop-back-btn" onclick="handleKopBackNav()" title="Volver a The Kop Cinema" aria-label="Volver atrás">
    <svg class="kop-back-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
      <line x1="19" y1="12" x2="5" y2="12"></line>
      <polyline points="12 19 5 12 12 5"></polyline>
    </svg>
    <span class="kop-back-text">Atrás</span>
  </button>

  <div class="kop-header-center">
    <button type="button" class="kop-brand-btn" onclick="window.location.href=\'/\'" title="Abrir The Kop Cinema">
      <div class="kop-logo-text">
        <span class="kop-word-the-kop">THE KOP</span>
        <span class="kop-word-cinema">CINEMA</span>
      </div>
    </button>
  </div>

  <div class="kop-header-spacer"></div>
</div>

{% if query %}
<div class="search-view-ai-bar" style="margin-bottom: 14px; width: 100%;">
  <button type="button" id="gemini-btn" class="gemini-btn" onclick="openGeminiModal()" title="J.A.R.V.I.S AI (Recomendaciones, duración, actores)" style="width: 100%; height: 46px; border-radius: 12px; font-size: 0.95rem; justify-content: center;">
    <svg class="gemini-icon" viewBox="0 0 24 24" fill="none" style="width: 22px; height: 22px;">
      <path d="M12 2L14.4 9.6L22 12L14.4 14.4L12 22L9.6 14.4L2 12L9.6 9.6L12 2Z" fill="url(#gemini-star-grad-py)" />
      <defs>
        <linearGradient id="gemini-star-grad-py" x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          <stop stop-color="#93bbfc" />
          <stop offset="0.55" stop-color="#818cf8" />
          <stop offset="1" stop-color="#9f7aea" />
        </linearGradient>
      </defs>
    </svg>
    <span class="gemini-btn-text" style="display: inline; font-size: 0.92rem; font-weight: 700; letter-spacing: 0.5px;">J.A.R.V.I.S AI (Recomendaciones, reparto y análisis)</span>
  </button>
</div>
{% endif %}

<div id="search-skeleton-container" class="skeleton-screen" style="display:none;">
  <div class="kop-vip-loader">
    <div class="kop-vip-hero-card">
      <div class="kop-vip-poster-wrap" id="vip-load-poster-box">
        <div class="kop-vip-poster-fallback">🎬</div>
      </div>
      <div class="kop-vip-title" id="vip-load-title">Buscando Película...</div>
      <div class="kop-vip-badges">
        <span class="kop-vip-badge" id="vip-load-year" style="display:none;"></span>
        <span class="kop-vip-badge" id="vip-load-rating" style="display:none;"></span>
        <span class="kop-vip-badge">✨ Sala VIP</span>
      </div>
      <div class="kop-vip-bar-bg">
        <div class="kop-vip-bar-fill" id="vip-load-bar"></div>
      </div>
      <div class="kop-vip-steps">
        <div class="kop-vip-step active" id="vip-step-1">
          <span class="kop-step-icon" id="vip-ico-1"><span class="kop-step-spinner"></span></span>
          <span>⚡ Verificando caché Instant RD (DMM)...</span>
        </div>
        <div class="kop-vip-step" id="vip-step-2">
          <span class="kop-step-icon" id="vip-ico-2">⏳</span>
          <span>🇲🇽 Buscando audio Latino (Latam & Cinecalidad)...</span>
        </div>
        <div class="kop-vip-step" id="vip-step-3">
          <span class="kop-step-icon" id="vip-ico-3">⏳</span>
          <span>🧲 Rastreando semillas P2P (TPB, YTS, Nyaa)...</span>
        </div>
        <div class="kop-vip-step" id="vip-step-4">
          <span class="kop-step-icon" id="vip-ico-4">⏳</span>
          <span>💬 Sincronizando subtítulos en Español (.SRT)...</span>
        </div>
      </div>
    </div>
  </div>
</div>

{% if query %}
<div id="main-search-content">

{% if meta.found %}
<div class="movie-hero">
  {% if meta.poster_url %}
  <img src="{{ meta.poster_url }}" alt="Poster">
  {% endif %}
  <div class="hero-info">
    <div class="hero-title">{{ meta.title_latino }}</div>
    <div class="hero-orig">Original: {{ meta.title_orig }}</div>
    {% if meta.year %}<div class="hero-year">{{ meta.year }}</div>{% endif %}
    {% if meta.overview %}<div class="hero-desc">{{ meta.overview }}</div>{% endif %}
    <div class="hc-btns">
      <button type="button" onclick="kopSmartPlay()" style="background:#f59e0b;color:#000;">⚡ Smart Play</button>
      <button type="button" id="hero-wl-btn" onclick="kopToggleHeroWatchlist()">❤️ Guardar</button>
      {% if meta.cast or meta.saga %}
      <button type="button" onclick="const d=document.getElementById('hc-box');if(d)d.style.display=d.style.display==='block'?'none':'block';" style="border-color:#a855f7;color:#c084fc;">🎭 Actores ({{ meta.cast|length }}) ▾</button>
      {% endif %}
    </div>
  </div>
</div>
{% if meta.cast or meta.saga %}
<div id="hc-box" class="sub-vertical-menu" style="margin:-6px 0 14px;max-height:210px;">
  <div class="hc-grid">
    {% for c in meta.cast %}
    <a href="/actor/{{ c.id }}" class="hc-item">{% if c.photo %}<img src="{{ c.photo }}">{% endif %}<span><b>{{ c.name }}</b>{% if c.role == 'Director' %} 🎬{% endif %}</span></a>
    {% endfor %}
  </div>
  {% for sg in meta.saga %}
  <a href="/?q={{ sg.title | urlencode }}" class="hc-saga">🎞️ {{ sg.title }} ({{ sg.year }})</a>
  {% endfor %}
</div>
{% endif %}
{% endif %}
<!-- HTML SERIES EXPLORER -->
        <div id="media-trailer-container" style="display: {% if meta.trailer_key %}block{% else %}none{% endif %}; margin: 14px 0 18px 0;">
        <div style="position: relative; padding-bottom: 56.25%; height: 0; overflow: hidden; border-radius: 16px; border: 1px solid rgba(253, 230, 138, 0.25); background: #080705; box-shadow: 0 10px 26px -8px rgba(0, 0, 0, 0.85);">
            <iframe id="trailer-iframe" {% if meta.trailer_key %}src="https://www.youtube.com/embed/{{ meta.trailer_key }}?rel=0"{% endif %} referrerpolicy="strict-origin-when-cross-origin" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; border: 0;" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowfullscreen></iframe>
        </div>
    </div>
    {% if meta.alt_list %}<div style="margin:-2px 0 14px 0;display:flex;gap:6px;overflow-x:auto;padding-bottom:4px;">{% for al in meta.alt_list %}<a href="/?q={{ query | urlencode }}&type={{ al.type }}&tmdb_id={{ al.id }}&picked=1" class="kop-amber-btn" style="flex-shrink:0;display:inline-flex;padding:7px 11px;font-size:0.75rem;text-decoration:none;border-radius:10px;">{% if al.type == 'tv' %}📺 {{ al.title }}{% else %}🎬 {{ al.title }}{% endif %}</a>{% endfor %}</div>{% endif %}<div id="series-explorer" data-media-type="{{ meta.media_type or 'movie' }}" data-tmdb-id="{{ meta.tmdb_id or '' }}" data-imdb-id="{{ meta.imdb_id or '' }}" data-series-title="{{ meta.title_orig or meta.title_latino or query }}" style="display: none;">
        <h3 style="color: white; font-size: 1.1rem; margin-bottom: 12px; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Temporadas</h3>
        <div id="seasons-carousel" class="carousel-container"></div>
        <h3 id="episodes-title" style="color: white; font-size: 1.1rem; margin: 15px 0 12px 0; display: none; font-family: 'Bebas Neue', sans-serif; letter-spacing: 1px;">Episodios</h3>
        <div id="episodes-carousel" class="carousel-container"></div>
    </div>
<div class="section-title">🌐 Abrir en Portales Oficiales</div>
<div class="grid-cards">
  <div class="ext-btn-card">
    <div>
      <div class="ext-site">DonTorrent</div>
      <div class="ext-query">Buscar: "{{ target_es }}"</div>
    </div>
    <div class="portal-badges-row">
      <form class="ext-form" action="{{ active_dontorrent or 'https://dontorrent.supply' }}/buscar" method="POST" target="_blank">
        <input type="hidden" name="valor" value="{{ target_es }}">
        <input type="hidden" name="Buscar" value="Buscar">
        <button type="submit" class="ext-badge">DonTorrent →</button>
      </form>
      <form class="ext-form" action="{{ active_dontorrent or 'https://dontorrent.supply' }}/buscar" method="POST" target="_blank">
        <input type="hidden" name="valor" value="{{ target_es }} 1080 multi">
        <input type="hidden" name="Buscar" value="Buscar">
        <button type="submit" class="ext-badge-multi">⭐ 1080 Multi →</button>
      </form>
    </div>
  </div>

  <div class="ext-btn-card">
    <div>
      <div class="ext-site">GranTorrent</div>
      <div class="ext-query">Buscar: "{{ target_es }}"</div>
    </div>
    <div class="portal-badges-row">
      <a class="ext-badge" href="https://grantorrent.net/?s={{ target_es | urlencode }}" target="_blank">GranTorrent →</a>
      <a class="ext-badge-multi" href="https://grantorrent.net/?s={{ (target_es ~ ' 1080 multi') | urlencode }}" target="_blank">⭐ 1080 Multi →</a>
    </div>
  </div>

  <div class="ext-btn-card">
    <div>
      <div class="ext-site">Mega-MKV (MEGA)</div>
      <div class="ext-query">Buscar: "{{ target_es }}"</div>
    </div>
    <div class="portal-badges-row">
      <a class="ext-badge" href="https://mega-mkv.com/?s={{ target_es | urlencode }}" target="_blank">Mega-MKV →</a>
      <a class="ext-badge-multi" href="https://mega-mkv.com/?s={{ (target_es ~ ' 1080 multi') | urlencode }}" target="_blank">⭐ 1080 Multi →</a>
    </div>
  </div>

  <div class="ext-btn-card">
    <div>
      <div class="ext-site">EXT Torrents</div>
      <div class="ext-query">Buscar: "{{ target_en }}"</div>
    </div>
    <div class="portal-badges-row">
      <a class="ext-badge" href="https://ext.to/browse/?q={{ target_en | urlencode }}" target="_blank">EXT.to →</a>
      <a class="ext-badge-multi" href="https://ext.to/browse/?q={{ (target_en ~ ' 1080 multi') | urlencode }}" target="_blank">⭐ 1080 Multi →</a>
    </div>
  </div>

  <div class="ext-btn-card">
    <div>
      <div class="ext-site">BT4G (DHT)</div>
      <div class="ext-query">Buscar: "{{ target_en }}"</div>
    </div>
    <div class="portal-badges-row">
      <a class="ext-badge" href="https://bt4gprx.com/search?q={{ target_en | urlencode }}&category=movie" target="_blank">BT4G →</a>
      <a class="ext-badge-multi" href="https://bt4gprx.com/search?q={{ (target_en ~ ' 1080 multi') | urlencode }}&category=movie" target="_blank">⭐ 1080 Multi →</a>
    </div>
  </div>

  <div class="ext-btn-card">
    <div>
      <div class="ext-site">MejorTorrent</div>
      <div class="ext-query">Buscar: "{{ target_es }}"</div>
    </div>
    <div class="portal-badges-row">
      <form class="ext-form" action="https://mejortorrent.wtf/busqueda" method="GET" target="_blank">
        <input type="hidden" name="q" value="{{ target_es }}">
        <button type="submit" class="ext-badge">MejorTorrent →</button>
      </form>
      <form class="ext-form" action="https://mejortorrent.wtf/busqueda" method="GET" target="_blank">
        <input type="hidden" name="q" value="{{ target_es }} 1080 multi">
        <button type="submit" class="ext-badge-multi">⭐ 1080 Multi →</button>
      </form>
    </div>
  </div>
</div>

<form class="search-bar" onsubmit="return openPortalMagnetBar(event)" style="margin: 14px 0 18px 0;">
  <div class="search-wrapper">
    <input type="text" id="portal-magnet-inp" class="search-inp" placeholder="Pegar enlace magnet:? aquí..." autocomplete="off" oninput="const b=document.getElementById('portal-magnet-clear');if(b)b.style.display=this.value?'block':'none';">
    <button type="button" id="portal-magnet-clear" class="search-clear-btn" onclick="const i=document.getElementById('portal-magnet-inp');if(i){i.value='';i.focus();}this.style.display='none';" title="Borrar texto">✕</button>
  </div>
  <button type="button" onclick="pasteAndOpenPortalMagnet()" style="padding:10px 14px;border-radius:10px;border:1px solid #38bdf8;background:#162035;color:#38bdf8;font-weight:bold;font-size:0.86rem;cursor:pointer;flex-shrink:0;">📋 Pegar</button>
  <button type="button" class="s" onclick="openPortalMagnetBar(event)">Ver</button>
</form>
<script>
async function pasteAndOpenPortalMagnet() {
  const inp = document.getElementById('portal-magnet-inp');
  const clr = document.getElementById('portal-magnet-clear');
  try {
    const txt = (await navigator.clipboard.readText() || '').trim();
    if (txt && inp) {
      inp.value = txt;
      if (clr) clr.style.display = 'block';
      openPortalMagnetBar();
      return;
    }
  } catch(e) {}
  if (inp) inp.focus();
  const t = document.getElementById('toast');
  if (t) { t.innerText = '📋 Mantén presionado el campo para pegar tu magnet'; t.style.display = 'block'; setTimeout(() => { t.style.display = 'none'; }, 3000); }
}
function openPortalMagnetBar(e) {
  if (e && e.preventDefault) { e.preventDefault(); e.stopPropagation(); }
  const inp = document.getElementById('portal-magnet-inp');
  const val = (inp ? inp.value : '').trim();
  if (!/^magnet:[?]/i.test(val)) {
    const t = document.getElementById('toast');
    if (t) {
      t.innerText = '⚠️ Pega un enlace magnet:? válido';
      t.style.display = 'block';
      setTimeout(() => { t.style.display = 'none'; }, 3000);
    }
    return false;
  }
  let mag = val + '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce';
  let title = 'Enlace Magnet Directo';
  try {
    const dn = new URLSearchParams(mag.split('?')[1] || '').get('dn');
    if (dn) title = decodeURIComponent(dn.replace(/[+]/g, ' '));
  } catch(err) {}
  openStreamMenu(mag, title, false, true);
  return false;
}
</script>
<div class="tabs-nav">
  <button type="button" id="tab-btn-dmm" class="tab-nav-btn {% if dmm_results|length > 0 %}active-dmm{% endif %}" onclick="switchSectionTab('dmm')">
    ⚡ Debrid Media Manager <span class="tab-count">{{ dmm_results|length }}</span>
  </button>
  <button type="button" id="tab-btn-direct" class="tab-nav-btn {% if dmm_results|length == 0 and direct_results|length > 0 %}active-direct{% endif %}" onclick="switchSectionTab('direct')">
    📁 Torrents Directos <span class="tab-count" id="direct-tab-count">{{ direct_results|length }}</span>
  </button>
  <button type="button" id="tab-btn-nyaa" class="tab-nav-btn {% if dmm_results|length == 0 and direct_results|length == 0 %}active-nyaa{% endif %}" onclick="switchSectionTab('nyaa')">
    🌸 Nyaa Anime <span class="tab-count" id="nyaa-tab-count">{{ nyaa_results|length }}</span>
  </button>
</div>

<div id="section-dmm" class="tab-content" style="display: {% if dmm_results|length > 0 %}block{% else %}none{% endif %};">
  <div class="section-title" style="color:#c084fc;">⚡ Debrid Media Manager ({{ dmm_results|length }})</div>
  <div class="filter-container">
    <button class="filter-btn filter-btn-instant_rd" style="border-color:#f59e0b; color:#fbbf24;" onclick="toggleFilter('instant_rd', 'section-dmm')">⚡ Solo Instant RD</button>
    <button class="filter-btn filter-btn-1080" onclick="toggleFilter('1080', 'section-dmm')">1080p</button>
    <button class="filter-btn multi filter-btn-multi" onclick="toggleFilter('multi', 'section-dmm')">⭐ Multi</button>
    <button class="filter-btn filter-btn-latino" style="border-color:#a855f7; color:#c084fc;" onclick="toggleFilter('latino', 'section-dmm')">🇲🇽 Latino</button><button class="filter-btn filter-btn-10bit" onclick="toggleFilter('10bit', 'section-dmm')">🎨 10bit</button><button class="filter-btn filter-btn-bluray" onclick="toggleFilter('bluray', 'section-dmm')">💿 BluRay</button><button class="filter-btn" onclick="kopSortCards('section-dmm','gb')">↕️ Menor GB</button>
  </div>

  {% if dmm_results %}
    {% for r in dmm_results %}
    <div class="torrent-card {% if r.is_multi %}highlight-multi{% endif %}" data-multi="{{ 'true' if r.is_multi else 'false' }}" data-latino="{{ 'true' if r.is_latino else 'false' }}" data-quality="{{ r.quality }}" data-instant="{{ 'true' if r.instant_rd else 'false' }}" style="border-color: rgba(168,85,247,0.35);">
      <div class="torrent-title">
        {% if r.instant_rd %}<span style="color:#fbbf24; margin-right:3px;">⚡</span>{% endif %}
        {% if r.is_multi %}<span style="color:#f59e0b; margin-right:3px;">⭐</span>{% endif %}
        {{ r.title }}
      </div>
      <div style="margin-bottom:8px; display:flex; flex-wrap:wrap; gap:4px; align-items:center;">
        <span class="badge" style="background:#9333ea; color:#fff; font-weight:bold;">Debrid Media Manager</span>
        {% if r.instant_rd %}
        <span class="badge" style="background:rgba(245,158,11,0.2); color:#fbbf24; border:1px solid rgba(245,158,11,0.4); font-weight:bold;">⚡ Instant RD</span>
        {% endif %}
        <span class="badge"><b>{{ r.quality }}</b></span>
        <span class="badge" style="{% if r.is_latino %}background:rgba(168,85,247,0.2); color:#c084fc; border:1px solid rgba(168,85,247,0.3);{% elif r.is_multi %}background:rgba(59,130,246,0.2); color:#93c5fd; border:1px solid rgba(59,130,246,0.3);{% endif %}">{{ r.audio }}</span>
        <span class="badge">{{ r.size }}</span>
        <span class="badge">Seeds: {{ r.seeds }}</span>
      </div>

      <div class="actions-row">
        <a class="btn-open" style="background:#f59e0b; color:#000;" href="/rd_download?hash={{ r.hash }}&magnet={{ r.detail_url | urlencode }}" target="_blank" title="Descargar o reproducir a alta velocidad vía Real-Debrid">
          ⚡ Alta Velocidad
        </a>
        <a class="btn-open" style="background:#2563eb; color:#fff;" href="{{ r.detail_url }}">
          🧲 Abrir magnet
        </a>

        {% if subtitles %}
        <button class="btn-sub-toggle" style="background:#1d4ed8; color:#fff;" onclick="toggleSubs('dmm-{{ loop.index }}')">
          🌩️ Yify ({{ subtitles|length }})
        </button>
        {% endif %}

        <button class="btn-subdivx" onclick="openSubdivxWithCopy('{{ sub_query }}')">
          🔍 SubDivX
        </button>
      </div>

      {% if subtitles %}
      <div id="subs-dmm-{{ loop.index }}" class="sub-vertical-menu">
        <div style="font-size:0.75rem; color:#60a5fa; margin-bottom:8px; font-weight:bold;">
          Subtítulos en Español disponibles para esta película:
        </div>
        {% for s in subtitles %}
        <div class="sub-item-card">
          <div class="sub-item-header">
            <span class="sub-item-uploader">Uploader: {{ s.uploader }}</span>
            <div style="display:flex;gap:5px;"><button type="button" class="sub-dl-btn" style="border:none;cursor:pointer;background:#3b82f6;color:#fff;" onclick="kopSelectSub('/sub_dl?url={{ s.link | urlencode }}', this)">🎯 Usar en Video</button><a class="sub-dl-btn" href="/sub_dl?url={{ s.link | urlencode }}" title="Descarga directa de subtítulo .SRT">Descargar .SRT</a></div>
          </div>
          <div class="sub-item-version">{{ s.version }}</div>
        </div>
        {% endfor %}
      </div>
      {% endif %}
    </div>
    {% endfor %}
  {% else %}
    <div style="background:#111827; border:1px solid #1e293b; border-radius:12px; padding:20px; text-align:center; color:#94a3b8; font-size:0.85rem;">
      No se encontraron torrents cacheados de esta película en Debrid Media Manager. Revisa la pestaña <b>Torrents Directos</b>.
    </div>
  {% endif %}
</div>

<div id="section-direct" class="tab-content" style="display: {% if dmm_results|length == 0 %}block{% else %}none{% endif %};">
  <div class="section-title" id="direct-section-title">⚡ Torrents Directos Sin Captchas ({{ direct_results|length }}){% if pending_search_id %}<span id="bg-poll-indicator" class="bg-poll-indicator"><span class="mini-spinner-dot"></span> Buscando fuentes adicionales...</span>{% endif %}</div>
  <div class="filter-container">
    <button class="filter-btn filter-btn-1080" onclick="toggleFilter('1080', 'section-direct')">1080p</button>
    <button class="filter-btn multi filter-btn-multi" onclick="toggleFilter('multi', 'section-direct')">⭐ Multi</button>
    <button class="filter-btn filter-btn-latino" style="border-color:#a855f7; color:#c084fc;" onclick="toggleFilter('latino', 'section-direct')">🇲🇽 Latino</button><button class="filter-btn filter-btn-10bit" onclick="toggleFilter('10bit', 'section-direct')">🎨 10bit</button><button class="filter-btn filter-btn-bluray" onclick="toggleFilter('bluray', 'section-direct')">💿 BluRay</button><button class="filter-btn" onclick="kopSortCards('section-direct','gb')">↕️ Menor GB</button><button class="filter-btn" onclick="kopSortCards('section-direct','seeds')">↕️ Más Seeds</button>
  </div>

  <div id="direct-cards-list">
  {% if direct_results %}
    {% for r in direct_results %}
    <div class="torrent-card {% if r.is_multi %}highlight-multi{% endif %}" data-multi="{{ 'true' if r.is_multi else 'false' }}" data-latino="{{ 'true' if r.is_latino else 'false' }}" data-quality="{{ r.quality }}">
      <div class="torrent-title">
        {% if r.is_multi %}<span style="color:#f59e0b; margin-right:3px;">⭐</span>{% endif %}
        {{ r.title }}
      </div>
      <div style="margin-bottom:8px; display:flex; flex-wrap:wrap; gap:4px; align-items:center;">
        <span class="badge badge-source" style="background:#10b981; color:#000; font-weight:bold;">{{ r.source }}</span>
        <span class="badge"><b>{{ r.quality }}</b></span>
        <span class="badge" style="{% if r.is_latino %}background:rgba(168,85,247,0.2); color:#c084fc; border:1px solid rgba(168,85,247,0.3);{% elif r.is_multi %}background:rgba(59,130,246,0.2); color:#93c5fd; border:1px solid rgba(59,130,246,0.3);{% endif %}">{{ r.audio }}</span>
        <span class="badge">{{ r.size }}</span>
        <span class="badge">Seeds: {{ r.seeds }}</span>
      </div>

      <div class="actions-row">
        {% if r.detail_url.startswith('magnet:') %}
        <a class="btn-open" style="background:#059669; color:#fff;" href="{{ r.detail_url }}">
          Descargar / Abrir
        </a>
        {% else %}
        <a class="btn-open" style="background:#059669; color:#fff;" href="/play?url={{ r.detail_url | urlencode }}&source={{ r.source }}">
          Descargar / Abrir
        </a>
        {% endif %}

        {% if subtitles %}
        <button class="btn-sub-toggle" style="background:#1d4ed8; color:#fff;" onclick="toggleSubsDirect({{ loop.index }})">
          🌩️ Yify ({{ subtitles|length }})
        </button>
        {% endif %}

        <button class="btn-subdivx" onclick="openSubdivxWithCopy('{{ sub_query }}')">
          🔍 SubDivX
        </button>
      </div>

      {% if subtitles %}
      <div id="subs-direct-{{ loop.index }}" class="sub-vertical-menu">
        <div style="font-size:0.75rem; color:#60a5fa; margin-bottom:8px; font-weight:bold;">
          Subtítulos en Español disponibles para esta película:
        </div>
        {% for s in subtitles %}
        <div class="sub-item-card">
          <div class="sub-item-header">
            <span class="sub-item-uploader">Uploader: {{ s.uploader }}</span>
            <div style="display:flex;gap:5px;"><button type="button" class="sub-dl-btn" style="border:none;cursor:pointer;background:#3b82f6;color:#fff;" onclick="kopSelectSub('/sub_dl?url={{ s.link | urlencode }}', this)">🎯 Usar en Video</button><a class="sub-dl-btn" href="/sub_dl?url={{ s.link | urlencode }}" title="Descarga directa de subtítulo .SRT">Descargar .SRT</a></div>
          </div>
          <div class="sub-item-version">{{ s.version }}</div>
        </div>
        {% endfor %}
      </div>
      {% endif %}

    </div>
    {% endfor %}
  {% else %}
    <div id="no-direct-msg" style="background:#111827; border:1px solid #1e293b; border-radius:12px; padding:20px; text-align:center; color:#94a3b8; font-size:0.85rem;">
      No se encontraron torrents directos para esta búsqueda. Revisa la pestaña Debrid Media Manager.
    </div>
  {% endif %}
  </div>
</div>

<div id="section-nyaa" class="tab-content" style="display: {% if dmm_results|length == 0 and direct_results|length == 0 %}block{% else %}none{% endif %};">
  <div class="section-title">🌸 Nyaa Anime ({{ nyaa_results|length }})</div>
  <div class="filter-container" style="flex-wrap:wrap;">
    <button class="filter-btn filter-btn-1080" onclick="toggleFilter('1080', 'section-nyaa')">1080p</button>
    <button class="filter-btn multi filter-btn-multi" style="border-color:#ec4899; color:#fbcfe8;" onclick="toggleFilter('multi', 'section-nyaa')">⭐ Multi / Dual</button><button class="filter-btn filter-btn-10bit" onclick="toggleFilter('10bit', 'section-nyaa')">🎨 10bit</button><button class="filter-btn filter-btn-bluray" onclick="toggleFilter('bluray', 'section-nyaa')">💿 BluRay</button>
    <button class="filter-btn" onclick="kopSortCards('section-nyaa','seeds')">↕️ Más Seeds</button>
    <button class="filter-btn" onclick="kopSortCards('section-nyaa','gb')">↕️ Menor GB</button>
  </div>
  <div id="nyaa-cards-list">
  {% if nyaa_results %}
    {% for r in nyaa_results %}
    <div class="torrent-card {% if r.is_multi %}highlight-multi{% endif %}" data-multi="{{ 'true' if r.is_multi else 'false' }}" data-quality="{{ r.quality }}" style="border-color: rgba(236,72,153,0.35);">
      <div class="torrent-title">
        {% if r.is_multi %}<span style="color:#f59e0b; margin-right:3px;">⭐</span>{% endif %}
        {{ r.title }}
      </div>
      <div style="margin-bottom:8px; display:flex; flex-wrap:wrap; gap:4px; align-items:center;">
        <span class="badge badge-source" style="background:#ec4899; color:#fff; font-weight:bold;">{{ r.source }}</span>
        <span class="badge"><b>{{ r.quality }}</b></span>
        <span class="badge" style="{% if r.is_multi %}background:rgba(236,72,153,0.2); color:#fbcfe8; border:1px solid rgba(236,72,153,0.3);{% endif %}">{{ r.audio }}</span>
        <span class="badge">{{ r.size }}</span>
        <span class="badge">Seeds: {{ r.seeds }}</span>
      </div>
      <div class="actions-row">
        {% if r.detail_url.startswith('magnet:') %}
        <a class="btn-open" style="background:#ec4899; color:#fff;" href="{{ r.detail_url }}">Descargar / Abrir</a>
        {% else %}
        <a class="btn-open" style="background:#ec4899; color:#fff;" href="/play?url={{ r.detail_url | urlencode }}&source={{ r.source }}">Descargar / Abrir</a>
        {% endif %}
      </div>
    </div>
    {% endfor %}
  {% else %}
    <div style="background:#111827; border:1px solid #1e293b; border-radius:12px; padding:20px; text-align:center; color:#94a3b8; font-size:0.85rem;">
      No se encontraron torrents en Nyaa para esta búsqueda.
    </div>
  {% endif %}
  </div>
</div>

</div><!-- /main-search-content -->

{% endif %}
{% if pending_search_id %}
<script>
(function pollExtraTorrents() {
  let attempts = 0;
  const timer = setInterval(() => {
    attempts++;
    fetch('/api/delayed_results?id={{ pending_search_id }}')
      .then(r => r.json())
      .then(data => {
        if (data.html && data.html.trim()) {
          const list = document.getElementById('direct-cards-list');
          const noMsg = document.getElementById('no-direct-msg');
          if (noMsg) noMsg.remove();
          if (list) {
            list.insertAdjacentHTML('beforeend', data.html);if(window.initPlayBtns)window.initPlayBtns();
          }
          const tabBadge = document.getElementById('direct-tab-count');
          const titleBadge = document.getElementById('direct-section-title');
          if (tabBadge) tabBadge.textContent = data.total_count;
          const pollSpan = document.getElementById('bg-poll-indicator');
          const pollHtml = pollSpan ? pollSpan.outerHTML : '';
          if (titleBadge) titleBadge.innerHTML = '⚡ Torrents Directos Sin Captchas (' + data.total_count + ') ' + (data.done ? '' : pollHtml);
        }
        if (data.done || attempts >= 15) {
          clearInterval(timer);
          const p = document.getElementById('bg-poll-indicator');
          if (p) {
            p.style.transition = 'opacity 0.4s';
            p.style.opacity = '0';
            setTimeout(() => p.remove(), 400);
          }
        }
      })
      .catch(() => {
        if (attempts >= 15) {
          clearInterval(timer);
          const p = document.getElementById('bg-poll-indicator');
          if (p) p.remove();
        }
      });
  }, 1600);
})();
</script>
{% endif %}
</div><!-- /kop-search-results-view -->
<div id="gemini-modal" class="gemini-modal-backdrop" style="display:none;" onclick="if(event.target===this)closeGeminiModal()">
  <div class="gemini-modal-card">
    <div class="gemini-modal-top-accent"></div>
    <div class="gemini-modal-header">
      <div class="gemini-modal-title-box">
        <div class="gemini-modal-badge">
          <svg class="gemini-icon" viewBox="0 0 24 24" fill="none">
            <path d="M12 2L14.4 9.6L22 12L14.4 14.4L12 22L9.6 14.4L2 12L9.6 9.6L12 2Z" fill="url(#gemini-star-grad-modal)" />
            <defs>
              <linearGradient id="gemini-star-grad-modal" x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
                <stop stop-color="#38bdf8" />
                <stop offset="0.5" stop-color="#818cf8" />
                <stop offset="1" stop-color="#c084fc" />
              </linearGradient>
            </defs>
          </svg>
        </div>
        <div>
          <h2 class="gemini-modal-h2">J.A.R.V.I.S AI Cine & Series</h2>
          <div class="gemini-modal-sub">Analizando: <b id="gemini-current-title" style="color:#e0e7ff;">{{ query }}</b></div>
        </div>
      </div>
      <button type="button" class="gemini-modal-close" onclick="closeGeminiModal()">✕</button>
    </div>

    <div class="gemini-modal-tabs">
      <button type="button" id="tab-btn-similar" class="gemini-tab-btn active" onclick="switchGeminiTab('similar')">
        🌟 Películas Similares
      </button>
      <button type="button" id="tab-btn-info" class="gemini-tab-btn" onclick="switchGeminiTab('info')">
        ⏱️ Ficha & Duración
      </button>
      <button type="button" id="tab-btn-chat" class="gemini-tab-btn" onclick="switchGeminiTab('chat')">
        💬 Preguntar a IA
      </button>
    </div>

    <div class="gemini-modal-body">
      <div id="tab-content-similar" class="gemini-tab-content" style="display:flex; flex-direction:column; gap:10px;">
        <div style="font-size:0.75rem; color:#94a3b8; display:flex; justify-content:space-between; align-items:center;">
          <span>Recomendadas por trama, atmósfera y dirección:</span>
          <span style="color:#818cf8; font-size:0.7rem;">J.A.R.V.I.S</span>
        </div>
        <div id="gemini-similar-list" style="display:flex; flex-direction:column; gap:8px;"></div>
      </div>

      <div id="tab-content-info" class="gemini-tab-content" style="display:none; flex-direction:column; gap:10px;">
        <div id="gemini-info-content"></div>
      </div>

      <div id="tab-content-chat" class="gemini-tab-content" style="display:none; flex-direction:column; gap:8px;">
        <div class="gemini-quick-chips">
          <span class="gemini-chip" onclick="sendGeminiChat('¿Cuánto dura y vale la pena en IMAX?')">⏱️ ¿Cuánto dura y formato?</span>
          <span class="gemini-chip" onclick="sendGeminiChat('¿Quiénes son los actores principales?')">🎭 Actores principales</span>
          <span class="gemini-chip" onclick="sendGeminiChat('¿Tiene escena post-créditos?')">🎬 Post-créditos</span>
          <span class="gemini-chip" onclick="sendGeminiChat('¿Cuál es el orden cronológico?')">📅 Cronología</span>
        </div>
        <div id="gemini-chat-box" class="gemini-chat-box">
          <div class="gemini-msg-ai">¡Hola! Soy J.A.R.V.I.S. Pregúntame sobre la duración, reparto, explicaciones de final o recomendaciones de películas parecidas.</div>
        </div>
        <div class="gemini-input-row">
          <input type="text" id="gemini-chat-inp" placeholder="Escribe tu consulta a J.A.R.V.I.S..." onkeydown="if(event.key==='Enter')sendGeminiChat()">
          <button type="button" onclick="sendGeminiChat()">Enviar</button>
        </div>
      </div>
    </div>
  </div>
</div>

<div id="kop-modal" class="kop-modal-backdrop" style="{% if query %}display:none;{% else %}display:flex;{% endif %}">
  <div class="kop-modal-card">
    <div class="kop-modal-top-line"></div>
    <div class="kop-modal-header">
      <div class="kop-modal-header-top">
        <div style="display:flex; align-items:center; gap:8px;">
          <span class="kop-word-the-kop" style="font-size:1.55rem; letter-spacing:2px;">THE KOP</span>
          <span class="kop-word-cinema" style="font-size:1.45rem;">CINEMA</span>
        </div>
        {% if query %}
        <button type="button" class="kop-modal-close-btn" onclick="closeKopModal()" title="Volver a los resultados de búsqueda">
          <svg style="width:16px; height:16px; stroke:currentColor; fill:none; stroke-width:2.5;" viewBox="0 0 24 24">
            <line x1="19" y1="12" x2="5" y2="12"></line>
            <polyline points="12 19 5 12 12 5"></polyline>
          </svg>
          <span>Resultados</span>
        </button>
        {% endif %}
      </div>

      <div class="kop-modal-search-row">
        <form id="search-form" action="/" method="get" class="kop-modal-search-bar" onsubmit="return handleKopMagnetOrSearch(event)">
          <div class="search-wrapper" style="flex:1;">
            <input type="text" id="search-inp" name="q" value="{{ query }}" class="search-inp" placeholder="Buscar película (ej: oppenheimer, arrival)..." autocomplete="off">
            <button type="button" id="clear-btn" class="search-clear-btn" onclick="clearSearch()" title="Borrar texto">✕</button>
            <div id="suggest-box" class="suggest-box"></div>
          </div>
          <button type="submit" class="s" style="padding:10px 18px;">Buscar</button>
        </form>
      </div>
    </div>

    <div class="kop-filters-bar">
      <button type="button" id="kop-btn-type" class="kop-filter-chip" onclick="openKopSheet('type')" aria-label="Tipo de Contenido">
        <span id="kop-label-type">Películas</span>
        <svg class="kop-filter-arrow" viewBox="0 0 24 24"><path d="M7 10l5 5 5-5z"/></svg>
      </button>
      <button type="button" id="kop-btn-catalog" class="kop-filter-chip" onclick="openKopSheet('catalog')" aria-label="Catálogo">
        <span id="kop-label-catalog">Popular</span>
        <svg class="kop-filter-arrow" viewBox="0 0 24 24"><path d="M7 10l5 5 5-5z"/></svg>
      </button>
      <button type="button" id="kop-btn-genre" class="kop-filter-chip" onclick="openKopSheet('genre')" aria-label="Categoría o Género">
        <span id="kop-label-genre">Por Defecto</span>
        <svg class="kop-filter-arrow" viewBox="0 0 24 24"><path d="M7 10l5 5 5-5z"/></svg>
      </button>
      <button type="button" id="kop-btn-provider" class="kop-filter-chip" onclick="openKopSheet('provider')" aria-label="Plataformas de Streaming">
        <span id="kop-label-provider">Plataformas</span>
        <svg class="kop-filter-arrow" viewBox="0 0 24 24"><path d="M7 10l5 5 5-5z"/></svg>
      </button>
    </div>

    <div class="kop-catalog-container">
      <div id="kop-loading" style="text-align:center; padding:40px 10px; color:#94a3b8; font-size:0.88rem; display:none;">
        <div class="skeleton-spinner" style="margin:0 auto 12px; width:28px; height:28px;"></div>
        Cargando catálogo The Kop Cinema...
      </div>
      <div id="kop-grid" class="kop-grid"></div>
      <div id="kop-infinite-loading" class="kop-infinite-loading" style="display:none;">
        <div class="skeleton-spinner" style="margin:0 auto 8px; width:24px; height:24px;"></div>
        Cargando más películas...
      </div>
      <div id="kop-infinite-sentinel" style="height:30px; width:100%;"></div>
    </div>
  </div>
</div>

<div id="kop-sheet" class="kop-sheet-backdrop" onclick="if(event.target===this)closeKopSheet()">
  <div class="kop-sheet-panel">
    <div class="kop-sheet-handle-bar"></div>
    <div class="kop-sheet-header">
      <span id="kop-sheet-title">Filtro</span>
      <button type="button" onclick="closeKopSheet()" style="background:none; border:none; color:#94a3b8; font-size:1.1rem; cursor:pointer; padding:4px;">✕</button>
    </div>
    <div id="kop-sheet-list" class="kop-sheet-list"></div>
  </div>
</div>

<div id="kop-preview" class="kop-preview-backdrop" onclick="if(event.target===this)closeKopPreview(true)">
  <div class="kop-preview-dialog">
    <div class="kop-preview-video-container" id="kop-preview-video-box">
    </div>
    <div class="kop-preview-body">
      <div class="kop-preview-title" id="kop-preview-title">Título</div>
      <div class="kop-preview-meta">
        <span class="kop-preview-badge" id="kop-preview-rating" style="background:rgba(245,158,11,0.18); color:#fbbf24; border:1px solid rgba(245,158,11,0.35);">⭐ 0.0</span>
        <span class="kop-preview-badge" id="kop-preview-year">2026</span>
        <span class="kop-preview-badge" id="kop-preview-genres" style="color:#94a3b8;">Género</span>
      </div>
      <div class="kop-preview-synopsis" id="kop-preview-synopsis">
        Cargando información y sinopsis...
      </div>
      <div class="kop-preview-actions">
        <button type="button" class="kop-preview-btn-search" id="kop-preview-search-btn" onclick="executeKopSearchFromPreview()">
          🔍 Buscar Torrents Ahora
        </button>
        <button type="button" class="kop-preview-btn-close" onclick="closeKopPreview()">
          Cerrar
        </button>
      </div>
    </div>
  </div>
</div>

<button type="button" id="kop-scroll-top" class="kop-scroll-top-btn" onclick="kopScrollToTop()" aria-label="Volver arriba">
  <svg viewBox="0 0 24 24">
    <path d="M18 15l-6-6-6 6"/>
  </svg>
</button>
<div id="stream-modal" style="display:none; position:fixed; inset:0; background:rgba(0,0,0,0.9); z-index:10200; align-items:center; justify-content:center; padding:14px;">
  <div style="background:#0c1220; border:1.5px solid #e61a38; border-radius:20px; padding:20px; max-width:400px; width:100%;">
    <h3 style="margin:0 0 12px; color:#fff;">Reproducir torrent</h3>
    <p id="stream-modal-movie" style="color:#cbd5e1; font-size:0.85rem; margin:0 0 12px; word-break:break-word; overflow-wrap:anywhere;"></p>
    <p id="stream-modal-status" style="color:#94a3b8; font-size:0.78rem; margin:0 0 16px; min-height:20px;"></p>
    <div style="display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px;">
      <div style="display:flex;gap:2px;min-width:0;"><button onclick="startStreamAndOpen('vlc')" style="flex:1;min-width:0;padding:11px 4px;border-radius:10px 0 0 10px;border:1px solid #f97316;background:#111827;color:#fff;cursor:pointer;font-weight:700;">VLC</button><button id="fav-p-vlc" onclick="toggleFavPlayer('vlc',event)" title="Favorito" style="padding:0 9px;border-radius:0 10px 10px 0;border:1px solid #f97316;border-left:none;background:#111827;color:#64748b;cursor:pointer;font-size:1.05rem;">☆</button></div>
      <div style="display:flex;gap:2px;min-width:0;"><button onclick="startStreamAndOpen('just')" style="flex:1;min-width:0;padding:11px 4px;border-radius:10px 0 0 10px;border:1px solid #22d3ee;background:#111827;color:#fff;cursor:pointer;font-weight:700;">Just</button><button id="fav-p-just" onclick="toggleFavPlayer('just',event)" title="Favorito" style="padding:0 9px;border-radius:0 10px 10px 0;border:1px solid #22d3ee;border-left:none;background:#111827;color:#64748b;cursor:pointer;font-size:1.05rem;">☆</button></div>
      <div style="display:flex;gap:2px;min-width:0;"><button onclick="startStreamAndOpen('mx')" style="flex:1;min-width:0;padding:11px 4px;border-radius:10px 0 0 10px;border:1px solid #a855f7;background:#111827;color:#fff;cursor:pointer;font-weight:700;">MX</button><button id="fav-p-mx" onclick="toggleFavPlayer('mx',event)" title="Favorito" style="padding:0 9px;border-radius:0 10px 10px 0;border:1px solid #a855f7;border-left:none;background:#111827;color:#64748b;cursor:pointer;font-size:1.05rem;">☆</button></div>
    </div>
    <button id="rd-files-btn" onclick="kopLoadRdFiles()">📂 Elegir capítulo / archivo del torrent ▾</button><div id="rd-files-box"></div><div style="font-size:0.72rem;color:#94a3b8;text-align:center;margin-top:8px;">Toca <b>★</b> para <b>1-Toque</b> · Mantén presionado <b>Ver</b> para elegir</div>
    <button onclick="startStreamAndOpen('web')" style="margin-top:8px;width:100%;padding:11px;background:linear-gradient(135deg,#0284c7,#1d4ed8);border:1px solid #38bdf8;color:#fff;border-radius:10px;cursor:pointer;font-weight:800;font-size:0.84rem;">▶️ Reproductor Integrado (Web / Audio Dual)</button>
    <button onclick="closeStreamModal()" style="margin-top:8px;width:100%;padding:10px;background:none;border:1px solid #475569;color:#cbd5e1;border-radius:10px;cursor:pointer;">Cerrar</button>
  </div>
</div>
<div id="kop-tv-modal" class="wp-modal">
  <div class="wp-top">
    <div id="kop-tv-title" class="wp-title">Reproductor Integrado</div>
    <div style="display:flex;gap:6px;align-items:center;">
      <button type="button" class="wp-btn" style="flex:none;padding:7px 11px;" onclick="kopTvToggleMini()">🗗 Mini</button>
      <button type="button" class="wp-close" onclick="kopTvClose()">✕ Cerrar</button>
    </div>
  </div>
  <div class="wp-video-wrap" id="kop-video-wrap">
    <div id="kop-mini-bar">
      <button type="button" class="kop-mini-btn" onclick="kopTvToggleMini()">⤢ Expandir</button>
      <button type="button" class="kop-mini-btn" style="border-color:#ef4444;color:#fca5a5;" onclick="kopTvClose()">✕</button>
    </div>
    <video id="kop-tv-video" class="wp-video" autoplay playsinline onclick="kopToggleUiOrPlay(event)"></video>
    <div id="kop-sub-overlay"></div>
    <div id="kop-sub-picker"></div>
  </div>
  <div class="wp-controls">
    <div style="display:flex;align-items:center;gap:10px;padding:2px 4px 6px 4px;">
      <span id="kop-tv-cur-lbl" style="color:#38bdf8;font-weight:800;font-size:0.78rem;min-width:52px;font-variant-numeric:tabular-nums;">0:00:00</span>
      <input id="kop-tv-slider" type="range" min="0" max="7200" value="0" step="1"
             oninput="kopTvSliderInput(this.value)"
             onchange="kopTvSliderCommit(this.value)"
             style="flex:1;accent-color:#38bdf8;height:6px;cursor:pointer;" />
      <span id="kop-tv-dur-lbl" style="color:#94a3b8;font-weight:700;font-size:0.78rem;min-width:52px;text-align:right;font-variant-numeric:tabular-nums;">--:--:--</span>
    </div>
    <div class="wp-row">
      <button type="button" class="wp-btn" onclick="kopTvSeek(-60)">⏪ -1m</button>
      <button type="button" class="wp-btn" onclick="kopTvSeek(-10)">-10s</button>
      <button type="button" id="kop-tv-play-btn" class="wp-btn" onclick="kopTvTogglePlay()">⏸️ Pausa</button>
      <button type="button" class="wp-btn" onclick="kopTvSeek(10)">+10s</button>
      <button type="button" class="wp-btn" onclick="kopTvSeek(60)">+1m ⏩</button>
    </div>
    <div class="wp-row">
      <button type="button" id="kop-tv-mode-btn" class="wp-btn" style="border-color:#38bdf8;color:#38bdf8;" onclick="kopTvToggleMode()">🔧 FFmpeg (AAC)</button>
      <button type="button" id="kop-tv-aud-btn" class="wp-btn" style="border-color:#a855f7;color:#d8b4fe;" onclick="kopTvCycleAudio()">🔊 Pista 1</button>
      <button type="button" id="kop-tv-sub-btn" class="wp-btn" style="border-color:#34d399;color:#6ee7b7;" onclick="kopTvCycleSub()">💬 Sub 1</button>
      <button type="button" id="kop-tv-cfg-sub-btn" class="wp-btn" onclick="kopToggleSubTools()">⚙️ Sub+</button>
      <button type="button" id="kop-tv-aspect-btn" class="wp-btn" onclick="kopTvCycleAspect()">📐 Original</button>
      <button type="button" class="wp-btn" onclick="kopTvFull()">⛶ Pantalla</button>
    </div>
    <div id="kop-sub-tools">
      <input type="file" id="kop-local-srt-inp" accept=".srt,.vtt,.ass" style="display:none;" onchange="kopHandleLocalSrt(this)" />
      <button type="button" class="wp-btn" onclick="document.getElementById('kop-local-srt-inp').click()">📂 Mi .SRT</button>
      <button type="button" class="wp-btn" onclick="kopAdjustSubDelay(-0.5)">⏱️ -0.5s</button>
      <button type="button" id="kop-sub-delay-lbl" class="wp-btn" onclick="kopAdjustSubDelay(0, true)">0.0s</button>
      <button type="button" class="wp-btn" onclick="kopAdjustSubDelay(0.5)">⏱️ +0.5s</button>
      <button type="button" id="kop-sub-style-btn" class="wp-btn" onclick="kopCycleSubStyle()">🎨 Amarillo M</button>
      <button type="button" class="wp-btn" onclick="kopTvPiP()">⧉ PiP</button>
    </div>
  </div>
</div>
<script>
let streamMagnet = '';
let streamUseRD = false;
let streamFileIdx = -1;
function kopLoadRdFiles() { const b = document.getElementById('rd-files-box'); if (!b) return; if (b.style.display === 'block') { b.style.display = 'none'; return; } b.style.display = 'block'; b.innerHTML = '<div style="color:#94a3b8;font-size:0.74rem;padding:6px;">Cargando archivos...</div>'; fetch('/rd_stream?list=1&magnet=' + encodeURIComponent(streamMagnet)).then(r=>r.json()).then(d=>{ if (!d.files || !d.files.length) { b.innerHTML = '<div style="color:#94a3b8;font-size:0.74rem;padding:6px;">1 solo archivo.</div>'; return; } b.innerHTML = d.files.map(f => `<div onclick="streamFileIdx=${f.idx};document.querySelectorAll('.rdf-it').forEach(x=>x.style.background='#131b2e');this.style.background='#1e3a8a';" class="rdf-it"><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">🎬 ${f.name}</span><span style="color:#38bdf8;flex-shrink:0;">${f.size}</span></div>`).join(''); }).catch(()=>{ b.innerHTML = 'Error.'; }); }
function renderFavStars() {
  const fav = localStorage.getItem('kop_fav_player') || '';
  ['vlc', 'just', 'mx'].forEach(p => {
    const el = document.getElementById('fav-p-' + p);
    if (el) { el.textContent = (fav === p) ? '★' : '☆'; el.style.color = (fav === p) ? '#fbbf24' : '#64748b'; }
  });
}
function toggleFavPlayer(p, ev) {
  if (ev) { ev.preventDefault(); ev.stopPropagation(); }
  const cur = localStorage.getItem('kop_fav_player') || '';
  localStorage.setItem('kop_fav_player', cur === p ? '' : p);
  renderFavStars();
}
function kopSmartPlay() {
  const btn = document.querySelector('.torrent-card .btn-play-stream');
  if (btn) btn.click();
  else alert('No hay torrents disponibles para reproducir.');
}
function openStreamMenu(m, t, useRD, forceMenu) {
  if (!m) { alert('Sin enlace'); return; }
  streamMagnet = m;
  streamUseRD = !!useRD;
  streamFileIdx = -1;
  const rfb = document.getElementById('rd-files-btn'), rfx = document.getElementById('rd-files-box');
  if (rfb) rfb.style.display = useRD ? 'block' : 'none';
  if (rfx) { rfx.style.display = 'none'; rfx.innerHTML = ''; }
  document.getElementById('stream-modal-movie').textContent = t || '';
  document.getElementById('stream-modal-status').textContent = '';
  document.getElementById('stream-modal').style.display = 'flex';
  try { history.pushState({kopModal:'stream'}, ''); } catch(e){}
  if (window.kopSaveContinue) window.kopSaveContinue(t);
  renderFavStars();
  window._kopPwKey = ''; window._kopPwProm = null;
  const fav = localStorage.getItem('kop_fav_player') || '';
  if (fav && !forceMenu) { startStreamAndOpen(fav); return; }
  if (m.startsWith('magnet:')) {
    const epM0 = (window.location.search + ' ' + (t||'')).match(/S\d+E\d+/i);
    const epP0 = epM0 ? ('&ep=' + encodeURIComponent(epM0[0])) : '';
    window._kopPwKey = m + epP0;
    window._kopPwProm = fetch((streamUseRD ? '/rd_stream?magnet=' : '/stream/start?magnet=') + encodeURIComponent(m) + epP0).then(r => r.json()).catch(() => null);
  }
}
var kopTvRawUrl = '', kopTvRemux = true, kopTvAudio = 0, kopTvOffset = 0, kopTvTotalDur = 0, kopTvDragging = false, kopTvAudioCount = 2, kopTvTracks = [], kopTvHistoryPushed = false;
var kopDirectAuxAudio = null, kopDirectAudioBase = 0, kopDirectSeeking = false, kopLastSyncCheck = 0;

function kopLog(type, data) {
  try {
    var payload = Object.assign({type: type, page: window.location.pathname + window.location.search, ua_time: new Date().toLocaleTimeString()}, data || {});
    navigator.sendBeacon ? navigator.sendBeacon('/api/kop/log', new Blob([JSON.stringify(payload)], {type: 'application/json'})) : fetch('/api/kop/log', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
  } catch(e){}
}

window.addEventListener('error', function(e) {
  kopLog('js_error', {msg: e.message, line: e.lineno, src: e.filename});
});

document.addEventListener('click', function(e) {
  var el = e.target.closest('button, a, .kop-card, .filter-pill, .tab-btn');
  if (!el) return;
  var txt = (el.textContent || el.getAttribute('title') || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
  var id = el.id || el.className || el.tagName;
  kopLog('click', {id: String(id).slice(0, 50), text: txt});
}, true);

function kopStopAuxAudio() {
  if (kopDirectAuxAudio) {
    try { kopDirectAuxAudio.pause(); kopDirectAuxAudio.removeAttribute('src'); kopDirectAuxAudio.load(); } catch(e){}
  }
}
function kopSyncAuxAudio(forceReload) {
  var v = document.getElementById('kop-tv-video');
  if (!v || kopTvRemux || (/\.mp4($|\?)/i.test(kopTvRawUrl))) {
    kopStopAuxAudio();
    if (v) v.muted = false;
    return;
  }
  if (!kopDirectAuxAudio) {
    kopDirectAuxAudio = new Audio();
  }
  var vTime = v.currentTime || 0;
  var aTime = kopDirectAudioBase + (kopDirectAuxAudio.currentTime || 0);
  var drift = +(vTime - aTime).toFixed(3);
  if (forceReload || !kopDirectAuxAudio.src || Math.abs(drift) > 1.8) {
    kopDirectAudioBase = vTime;
    kopDirectAuxAudio.src = '/tv_audio?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + vTime.toFixed(2) + '&t=' + Date.now();
    kopDirectAuxAudio.onplaying = function() {
      v.muted = true;
      kopDirectAudioBase = (v.currentTime || 0) - (kopDirectAuxAudio.currentTime || 0);
    };
    kopDirectAuxAudio.load();
    if (!v.paused) {
      var p = kopDirectAuxAudio.play();
      if (p && p.catch) p.catch(function(){});
    }
  }
}
function kopFmtTime(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h > 0 ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (s < 10 ? '0' : '') + s;
}
function kopUpdateAudBtn() {
  var ab = document.getElementById('kop-tv-aud-btn');
  if (!ab) return;
  var lbl = 'Pista ' + (kopTvAudio + 1);
  if (kopTvTracks && kopTvTracks[kopTvAudio] && kopTvTracks[kopTvAudio].lang) {
    lbl = 'Pista ' + (kopTvAudio + 1) + ' (' + kopTvTracks[kopTvAudio].lang + ')';
  }
  ab.textContent = '🔊 ' + lbl;
}
var kopResumeKey = '';
function kopGetResumeMap() { try { return JSON.parse(localStorage.getItem('kop_resume_times') || '{}'); } catch(e) { return {}; } }
function kopSaveResumePos(sec) {
  if (!kopResumeKey || sec < 15) return;
  try {
    var m = kopGetResumeMap();
    m[kopResumeKey] = { sec: Math.floor(sec), ts: Date.now() };
    var keys = Object.keys(m);
    if (keys.length > 80) delete m[keys[0]];
    localStorage.setItem('kop_resume_times', JSON.stringify(m));
  } catch(e) {}
}
function kopOpenTvPlayer(rawUrl, title) {
  closeStreamModal();
  kopStopAuxAudio();
  kopResumeKey = String(title || rawUrl || '').trim().toLowerCase().slice(0, 120);
  var savedResume = (kopGetResumeMap()[kopResumeKey] || {}).sec || 0;
  kopTvRawUrl = rawUrl; kopTvAudio = 0; kopTvOffset = savedResume > 15 ? savedResume : 0; kopTvTotalDur = 0; kopTvTracks = []; kopTvAudioCount = 2;
  if (kopTvOffset > 0) {
    var t = document.getElementById('toast');
    if (t) { t.innerText = '⏪ Reanudando en ' + kopFmtTime(kopTvOffset); t.style.display = 'block'; setTimeout(function(){ t.style.display = 'none'; }, 3000); }
  }
  kopTvRemux = !(/\.mp4($|\?)/i.test(rawUrl)) || (/:\d{4,5}\//.test(rawUrl) && rawUrl.indexOf(':5000/') === -1);
  kopLog('player_open', {title: title, url: rawUrl, initial_mode: kopTvRemux ? 'ffmpeg' : 'direct'});
  var m = document.getElementById('kop-tv-modal'), t = document.getElementById('kop-tv-title');
  if (t) t.textContent = title || 'The Kop Cinema';
  if (m) m.style.display = 'flex';
  if (!kopTvHistoryPushed) {
    try { history.pushState({kopPlayerOpen: true}, ''); kopTvHistoryPushed = true; } catch(e){}
  }
  var dl = document.getElementById('kop-tv-dur-lbl');
  if (dl) dl.textContent = 'Cargando...';
  kopUpdateAudBtn();
  fetch('/tv_probe?u=' + encodeURIComponent(rawUrl)).then(function(r){return r.json();}).then(function(d){
    if (d && d.duration > 0) {
      kopTvTotalDur = d.duration;
      if (d.audios > 0) kopTvAudioCount = d.audios;
      if (d.tracks) kopTvTracks = d.tracks;
      window.kopMkvSubs = d.mkv_subs || [];
      if (window.kopAutoStartSub) window.kopAutoStartSub();
      var sl = document.getElementById('kop-tv-slider');
      if (sl) sl.max = kopTvTotalDur;
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
      kopUpdateAudBtn();
      kopLog('probe_done', {duration: d.duration, audios: d.audios, tracks: d.tracks});
    }
  }).catch(function(){});
  kopTvBindVideoEvents();
  kopTvReloadVideo();
}
window.addEventListener('popstate', function() {
  var m = document.getElementById('kop-tv-modal');
  if (m && m.style.display === 'flex') {
    kopTvHistoryPushed = false;
    kopTvClose(true);
  }
});
function kopTvBindVideoEvents() {
  var v = document.getElementById('kop-tv-video');
  if (!v || v.dataset.bound === '1') return;
  v.dataset.bound = '1';
  v.addEventListener('loadedmetadata', function() {
    v.muted = false;
    v.volume = 1.0;
    if (!kopTvRemux && v.duration && isFinite(v.duration) && v.duration > 60) {
      kopTvTotalDur = Math.floor(v.duration);
      var sl = document.getElementById('kop-tv-slider'), dl = document.getElementById('kop-tv-dur-lbl');
      if (sl) sl.max = kopTvTotalDur;
      if (dl) dl.textContent = kopFmtTime(kopTvTotalDur);
    }
    kopLog('video_loadedmetadata', {mode: kopTvRemux ? 'ffmpeg' : 'direct', v_dur: v.duration, offset: kopTvOffset});
  });
  v.addEventListener('loadedmetadata', function() { if ((!window.kopMkvSubs || !window.kopMkvSubs.length) && typeof kopTvRawUrl !== 'undefined' && kopTvRawUrl) { fetch('/tv_probe?u=' + encodeURIComponent(kopTvRawUrl)).then(function(r){return r.json();}).then(function(d){ if (d && d.mkv_subs && d.mkv_subs.length) { window.kopMkvSubs = d.mkv_subs; window.kopAutoStartSub(); } }).catch(function(){}); } });
      v.addEventListener('play', function() {
    if (!kopTvRemux && !(/\.mp4($|\?)/i.test(kopTvRawUrl))) {
      kopSyncAuxAudio(false);
    }
  });
  v.addEventListener('pause', function() {
    if (kopDirectAuxAudio) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });
  v.addEventListener('seeking', function() {
    kopDirectSeeking = true;
    if (kopDirectAuxAudio) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });
  v.addEventListener('seeked', function() {
    kopDirectSeeking = false;
    if (!kopTvRemux && !(/\.mp4($|\?)/i.test(kopTvRawUrl))) {
      setTimeout(function() {
        if (!kopDirectSeeking) kopSyncAuxAudio(true);
      }, 180);
    }
  });
  v.addEventListener('waiting', function() {
    if (kopDirectAuxAudio) { try { kopDirectAuxAudio.pause(); } catch(e){} }
  });
  v.addEventListener('playing', function() {
    if (!kopTvRemux && !(/\.mp4($|\?)/i.test(kopTvRawUrl))) {
      kopSyncAuxAudio(false);
    }
  });
  v.addEventListener('error', function() {
    kopLog('video_element_error', {mode: kopTvRemux ? 'ffmpeg' : 'direct', offset: kopTvOffset, code: v.error ? v.error.code : 0});
  });
  v.addEventListener('timeupdate', function() {
    if (kopTvDragging) return;
    var realPos = kopTvRemux ? (kopTvOffset + (v.currentTime || 0)) : (v.currentTime || 0);
    if (!v.paused && Math.floor(realPos) % 4 === 0) kopSaveResumePos(realPos);
    var cl = document.getElementById('kop-tv-cur-lbl'), sl = document.getElementById('kop-tv-slider');
    if (cl) cl.textContent = kopFmtTime(realPos);
    if (sl && kopTvTotalDur > 0) sl.value = Math.min(kopTvTotalDur, Math.floor(realPos));
    var now = Date.now();
    if (!kopTvRemux && !kopDirectSeeking && kopDirectAuxAudio && !v.paused && (now - kopLastSyncCheck > 1500) && !(/\.mp4($|\?)/i.test(kopTvRawUrl))) {
      kopLastSyncCheck = now;
      var aTime = kopDirectAudioBase + (kopDirectAuxAudio.currentTime || 0);
      var drift = (v.currentTime || 0) - aTime;
      if (Math.abs(drift) > 1.8) {
        kopSyncAuxAudio(true);
      }
    }
  });
}
function kopTvSliderInput(val) {
  kopTvDragging = true;
  var cl = document.getElementById('kop-tv-cur-lbl');
  if (cl) cl.textContent = kopFmtTime(val);
}
function kopTvSliderCommit(val) {
  kopTvDragging = false;
  var target = Math.max(0, parseInt(val || 0, 10));
  var v = document.getElementById('kop-tv-video');
  kopLog('player_seek_slider', {target_sec: target, target_fmt: kopFmtTime(target), mode: kopTvRemux ? 'ffmpeg' : 'direct'});
  if (!kopTvRemux && v) {
    kopTvOffset = target;
    try { v.currentTime = target; } catch(e){}
  } else {
    kopTvOffset = target;
    kopTvReloadVideo();
  }
}
function kopTvReloadVideo() {
  var v = document.getElementById('kop-tv-video'), mb = document.getElementById('kop-tv-mode-btn');
  if (!v) return;
  kopStopAuxAudio();
  if (mb) mb.textContent = kopTvRemux ? '🔧 FFmpeg (AAC)' : '⚡ Directo';
  kopUpdateAudBtn();
  v.pause();
  v.removeAttribute('src');
  v.load();
  var src = kopTvRemux
    ? ('/tv_remux?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + Math.floor(kopTvOffset) + '&t=' + Date.now())
    : kopTvRawUrl;
  v.innerHTML = '';
  var subHref = window.kopSelectedSubUrl || (document.querySelector('a.sub-dl-btn') ? document.querySelector('a.sub-dl-btn').getAttribute('href') : '');
  if (subHref) {
    var tr = document.createElement('track');
    tr.kind = 'subtitles'; tr.label = 'Español'; tr.srclang = 'es'; tr.default = true;
    tr.src = subHref.replace('/sub_dl?', '/sub_vtt?');
    v.controls = false; v.removeAttribute('controls');
  }
  setTimeout(function() {
    v.muted = false;
    v.volume = 1.0;
    v.src = src;
    v.load();
    if (!kopTvRemux && kopTvOffset > 0) {
      var targetTime = kopTvOffset;
      var restorePos = function() {
        try { v.currentTime = targetTime; } catch(e){}
        v.removeEventListener('loadeddata', restorePos);
      };
      v.addEventListener('loadeddata', restorePos);
    }
    var p = v.play();
    if (p && p.catch) p.catch(function(){});
  }, 10);
}
function kopTvToggleMode() {
  var v = document.getElementById('kop-tv-video');
  if (v) {
    var cur = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0);
    if (cur > 0) kopTvOffset = cur;
  }
  kopTvRemux = !kopTvRemux;
  kopLog('player_toggle_mode', {new_mode: kopTvRemux ? 'ffmpeg' : 'direct', at_sec: kopTvOffset});
  kopTvReloadVideo();
}
function kopTvCycleAudio() {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  var curPos = kopTvRemux ? (kopTvOffset + Math.floor(v.currentTime || 0)) : Math.floor(v.currentTime || 0);
  if (curPos > 0) kopTvOffset = curPos;
  kopTvAudio = (kopTvAudio + 1) % Math.max(1, kopTvAudioCount);
  kopUpdateAudBtn();
  kopLog('player_cycle_audio', {new_track: kopTvAudio + 1, mode: kopTvRemux ? 'ffmpeg' : 'direct', at_sec: kopTvOffset});
  if (!kopTvRemux) {
    if (!(/\.mp4($|\?)/i.test(kopTvRawUrl))) {
      kopSyncAuxAudio(true);
    }
    return;
  }
  kopTvReloadVideo();
}
function kopTvSeek(sec) {
  var v = document.getElementById('kop-tv-video');
  if (!v) return;
  if (!kopTvRemux) {
    var nextPos = Math.max(0, Math.floor(v.currentTime || 0) + sec);
    kopTvOffset = nextPos;
    kopLog('player_seek_btn', {delta: sec, target_sec: nextPos, mode: 'direct'});
    try { v.currentTime = nextPos; } catch(e){}
  } else {
    var cur = kopTvOffset + Math.floor(v.currentTime || 0);
    kopTvOffset = Math.max(0, cur + sec);
    kopLog('player_seek_btn', {delta: sec, target_sec: kopTvOffset, mode: 'ffmpeg'});
    kopTvReloadVideo();
  }
}
var kopTvSubIdx = 0;
function kopTvCycleSub() { var pk=document.getElementById('kop-sub-picker'); if(pk && window.kopRenderSubPicker){ pk.classList.toggle('open'); if(pk.classList.contains('open')) window.kopRenderSubPicker(); return; }
  var v = document.getElementById('kop-tv-video');
  var sbBtn = document.getElementById('kop-tv-sub-btn');
  var links = Array.from(document.querySelectorAll('a.sub-dl-btn')).map(function(a){ return a.getAttribute('href'); }).filter(Boolean);
  var uniqueLinks = Array.from(new Set(links));
  if (!v || uniqueLinks.length === 0) {
    if (sbBtn) sbBtn.textContent = '💬 Sin Sub';
    return;
  }
  kopTvSubIdx = (kopTvSubIdx + 1) % (uniqueLinks.length + 1);
  v.querySelectorAll('track').forEach(function(t){ t.remove(); });
  if (kopTvSubIdx === uniqueLinks.length) {
    if (sbBtn) sbBtn.textContent = '💬 Sub: OFF';
    return;
  }
  var chosenHref = uniqueLinks[kopTvSubIdx];
  window.kopSelectedSubUrl = chosenHref;
  var tr = document.createElement('track');
  tr.kind = 'subtitles'; tr.label = 'Español ' + (kopTvSubIdx + 1); tr.srclang = 'es'; tr.default = true;
  tr.src = chosenHref.replace('/sub_dl?', '/sub_vtt?');
  v.controls = false; v.removeAttribute('controls');
  setTimeout(function(){
    if (v.textTracks && v.textTracks[0]) v.textTracks[0].mode = 'showing';
  }, 150);
  if (sbBtn) sbBtn.textContent = '💬 Sub ' + (kopTvSubIdx + 1) + '/' + uniqueLinks.length;
}
function kopTvPiP() { var v = document.getElementById('kop-tv-video'); if (v && v.requestPictureInPicture) v.requestPictureInPicture().catch(function(){}); }
function kopTvFull() { var m = document.getElementById('kop-tv-modal'); if (!m) return; if (document.fullscreenElement || document.webkitFullscreenElement) { if (document.exitFullscreen) document.exitFullscreen(); else if (document.webkitExitFullscreen) document.webkitExitFullscreen(); } else { if (m.requestFullscreen) m.requestFullscreen(); else if (m.webkitRequestFullscreen) m.webkitRequestFullscreen(); } }
function kopTvClose(fromPop) {
  kopLog('player_close', {from_back_btn: !!fromPop});
  kopStopAuxAudio();
  var v = document.getElementById('kop-tv-video');
  if (v) { v.pause(); v.removeAttribute('src'); v.load(); }
  var m = document.getElementById('kop-tv-modal');
  if (m) m.style.display = 'none';
  if (!fromPop && kopTvHistoryPushed) {
    kopTvHistoryPushed = false;
    try { history.back(); } catch(e){}
  }
}
function closeStreamModal() { document.getElementById('stream-modal').style.display = 'none'; }
async function startStreamAndOpen(player) {
  const st = document.getElementById('stream-modal-status');
  const isDirectVideo = /\.(mkv|mp4|avi|m3u8)($|\?)|\/rd_proxy\/|addonlatam|lzid\.me|lat-add|:5000\//i.test(streamMagnet);
  if ((streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://')) && !isDirectVideo) {
    st.textContent = 'Extrayendo enlace magnet del portal...';
    st.style.color = '#fbbf24';
    try {
      const r = await fetch('/api/extract_magnet?url=' + encodeURIComponent(streamMagnet));
      const d = await r.json();
      if (d && d.magnet && d.magnet.startsWith('magnet:')) {
        streamMagnet = d.magnet;
      } else {
        st.textContent = 'No se encontró magnet directo; abriendo página...';
        window.open(streamMagnet, '_blank');
        return;
      }
    } catch(e) {}
  }
  if (player === 'web' && (streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://'))) { kopOpenTvPlayer(streamMagnet, (document.getElementById('stream-modal-movie') ? document.getElementById('stream-modal-movie').textContent : '')); return; }
  if (streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://')) {
    st.textContent = 'Abriendo reproductor...';
    st.style.color = '#34d399';
    
    const titleObj = document.getElementById('stream-modal-movie');
    const safeTitle = titleObj ? encodeURIComponent(titleObj.textContent) : 'Video';
    
    const isHttps = streamMagnet.startsWith('https://');
    const scheme = isHttps ? 'https' : 'http';
    const urlWithoutScheme = streamMagnet.replace(/^https?:\/\//, '');
    
    let it = '';
    if (player === 'vlc') {
      it = 'intent://' + urlWithoutScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';package=org.videolan.vlc;' + (window.kopGetSubIntent ? window.kopGetSubIntent() : '') + 'end';
    } else if (player === 'just') {
      it = 'intent://' + urlWithoutScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';S.mime_type=video/x-matroska;package=com.brouken.player;' + (window.kopGetSubIntent ? window.kopGetSubIntent() : '') + 'end';
    } else if (player === 'mx') {
      it = 'intent://' + urlWithoutScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';package=com.mxtech.videoplayer.ad;' + (window.kopGetSubIntent ? window.kopGetSubIntent() : '') + 'end';
    }
    
    setTimeout(function() {
      try { window.location.href = it; } catch(e) { window.location.href = streamMagnet; }
    }, 200);
    return;
  }
  st.textContent = streamUseRD ? 'Conectando con Real-Debrid...' : 'Conectando con peers... (puede tardar 1 minuto)';
  st.style.color = '#fbbf24';
  const epM = (window.location.search + ' ' + (document.getElementById('stream-modal-movie')?.textContent||'')).match(/S\d+E\d+/i);
  const epParam = (epM ? ('&ep=' + encodeURIComponent(epM[0])) : '') + (streamFileIdx >= 0 ? ('&f_idx=' + streamFileIdx) : '');
  ((window._kopPwKey === (streamMagnet + epParam) && window._kopPwProm) ? window._kopPwProm : fetch((streamUseRD ? '/rd_stream?magnet=' : '/stream/start?magnet=') + encodeURIComponent(streamMagnet) + epParam).then(r => r.json()))
    .then(async d => {
      if (false) {
        st.textContent = 'No en caché RD. Conectando por P2P local... (puede tardar 1 min)';
        st.style.color = '#fbbf24';
        try {
          const r2 = await fetch('/stream/start?magnet=' + encodeURIComponent(streamMagnet) + epParam);
          d = await r2.json();
          streamUseRD = false;
        } catch(e2) {}
      }
      if (d.error) { st.textContent = d.error; st.style.color = '#f87171'; return; }
      if (player === 'web') { kopOpenTvPlayer(d.url, (document.getElementById('stream-modal-movie') ? document.getElementById('stream-modal-movie').textContent : '')); return; }
      st.textContent = 'Preparando reproductor...';
      setTimeout(function() {
        const rawT = d.direct_url || d.url; const sch = rawT.startsWith('https') ? 'https' : 'http';
        const u = rawT.replace(/^https?:\/\//, ''); const sb = window.kopGetSubIntent ? window.kopGetSubIntent() : '';
        let it = '';
        if (player === 'vlc') {
          it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + sch + ';type=video/*;' + sb + 'package=org.videolan.vlc;end';
        } else if (player === 'just') {
          it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + sch + ';type=video/*;' + sb + 'S.mime_type=video/x-matroska;package=com.brouken.player;end';
        } else if (player === 'mx') {
          it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + sch + ';type=video/*;' + sb + 'package=com.mxtech.videoplayer.ad;end';
        }
        st.textContent = 'Abriendo ' + player + '...';
        st.style.color = '#34d399';
        try { window.location.href = it; } catch(e) { window.location.href = rawT; }
        setTimeout(function() {
          st.innerHTML = 'No se abrio? <a href="' + rawT + '" target="_blank" style="color:#38bdf8;">Abrir en navegador</a>';
        }, 3500);
      }, 80);
    })
    .catch(e => { st.textContent = 'Error: ' + e.message; st.style.color = '#f87171'; });
}
window.kopSelectedSubUrl = '';
window.kopSelectSub = function(url, btn) {
  window.kopSelectedSubUrl = url;
  document.querySelectorAll('button.sub-dl-btn').forEach(b => { b.textContent = '🎯 Usar en Video'; });
  if (btn) btn.textContent = '✅ Sub Activo';
  const t = document.getElementById('toast');
  if (t) { t.innerText = '✅ Subtítulo seleccionado para el reproductor'; t.style.display = 'block'; setTimeout(() => { t.style.display = 'none'; }, 2500); }
};
window.kopGetSubIntent = function() {
  const raw = window.kopSelectedSubUrl || (document.querySelector('a.sub-dl-btn') ? document.querySelector('a.sub-dl-btn').getAttribute('href') : '');
  if (!raw) return '';
  const u = new URL(raw, location.origin).href;
  return 'S.subs=' + encodeURIComponent(u) + ';S.subtitles_location=' + encodeURIComponent(u) + ';';
};
window.kopRemoveFromList = function(cat, title) { let l = window.kopGetList("kop_" + cat).filter(x => x.title !== title); localStorage.setItem("kop_" + cat, JSON.stringify(l)); loadKopCatalog(false); };
window.kopSortCards = function(scId, mode) { const sc = document.getElementById(scId); if (!sc) return; const cards = Array.from(sc.querySelectorAll(".torrent-card")); if (!cards.length) return; const par = cards[0].parentNode; cards.sort((a,b) => { if (mode === "gb") { const g = el => { const m = el.innerText.match(/(\d+(?:\.\d+)?)\s*(GB|MB)/i); return m ? (parseFloat(m[1]) * (m[2].toUpperCase()==="GB"?1024:1)) : 999999; }; return g(a) - g(b); } const sd = el => { const m = el.innerText.match(/Seeds:\s*(\d+)/i); return m ? parseInt(m[1]) : (el.innerText.includes("Instant")?9999:0); }; return sd(b) - sd(a); }); cards.forEach(c => par.appendChild(c)); };
window.kopGetList = function(k) {
  try { return JSON.parse(localStorage.getItem(k) || '[]'); } catch(e) { return []; }
};
window.kopToggleWatchlistItem = function(item) {
  let list = window.kopGetList('kop_watchlist');
  const idx = list.findIndex(x => String(x.title).toLowerCase() === String(item.title).toLowerCase());
  if (idx >= 0) list.splice(idx, 1);
  else list.unshift(item);
  localStorage.setItem('kop_watchlist', JSON.stringify(list.slice(0, 80)));
  return idx < 0;
};
window.kopToggleHeroWatchlist = function() {
  const item = { id: Date.now(), title: document.querySelector('.hero-title')?.textContent || '', poster: document.querySelector('.movie-hero img')?.src || '', year: document.querySelector('.hero-year')?.textContent || '', rating: 8.0, type: 'movie' };
  const added = window.kopToggleWatchlistItem(item);
  const btn = document.getElementById('hero-wl-btn');
  if (btn) btn.textContent = added ? '💖 En Mi Lista' : '❤️ Guardar';
};
window.kopSaveContinue = function(epLabel) {
  const title = document.querySelector('.hero-title')?.textContent || kopCurrentPreviewTitle || document.getElementById('search-inp')?.value || '';
  if (!title) return;
  const poster = document.querySelector('.movie-hero img')?.src || '';
  const epM = (epLabel || location.search).match(/S\d+E\d+/i);
  const tag = epM ? (' [' + epM[0].toUpperCase() + ']') : '';
  let list = window.kopGetList('kop_continue').filter(x => !String(x.title).toLowerCase().startsWith(title.toLowerCase()));
  list.unshift({ id: Date.now(), title: title + tag, poster: poster, year: document.querySelector('.hero-year')?.textContent || 'Visto', rating: 0, type: 'movie' });
  localStorage.setItem('kop_continue', JSON.stringify(list.slice(0, 60)));
};
window.addEventListener('popstate', () => {
  const sm = document.getElementById('stream-modal');
  if (sm && sm.style.display === 'flex') { closeStreamModal(); return; }
  const pv = document.getElementById('kop-preview');
  if (pv && pv.classList.contains('open')) { closeKopPreview(); return; }
  const sh = document.getElementById('kop-sheet');
  if (sh && sh.classList.contains('open')) { closeKopSheet(); return; }
});
document.addEventListener('DOMContentLoaded', () => {
  [['kop-preview', '.kop-preview-dialog', closeKopPreview]].forEach(([bId, pSel, fn]) => {
    const el = document.querySelector(pSel);
    if (!el) return;
    let sy = 0;
    el.addEventListener('touchstart', e => { sy = e.touches[0].clientY; }, {passive:true});
    el.addEventListener('touchend', e => { if (e.changedTouches[0].clientY - sy > 85 && el.scrollTop <= 5) fn(); }, {passive:true});
  });
});
window.initPlayBtns = () => {
  document.querySelectorAll('.torrent-card').forEach(card => {
    let m = '';
    const a = card.querySelector('a[href^="magnet:"]');
    if (a) m = a.getAttribute('href');
    if (!m) {
      const rd = card.querySelector('a[href^="/rd_download"]');
      if (rd) { try { m = new URLSearchParams(new URL(rd.href, location.origin).search).get('magnet') || ''; } catch(e){} }
    }
    if (!m) {
      const pl = card.querySelector('a[href*="/play?url="]');
      if (pl) {
        try {
          const uParam = new URL(pl.href, location.origin).searchParams.get('url');
          if (uParam) m = uParam;
        } catch(e){}
      }
    }
    if (!m) return;
    const row = card.querySelector('.actions-row');
    if (!row || row.querySelector('.btn-play-stream')) return;
    const tt = card.querySelector('.torrent-title');
    const t = tt ? tt.textContent.trim() : '';
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn-play-stream';
    b.textContent = 'Ver';
    b.style.cssText = 'background:linear-gradient(135deg,#e61a38,#b91c1c);color:#fff;padding:8px 12px;border-radius:7px;font-weight:bold;font-size:0.82rem;cursor:pointer;border:none;';
    const isDMM = Array.from(card.querySelectorAll('.badge')).some(function(b){return b.textContent.indexOf('Debrid Media Manager') >= 0;});
    let lp = null, lpt = false; b.addEventListener("touchstart", () => { lpt = false; lp = setTimeout(() => { lpt = true; openStreamMenu(m, t, isDMM, true); }, 420); }, {passive:true}); b.addEventListener("touchend", () => clearTimeout(lp)); b.oncontextmenu = e => { e.preventDefault(); openStreamMenu(m, t, isDMM, true); }; b.onclick = e => { e.preventDefault(); e.stopPropagation(); if (lpt) { lpt = false; return; } openStreamMenu(m, t, isDMM); };
    row.insertBefore(b, row.firstChild);
    if (!row.querySelector('.btn-copy-magnet')) {
      const cb = document.createElement('button');
      cb.type = 'button';
      cb.className = 'btn-copy-magnet';
      cb.textContent = '📋 Copiar Magnet';
      cb.style.cssText = 'background:#1e293b;color:#38bdf8;padding:8px 12px;border-radius:7px;font-weight:bold;font-size:0.82rem;cursor:pointer;border:1px solid #38bdf8;';
      cb.onclick = async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        let targetMag = m;
        if (!targetMag.startsWith('magnet:')) {
          cb.textContent = '⏳ Extrayendo...';
          try {
            const r = await fetch('/api/extract_magnet?url=' + encodeURIComponent(targetMag));
            const d = await r.json();
            if (d && d.magnet) targetMag = d.magnet;
          } catch(err) {}
        }
        if (!targetMag || !targetMag.startsWith('magnet:')) {
          cb.textContent = '📋 Copiar Magnet';
          const t = document.getElementById('toast');
          if (t) { t.innerText = '⚠️ No se encontró enlace magnet'; t.style.display = 'block'; setTimeout(() => { t.style.display = 'none'; }, 2500); }
          return;
        }
        let copiedOk = false;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          try { await navigator.clipboard.writeText(targetMag); copiedOk = true; } catch(err) {}
        }
        if (!copiedOk) {
          const ta = document.createElement('textarea');
          ta.value = targetMag;
          ta.style.cssText = 'position:fixed;left:-9999px;top:0;';
          document.body.appendChild(ta);
          ta.focus();
          ta.select();
          try { document.execCommand('copy'); copiedOk = true; } catch(err) {}
          document.body.removeChild(ta);
        }
        cb.textContent = '✅ Copiado';
        setTimeout(() => { cb.textContent = '📋 Copiar Magnet'; }, 1600);
        const t = document.getElementById('toast');
        if (t) {
          t.innerText = '📋 Magnet copiado al portapapeles';
          t.style.display = 'block';
          setTimeout(() => { t.style.display = 'none'; }, 2800);
        }
      };
      const openBtns = row.querySelectorAll('.btn-open');
      const afterEl = openBtns.length ? openBtns[openBtns.length - 1] : b;
      afterEl.insertAdjacentElement('afterend', cb);
    }
  });
};
document.addEventListener('DOMContentLoaded', window.initPlayBtns);
</script>
<script src="/kop_player_pro.js?v=202725"></script>


    
    




<script src="/kop_series.js?v=202605"></script>

<!-- === KOP PREMIUM MENU & ANIMATIONS START === -->
<style>
body::before, #kop-modal, .kop-modal-backdrop {
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 1. Cabecera principal fija con soporte para el cajón flotante de filtros */
.kop-modal-header {
  position: sticky !important;
  top: 0 !important;
  z-index: 100 !important;
  overflow: visible !important;
  background: #0b0906 !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.14) !important;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.8) !important;
  padding: 10px 12px 10px 12px !important;
}
.kop-modal-search-row {
  position: relative !important;
  z-index: 120 !important;
}
.kop-modal-search-bar button.s {
  background: linear-gradient(135deg, #b45309 0%, #d97706 50%, #92400e 100%) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.6) !important;
  border-radius: 12px !important;
  font-weight: 800 !important;
}

/* 2. Cajón de los 4 filtros acoplado al borde inferior (CERO saltos de scroll, CERO cortes) */
.kop-filters-bar {
  position: absolute !important;
  top: 100% !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 90 !important;
  padding: 10px 12px 16px 12px !important;
  margin: 0 !important;
  background: linear-gradient(180deg, #0b0906 0%, rgba(14, 11, 8, 0.97) 78%, rgba(10, 9, 7, 0) 100%) !important;
  border: none !important;
  overflow: visible !important;
  pointer-events: auto;
  will-change: transform, opacity;
  transform: translate3d(0, 0, 0);
  opacity: 1;
  transition:
    transform 0.32s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.24s cubic-bezier(0.22, 1, 0.36, 1) !important;
}
.kop-catalog-container {
  padding-top: 124px !important;
}

/* Animación individual en cascada para cada botón de filtro al esconderse/mostrarse */
.kop-filter-chip {
  height: 45px !important;
  border-radius: 13px !important;
  background: linear-gradient(180deg, #221b12 0%, #14100a 100%) !important;
  border: 1px solid rgba(253, 230, 138, 0.25) !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.16), 0 6px 14px rgba(0, 0, 0, 0.6) !important;
  will-change: transform, opacity;
  transform: translate3d(0, 0, 0) scale3d(1, 1, 1);
  opacity: 1;
  transition:
    transform 0.34s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.24s ease,
    border-color 0.2s ease !important;
}
/* Cascada al aparecer: primero fila 1, luego fila 2 */
.kop-filter-chip:nth-child(1), .kop-filter-chip:nth-child(2) { transition-delay: 0.02s !important; }
.kop-filter-chip:nth-child(3), .kop-filter-chip:nth-child(4) { transition-delay: 0.06s !important; }

/* Estado oculto al bajar: se elevan y encogen suavemente en 3D sin cortarse jamás */
.kop-filters-bar.kop-filters-hidden {
  transform: translate3d(0, -18px, 0) !important;
  opacity: 0 !important;
  pointer-events: none !important;
}
.kop-filters-bar.kop-filters-hidden .kop-filter-chip:nth-child(3),
.kop-filters-bar.kop-filters-hidden .kop-filter-chip:nth-child(4) {
  transform: translate3d(0, -16px, 0) scale3d(0.90, 0.90, 1) !important;
  opacity: 0 !important;
  transition-delay: 0s !important;
}
.kop-filters-bar.kop-filters-hidden .kop-filter-chip:nth-child(1),
.kop-filters-bar.kop-filters-hidden .kop-filter-chip:nth-child(2) {
  transform: translate3d(0, -22px, 0) scale3d(0.90, 0.90, 1) !important;
  opacity: 0 !important;
  transition-delay: 0.03s !important;
}

.kop-filter-chip:active { transform: scale3d(0.95, 0.95, 1) !important; }
.kop-filter-chip.sheet-open { border-color: #fbbf24 !important; }
.kop-filter-arrow { transition: transform 0.28s cubic-bezier(0.34, 1.56, 0.64, 1) !important; }
.kop-filter-chip.sheet-open .kop-filter-arrow { transform: rotate(180deg) !important; color: #fbbf24 !important; }

/* 3. Menú de sugerencias del buscador (Películas y Actores) OPACO + BLUR PROFUNDO */
#suggest-box,
#suggest-box.suggest-box,
#suggest-box.kop-gold-card {
  background: linear-gradient(180deg, rgba(18, 14, 9, 0.96) 0%, rgba(10, 8, 5, 0.98) 100%) !important;
  backdrop-filter: blur(28px) saturate(180%) !important;
  -webkit-backdrop-filter: blur(28px) saturate(180%) !important;
  border: 1.5px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 16px !important;
  box-shadow: 0 22px 55px rgba(0, 0, 0, 0.96), 0 0 0 1px rgba(0, 0, 0, 0.9) !important;
  z-index: 99999 !important;
}
#suggest-box .suggest-item {
  background: rgba(255, 255, 255, 0.025) !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.09) !important;
  padding: 10px 12px !important;
}
#suggest-box .suggest-item:hover,
#suggest-box .suggest-item.active {
  background: rgba(180, 83, 9, 0.32) !important;
  border-left: 3px solid #fbbf24 !important;
}
#suggest-box .suggest-fill-btn {
  background: rgba(69, 26, 3, 0.85) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 8px !important;
}

/* 4. Optimización 120 FPS de las tarjetas */
.kop-card {
  contain: layout paint style !important;
  content-visibility: auto;
  contain-intrinsic-size: 115px 172px;
  backface-visibility: hidden;
  transform: translateZ(0);
  box-shadow: none !important;
}
</style>

<script>
(function(){
  function initSmoothUX(){
    var modal = document.getElementById('kop-modal');
    var hdr = document.querySelector('.kop-modal-header');
    var fBar = document.querySelector('.kop-filters-bar');
    var sInp = document.getElementById('search-inp');
    if(!modal || !hdr || !fBar) return;

    // Acoplar fBar dentro de hdr para que position:absolute; top:100% funcione sin saltos
    if(fBar.parentElement !== hdr){
      hdr.appendChild(fBar);
    }

    var lastY = modal.scrollTop || 0;
    var isHidden = false;
    var ticking = false;

    // Reacción inmediata al primer movimiento hacia abajo (y > 10px)
    modal.addEventListener('scroll', function(){
      if(!ticking){
        window.requestAnimationFrame(function(){
          var y = modal.scrollTop;
          var dy = y - lastY;
          if(!isHidden && y > 10 && dy > 2){
            isHidden = true;
            fBar.classList.add('kop-filters-hidden');
          } else if(isHidden && (dy < -5 || y <= 8)){
            isHidden = false;
            fBar.classList.remove('kop-filters-hidden');
          }
          lastY = y > 0 ? y : 0;
          ticking = false;
        });
        ticking = true;
      }
    }, {passive: true});

    // Cuando tocas el buscador para escribir, esconder los 4 botones de atrás automáticamente
    if(sInp){
      sInp.addEventListener('focus', function(){
        isHidden = true;
        fBar.classList.add('kop-filters-hidden');
      });
      sInp.addEventListener('blur', function(){
        setTimeout(function(){
          var sBox = document.getElementById('suggest-box');
          var boxOpen = sBox && sBox.style.display === 'block';
          if(!boxOpen && modal.scrollTop <= 15){
            isHidden = false;
            fBar.classList.remove('kop-filters-hidden');
          }
        }, 180);
      });
    }

    var origOpen = window.openKopSheet;
    if(typeof origOpen === 'function' && !origOpen._v3){
      window.openKopSheet = function(key){
        document.querySelectorAll('.kop-filter-chip').forEach(function(c){ c.classList.remove('sheet-open'); });
        var btn = document.getElementById('kop-btn-' + key);
        if(btn) btn.classList.add('sheet-open');
        origOpen(key);
      };
      window.openKopSheet._v3 = true;
    }

    var origClose = window.closeKopSheet;
    if(typeof origClose === 'function' && !origClose._v3){
      window.closeKopSheet = function(){
        document.querySelectorAll('.kop-filter-chip').forEach(function(c){ c.classList.remove('sheet-open'); });
        origClose();
      };
      window.closeKopSheet._v3 = true;
    }
  }

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', initSmoothUX);
  } else {
    initSmoothUX();
  }
})();
</script>
<style>
/* === FIX TARJETAS PORTALES (DONTORRENT, GRANTORRENT, ETC) === */
.grid-cards {
  display: grid !important;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) !important;
  width: 100% !important;
  max-width: 100% !important;
  box-sizing: border-box !important;
}
.ext-btn-card {
  min-width: 0 !important;
  max-width: 100% !important;
  width: 100% !important;
  overflow: hidden !important;
  box-sizing: border-box !important;
}
.ext-btn-card > div {
  min-width: 0 !important;
  max-width: 100% !important;
  width: 100% !important;
}
.ext-site, .ext-query {
  display: block !important;
  width: 100% !important;
  max-width: 100% !important;
  white-space: nowrap !important;
  overflow: hidden !important;
  text-overflow: ellipsis !important;
}
.portal-badges-row {
  width: 100% !important;
  max-width: 100% !important;
  min-width: 0 !important;
}
</style>
<!-- === KOP PREMIUM MENU & ANIMATIONS END === -->
<!-- === KOP MULTI FILTER 10BIT & BLURAY START === -->
<style>
.filter-container {
  display: flex !important;
  flex-wrap: wrap !important;
  gap: 7px !important;
  margin: 10px 0 14px 0 !important;
}
.filter-btn {
  transition: transform 0.14s ease, box-shadow 0.18s ease, background 0.18s ease, border-color 0.18s ease !important;
}
.filter-btn:active {
  transform: scale(0.94) !important;
}
/* Estado iluminado claro cuando seleccionas 1 o varios filtros a la vez */
.filter-btn.active {
  background: linear-gradient(135deg, #b45309 0%, #78350f 100%) !important;
  border: 1.5px solid #fbbf24 !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  box-shadow: 0 0 14px rgba(251, 191, 36, 0.45), inset 0 1px 1px rgba(255, 255, 255, 0.3) !important;
}
.kop-empty-combo-msg {
  background: rgba(24, 19, 12, 0.85);
  border: 1px dashed rgba(252, 211, 77, 0.4);
  border-radius: 14px;
  padding: 18px 14px;
  text-align: center;
  color: #fde68a;
  font-size: 0.83rem;
  margin: 10px 0;
  display: none;
}
</style>
<script>
window.applySectionFilters = function(scopeId) {
  const container = typeof scopeId === 'string' ? document.getElementById(scopeId) : (scopeId || document);
  if (!container) return;

  const filterTypes = ['instant_rd', '1080', 'multi', 'latino', '10bit', 'bluray'];
  const activeTypes = filterTypes.filter(t => {
    const b = container.querySelector('.filter-btn-' + t);
    return b && b.classList.contains('active');
  });

  const cards = container.querySelectorAll('.torrent-card');
  let visibleCount = 0;

  cards.forEach(c => {
    if (activeTypes.length === 0) {
      c.style.display = 'block';
      visibleCount++;
      return;
    }

    const titleEl = c.querySelector('.torrent-title');
    const rawText = ((titleEl ? titleEl.textContent : '') + ' ' + (c.textContent || '')).toLowerCase();

    const matchesAll = activeTypes.every(type => {
      if (type === 'instant_rd') return c.dataset.instant === 'true';
      if (type === '1080') return c.dataset.quality === '1080p' || /\b1080p?\b/i.test(rawText);
      if (type === 'multi') return c.dataset.multi === 'true' || /\b(multi|dual)\b/i.test(rawText);
      if (type === 'latino') return c.dataset.latino === 'true' || /\b(latino|lat)\b/i.test(rawText);
      if (type === '10bit') return /(10[\s._-]*bits?|hi10p?|yuv420p10)/i.test(rawText);
      if (type === 'bluray') return /\b(blu[\s._-]*ray|bd[\s._-]*(rip|remux|r|25|50)|br[\s._-]*rip|bdr|bdremux)\b/i.test(rawText);
      return true;
    });

    if (matchesAll) {
      c.style.display = 'block';
      visibleCount++;
    } else {
      c.style.display = 'none';
    }
  });

  let emptyMsg = container.querySelector('.kop-empty-combo-msg');
  if (cards.length > 0 && visibleCount === 0 && activeTypes.length > 0) {
    if (!emptyMsg) {
      emptyMsg = document.createElement('div');
      emptyMsg.className = 'kop-empty-combo-msg';
      emptyMsg.innerHTML = '⚠️ Ningún torrent cumple todos los filtros seleccionados a la vez.<br><small style="color:#d6d3d1;">Toca alguno de los botones encendidos para desactivarlo.</small>';
      const firstCard = cards[0];
      firstCard.parentNode.insertBefore(emptyMsg, firstCard);
    }
    emptyMsg.style.display = 'block';
  } else if (emptyMsg) {
    emptyMsg.style.display = 'none';
  }
};

window.toggleFilter = function(type, scopeId) {
  const container = scopeId ? document.getElementById(scopeId) : document;
  if (!container) return;
  const btn = container.querySelector('.filter-btn-' + type);
  if (!btn) return;

  // Alternar SOLO el botón tocado permitiendo combinar varios a la vez
  btn.classList.toggle('active');
  window.applySectionFilters(container);
};
</script>
<!-- === KOP MULTI FILTER 10BIT & BLURAY END === -->



<!-- === KOP LUXURY PREVIEW MODAL START === -->
<style>
/* Efecto táctil al mantener presionada una película (3D Touch) */
.kop-card {
  transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1), border-color 0.2s ease !important;
}
.kop-card.kop-holding {
  transform: scale3d(0.92, 0.92, 1) !important;
  border-color: #fbbf24 !important;
}

/* Fondo oscuro fluido sin blur pesado que trabe la apertura */
#kop-preview.kop-preview-backdrop {
  background: rgba(5, 4, 3, 0.86) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  opacity: 0;
  transition: opacity 0.26s cubic-bezier(0.22, 1, 0.36, 1) !important;
}
#kop-preview.kop-preview-backdrop.open {
  opacity: 1 !important;
}

/* Tarjeta principal de vista previa en Obsidiana y Oro Imperial */
#kop-preview .kop-preview-dialog {
  background: linear-gradient(175deg, #1d160f 0%, #110d09 55%, #090705 100%) !important;
  border: 1.5px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 24px !important;
  box-shadow: 0 25px 60px rgba(0, 0, 0, 0.95), 0 0 35px rgba(180, 83, 9, 0.22), inset 0 1px 1px rgba(254, 243, 199, 0.25) !important;
  will-change: transform, opacity;
  transform: scale3d(0.86, 0.86, 1) translate3d(0, 24px, 0) !important;
  opacity: 0;
  transition:
    transform 0.34s cubic-bezier(0.16, 1, 0.3, 1),
    opacity 0.24s ease !important;
  font-family: 'Plus Jakarta Sans', 'Outfit', sans-serif !important;
}
#kop-preview.open .kop-preview-dialog {
  transform: scale3d(1, 1, 1) translate3d(0, 0, 0) !important;
  opacity: 1 !important;
}

/* Contenedor de video con marco inferior dorado sutil */
#kop-preview .kop-preview-video-container {
  background: #050403 !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.2) !important;
}
#kop-preview .kop-preview-video-container a[href*="youtube"] {
  background: rgba(20, 15, 9, 0.9) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 8px !important;
  font-family: 'Plus Jakarta Sans', sans-serif !important;
}

/* Título, insignias y sinopsis */
#kop-preview .kop-preview-title {
  font-family: 'Cinzel Decorative', 'Plus Jakarta Sans', serif !important;
  font-size: 1.28rem !important;
  font-weight: 900 !important;
  color: #fde68a !important;
  letter-spacing: 0.02em !important;
  text-shadow: 0 2px 12px rgba(180, 83, 9, 0.35) !important;
}
#kop-preview .kop-preview-badge {
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.32) !important;
  color: #fef3c7 !important;
  border-radius: 8px !important;
  padding: 4px 10px !important;
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-size: 0.74rem !important;
  font-weight: 700 !important;
}
#kop-preview .kop-preview-synopsis {
  font-family: 'Plus Jakarta Sans', -apple-system, sans-serif !important;
  font-size: 0.86rem !important;
  color: #e7e5e4 !important;
  line-height: 1.58 !important;
}

/* Pastillas de Actores, Sagas y botón Guardar dentro de la sinopsis */
#kop-preview .kop-preview-synopsis a[href^="/actor/"] {
  background: linear-gradient(180deg, rgba(42, 33, 21, 0.92), rgba(22, 17, 11, 0.96)) !important;
  border: 1px solid rgba(252, 211, 77, 0.35) !important;
  color: #fef3c7 !important;
  border-radius: 20px !important;
  padding: 4px 11px 4px 4px !important;
  font-weight: 700 !important;
  box-shadow: 0 3px 10px rgba(0, 0, 0, 0.5) !important;
}
#kop-preview .kop-preview-synopsis a[href^="/actor/"] img {
  border: 1.5px solid #fbbf24 !important;
}
#kop-preview .kop-preview-synopsis a[href^="/?q="] {
  background: rgba(69, 26, 3, 0.75) !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  color: #fde68a !important;
  border-radius: 8px !important;
  font-weight: 700 !important;
}
#kop-preview .kop-preview-synopsis button {
  margin-top: 12px !important;
  padding: 10px 14px !important;
  border-radius: 12px !important;
  background: rgba(45, 32, 18, 0.85) !important;
  border: 1px solid rgba(252, 211, 77, 0.4) !important;
  color: #fde68a !important;
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-size: 0.82rem !important;
  transition: transform 0.14s ease !important;
}
#kop-preview .kop-preview-synopsis button:active {
  transform: scale3d(0.97, 0.97, 1) !important;
}

/* Botones principales inferiores: Buscar Torrents Ahora + Cerrar */
#kop-preview .kop-preview-btn-search {
  background: linear-gradient(135deg, #d97706 0%, #b45309 55%, #78350f 100%) !important;
  border: 1.5px solid #fcd34d !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border-radius: 14px !important;
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-size: 0.9rem !important;
  box-shadow: 0 6px 20px rgba(180, 83, 9, 0.45), inset 0 1px 1px rgba(255, 255, 255, 0.35) !important;
  transition: transform 0.15s cubic-bezier(0.34, 1.56, 0.64, 1) !important;
}
#kop-preview .kop-preview-btn-search:active {
  transform: scale3d(0.96, 0.96, 1) !important;
}
#kop-preview .kop-preview-btn-close {
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border-radius: 14px !important;
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 700 !important;
  transition: transform 0.15s ease !important;
}
#kop-preview .kop-preview-btn-close:active {
  transform: scale3d(0.95, 0.95, 1) !important;
}
</style>

<script>
(function(){
  var holdVisualTimer = null;
  var heldCard = null;

  function clearHoldVisual(){
    if(holdVisualTimer) { clearTimeout(holdVisualTimer); holdVisualTimer = null; }
    if(heldCard) { heldCard.classList.remove('kop-holding'); heldCard = null; }
  }

  document.addEventListener('touchstart', function(e){
    var card = e.target.closest('.kop-card');
    if(!card) return;
    clearHoldVisual();
    heldCard = card;
    holdVisualTimer = setTimeout(function(){
      if(heldCard) heldCard.classList.add('kop-holding');
    }, 85);
  }, {passive: true});

  document.addEventListener('touchmove', clearHoldVisual, {passive: true});
  document.addEventListener('touchend', clearHoldVisual, {passive: true});
  document.addEventListener('touchcancel', clearHoldVisual, {passive: true});

  // Retrasar el iframe pesado de YouTube 220ms para que la animación de apertura vaya a 120 FPS
  var vBox = document.getElementById('kop-preview-video-box');
  if(vBox && Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML')){
    var origDesc = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
    Object.defineProperty(vBox, 'innerHTML', {
      set: function(val){
        if(typeof val === 'string' && val.indexOf('<iframe') !== -1){
          origDesc.set.call(this, '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:#fde68a;font-size:0.82rem;font-weight:700;">🎬 Abriendo tráiler...</div>');
          var self = this;
          setTimeout(function(){
            var p = document.getElementById('kop-preview');
            if(p && p.classList.contains('open')){
              origDesc.set.call(self, val);
            }
          }, 220);
        } else {
          origDesc.set.call(this, val);
        }
      },
      get: function(){
        return origDesc.get.call(this);
      }
    });
  }
})();
</script>
<!-- === KOP LUXURY PREVIEW MODAL END === -->




<!-- === KOP VAULT DRAWER START === -->
<style>
.kop-vault-trigger-btn {
 background: linear-gradient(135deg, #d97706 0%, #92400e 100%) !important;
 border: 1.5px solid #fcd34d !important;
 color: #fffbeb !important;
 -webkit-text-fill-color: #fffbeb !important;
 padding: 7px 13px !important;
 border-radius: 12px !important;
 font-family: 'Plus Jakarta Sans', sans-serif !important;
 font-size: 0.8rem !important;
 font-weight: 800 !important;
 display: inline-flex !important;
 align-items: center !important;
 gap: 6px !important;
 cursor: pointer !important;
 z-index: 150 !important;
}
.kop-vault-edge-tab {
 position: fixed !important;
 right: 0 !important;
 top: 48% !important;
 transform: translate3d(0, -50%, 0) !important;
 z-index: 10040 !important;
 background: linear-gradient(180deg, #b45309, #78350f) !important;
 border: 1.5px solid #fbbf24 !important;
 border-right: none !important;
 border-radius: 14px 0 0 14px !important;
 padding: 10px 7px !important;
 color: #fffbeb !important;
 font-size: 0.78rem !important;
 font-weight: 900 !important;
 cursor: pointer !important;
 writing-mode: vertical-rl;
 text-orientation: mixed;
 letter-spacing: 1px;
 backface-visibility: hidden;
}
.kop-vault-backdrop {
 position: fixed !important;
 inset: 0 !important;
 background: rgba(4, 3, 2, 0.82) !important;
 backdrop-filter: none !important;
 -webkit-backdrop-filter: none !important;
 z-index: 10080 !important;
 opacity: 0;
 pointer-events: none;
 will-change: opacity;
 transition: opacity 0.22s ease-out !important;
}
.kop-vault-backdrop.open {
 opacity: 1 !important;
 pointer-events: auto !important;
}
.kop-vault-drawer {
 position: fixed !important;
 top: 0 !important;
 right: 0 !important;
 bottom: 0 !important;
 width: 92vw !important;
 max-width: 430px !important;
 background: #110d08 !important;
 border-left: 1.5px solid rgba(252, 211, 77, 0.42) !important;
 box-shadow: none !important;
 z-index: 10085 !important;
 display: flex !important;
 flex-direction: column !important;
 contain: layout paint style !important;
 will-change: transform;
 backface-visibility: hidden;
 transform: translate3d(101%, 0, 0);
 transition: transform 0.26s cubic-bezier(0.22, 1, 0.36, 1) !important;
}
.kop-vault-backdrop.open .kop-vault-drawer {
 transform: translate3d(0, 0, 0) !important;
}
.kv-hdr { padding: 14px 14px 10px 14px; border-bottom: 1px solid rgba(253, 230, 138, 0.16); background: #0d0a06; }
.kv-hdr-top { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.kv-title { font-family: 'Cinzel Decorative', serif !important; font-size: 1.02rem !important; font-weight: 900 !important; color: #fde68a !important; }
.kv-close { background: rgba(255,255,255,0.08) !important; border: 1px solid rgba(253,230,138,0.3) !important; color: #fde68a !important; border-radius: 10px !important; padding: 5px 12px !important; font-weight: 800 !important; cursor: pointer; }
.kv-tabs { display: flex; gap: 6px; overflow-x: auto; padding-bottom: 4px; scrollbar-width: none; }
.kv-tabs::-webkit-scrollbar { display: none; }
.kv-tab { flex-shrink: 0; padding: 7px 12px; border-radius: 11px; background: #1c150d !important; border: 1px solid rgba(253, 230, 138, 0.2) !important; color: #d6d3d1 !important; font-family: 'Plus Jakarta Sans', sans-serif !important; font-size: 0.76rem !important; font-weight: 700 !important; cursor: pointer; }
.kv-tab.active { background: linear-gradient(135deg, #b45309, #78350f) !important; border-color: #fbbf24 !important; color: #fffbeb !important; -webkit-text-fill-color: #fffbeb !important; }
.kv-list { flex: 1; overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior: contain; padding: 12px; display: flex; flex-direction: column; gap: 10px; contain: layout style !important; }
.kv-card { display: flex; gap: 11px; background: #18130c !important; border: 1px solid rgba(253, 230, 138, 0.2) !important; border-radius: 15px !important; padding: 10px; contain: layout paint style !important; content-visibility: auto; contain-intrinsic-size: 320px 138px; backface-visibility: hidden; transform: translateZ(0); }
.kv-poster { width: 76px; height: 114px; border-radius: 10px; object-fit: cover; background: #1c160e; flex-shrink: 0; border: 1px solid rgba(252, 211, 77, 0.28); }
.kv-info { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: space-between; }
.kv-item-title { font-family: 'Plus Jakarta Sans', sans-serif !important; font-size: 0.88rem !important; font-weight: 800 !important; color: #fde68a !important; line-height: 1.22; }
.kv-badges { display: flex; flex-wrap: wrap; gap: 5px; margin: 4px 0; }
.kv-badge { font-size: 0.65rem; font-weight: 700; padding: 2px 7px; border-radius: 6px; background: #2b1605; border: 1px solid rgba(252, 211, 77, 0.32); color: #fef3c7; }
.kv-syn { font-family: 'Plus Jakarta Sans', sans-serif !important; font-size: 0.73rem !important; color: #d6d3d1 !important; line-height: 1.35; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; margin-bottom: 7px; }
.kv-actions { display: flex; gap: 6px; }

.kv-top-line { display: flex; align-items: flex-start; justify-content: space-between; gap: 6px; }
.kv-btn-del {
 flex-shrink: 0; width: 24px; height: 24px; border-radius: 7px !important;
 background: rgba(127, 29, 29, 0.35) !important;
 border: 1px solid rgba(248, 113, 113, 0.4) !important;
 color: #fca5a5 !important; -webkit-text-fill-color: #fca5a5 !important;
 font-size: 0.72rem !important; font-weight: 900 !important;
 display: inline-flex !important; align-items: center !important; justify-content: center !important;
 cursor: pointer !important; padding: 0 !important;
 transition: transform 0.14s ease, background 0.14s ease !important;
}
.kv-btn-del:active { transform: scale(0.9) !important; background: #991b1b !important; }

.kv-btn-trailer, .kv-btn-search { flex: 1; padding: 7px 8px !important; border-radius: 9px !important; font-family: 'Plus Jakarta Sans', sans-serif !important; font-size: 0.73rem !important; font-weight: 800 !important; cursor: pointer; text-align: center; }
.kv-btn-trailer { background: #361804 !important; border: 1px solid rgba(252, 211, 77, 0.42) !important; color: #fde68a !important; }
.kv-btn-search { background: linear-gradient(135deg, #d97706, #92400e) !important; border: 1px solid #fcd34d !important; color: #fffbeb !important; -webkit-text-fill-color: #fffbeb !important; }
</style>

<button type="button" class="kop-vault-edge-tab" onclick="openKopVault()" title="Abrir Películas Para Ver">🎥 NOTAS</button>

<div id="kop-vault-backdrop" class="kop-vault-backdrop" onclick="if(event.target===this)closeKopVault()">
 <div class="kop-vault-drawer" id="kop-vault-drawer">
  <div class="kv-hdr">
   <div class="kv-hdr-top">
    <div class="kv-title" id="kv-main-title">🎥 PELÍCULAS PARA VER</div>
    <button type="button" class="kv-close" onclick="closeKopVault()">✕</button>
   </div>
   <input type="text" id="kv-search-inp" placeholder="🔍 Buscar título en tu nota..." oninput="window.filterKopVaultSearch()" style="width:100%;margin-bottom:9px;padding:8px 12px;border-radius:10px;border:1px solid rgba(253,230,138,0.28);background:#18120b;color:#fffbeb;font-size:0.8rem;outline:none;" />
   <div class="kv-tabs">
    <button type="button" class="kv-tab active" onclick="filterKopVault('all', this)">✨ Todo</button>
    <button type="button" class="kv-tab" onclick="filterKopVault('peliculas', this)">🎬 Películas</button>
    <button type="button" class="kv-tab" onclick="filterKopVault('series', this)">📺 Series</button>
    <button type="button" class="kv-tab" onclick="filterKopVault('novelas', this)">🌹 Novelas</button>
    <button type="button" class="kv-tab" onclick="filterKopVault('anime', this)">🎌 Anime</button>
   </div>
  </div>
  <div class="kv-list" id="kop-vault-list"></div>
 </div>
</div>

<script>
(function(){
 var vaultData = [];
 var filteredData = [];
 var renderedCount = 0;
 var PAGE_SIZE = 18;
 var currentCat = 'all';

 function escAttr(s){
  return String(s || '').split('&').join('&amp;').split('"').join('&quot;').split("'").join('&#39;').split('<').join('&lt;').split('>').join('&gt;');
 }

 function injectTopBtn(){
  var topRow = document.querySelector('.kop-modal-header-top');
  if(topRow && !document.getElementById('kop-vault-btn')){
   var btn = document.createElement('button');
   btn.type = 'button';
   btn.id = 'kop-vault-btn';
   btn.className = 'kop-vault-trigger-btn';
   btn.innerHTML = '🎥 Para Ver';
   btn.onclick = function(){ window.openKopVault(); };
   topRow.appendChild(btn);
  }
 }
 injectTopBtn();

 // Pre-cargar datos en segundo plano para que al tocar la pestaña abra en 0ms
 function prefetchVault(){
  if(vaultData.length > 0) return;
  fetch('/api/kop/vault').then(function(r){ return r.json(); }).then(function(d){
   vaultData = d.items || [];
   var tEl = document.getElementById('kv-main-title');
   if(tEl && vaultData.length) tEl.textContent = '🎥 PELÍCULAS PARA VER (' + vaultData.length + ')';
  }).catch(function(){});
 }
 document.addEventListener('DOMContentLoaded', function(){
  injectTopBtn();
  setTimeout(prefetchVault, 3500);
 });

 function buildCardHtml(it){
  var safeT = escAttr(it.title || '');
  var safeOrig = escAttr(it.orig || it.title || '');
  var safeSub = escAttr(it.sub || '');
  var safeSyn = escAttr(it.overview || '');
  var poster = it.poster || 'https://placehold.co/200x300/14100a/fde68a?text=Cine';
  return '<div class="kv-card">' +
   '<img class="kv-poster" src="' + poster + '" loading="lazy" decoding="async" />' +
   '<div class="kv-info">' +
    '<div>' +
     '<div class="kv-top-line"><div class="kv-item-title">' + safeT + '</div><button type="button" class="kv-btn-del" data-title="' + safeT + '" data-orig="' + safeOrig + '" title="Quitar de la lista">✕</button></div>' +
     '<div class="kv-badges">' +
      '<span class="kv-badge">' + safeSub + '</span>' +
      (it.year ? '<span class="kv-badge">' + it.year + '</span>' : '') +
      '<span class="kv-badge">★ ' + (it.rating || '8.0') + '</span>' +
     '</div>' +
     '<div class="kv-syn">' + safeSyn + '</div>' +
    '</div>' +
    '<div class="kv-actions">' +
     '<button type="button" class="kv-btn-trailer" data-id="' + (it.id || 0) + '" data-type="' + (it.type || 'movie') + '" data-title="' + safeT + '">▶️ Tráiler & Ficha</button>' +
     '<button type="button" class="kv-btn-search" data-id="' + (it.id || '') + '" data-type="' + (it.type || 'movie') + '" data-orig="' + safeOrig + '">🔍 Buscar</button>' +
    '</div>' +
   '</div>' +
  '</div>';
 }

 function appendNextBatch(){
  var listEl = document.getElementById('kop-vault-list');
  if(!listEl || renderedCount >= filteredData.length) return;
  var slice = filteredData.slice(renderedCount, renderedCount + PAGE_SIZE);
  renderedCount += slice.length;
  var html = '';
  for(var i = 0; i < slice.length; i++){
   html += buildCardHtml(slice[i]);
  }
  listEl.insertAdjacentHTML('beforeend', html);
 }

 function renderVaultList(){
  var listEl = document.getElementById('kop-vault-list');
  if(!listEl) return;
  var inp = document.getElementById('kv-search-inp');
  var qVal = (inp ? inp.value : '').toLowerCase().trim();
  filteredData = vaultData.filter(function(x){
   var mCat = (currentCat === 'all' || x.cat === currentCat);
   var mQ = !qVal || (x.title||'').toLowerCase().indexOf(qVal) !== -1 || (x.orig||'').toLowerCase().indexOf(qVal) !== -1 || (x.sub||'').toLowerCase().indexOf(qVal) !== -1;
   return mCat && mQ;
  });
  renderedCount = 0;
  listEl.scrollTop = 0;
  if(filteredData.length === 0){
   listEl.innerHTML = '<div style="text-align:center;padding:30px;color:#9ca3af;">No se encontraron resultados.</div>';
   return;
  }
  listEl.innerHTML = '';
  appendNextBatch();
 }

 // Scroll infinito ligero dentro del menú lateral (carga de 18 en 18 sin lag)
 var listBox = document.getElementById('kop-vault-list');
 if(listBox){
  var scrollTick = false;
  listBox.addEventListener('scroll', function(){
   if(!scrollTick){
    window.requestAnimationFrame(function(){
     if(listBox.scrollTop + listBox.clientHeight >= listBox.scrollHeight - 320){
      appendNextBatch();
     }
     scrollTick = false;
    });
    scrollTick = true;
   }
  }, {passive: true});
 }

 window.openKopVault = function(){
  var vb = document.getElementById('kop-vault-backdrop');
  if(!vb) return;
  vb.classList.add('open');
  var listEl = document.getElementById('kop-vault-list');
  if(vaultData.length > 0){
   if(listEl && listEl.children.length === 0){
    setTimeout(renderVaultList, 180);
   }
   return;
  }
  if(listEl) listEl.innerHTML = '<div style="text-align:center;padding:35px;color:#fde68a;">⏳ Cargando colección...</div>';
  fetch('/api/kop/vault').then(function(r){ return r.json(); }).then(function(d){
   vaultData = d.items || [];
   setTimeout(renderVaultList, 120);
  }).catch(function(){});
 };

 window.closeKopVault = function(){
  var vb = document.getElementById('kop-vault-backdrop');
  if(vb) vb.classList.remove('open');
 };

 window.filterKopVaultSearch = function(){ renderVaultList(); };

 window.filterKopVault = function(cat, btnEl){
  currentCat = cat;
  document.querySelectorAll('.kv-tab').forEach(function(t){ t.classList.remove('active'); });
  if(btnEl) btnEl.classList.add('active');
  renderVaultList();
 };

 document.addEventListener('click', function(e){
  var dBtn = e.target.closest('.kv-btn-del');
  if(dBtn){
   e.preventDefault(); e.stopPropagation();
   var tDel = (dBtn.getAttribute('data-title') || '').toLowerCase();
   var oDel = (dBtn.getAttribute('data-orig') || '').toLowerCase();
   var cardEl = dBtn.closest('.kv-card');
   if(cardEl){
    cardEl.style.transition = 'transform 0.2s ease, opacity 0.2s ease';
    cardEl.style.transform = 'translate3d(45px, 0, 0)';
    cardEl.style.opacity = '0';
    setTimeout(function(){ cardEl.remove(); appendNextBatch(); }, 200);
   }
   vaultData = vaultData.filter(function(x){
    return (x.title||'').toLowerCase() !== tDel && (x.orig||'').toLowerCase() !== oDel;
   });
   filteredData = filteredData.filter(function(x){
    return (x.title||'').toLowerCase() !== tDel && (x.orig||'').toLowerCase() !== oDel;
   });
   var tEl = document.getElementById('kv-main-title');
   if(tEl) tEl.textContent = '🎥 PELÍCULAS PARA VER (' + vaultData.length + ')';
   fetch('/api/kop/vault/remove', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({title: tDel, orig: oDel})
   }).catch(function(){});
   return;
  }
  var tBtn = e.target.closest('.kv-btn-trailer');
  if(tBtn){
   e.preventDefault(); e.stopPropagation();
   openKopPreview(tBtn.getAttribute('data-id') || 0, tBtn.getAttribute('data-type') || 'movie', tBtn.getAttribute('data-title') || '');
   return;
  }
  var sBtn = e.target.closest('.kv-btn-search');
  if(sBtn){
   e.preventDefault(); e.stopPropagation();
   window.closeKopVault();
   window.kopTargetType = sBtn.getAttribute('data-type') || 'movie';
   window.kopTargetId = sBtn.getAttribute('data-id') || '';
   executeKopSearch(sBtn.getAttribute('data-orig') || '');
   return;
  }
 });
})();
</script>
<!-- === KOP VAULT DRAWER END === -->
<!-- === KOP VIP LOADER FIX START === -->
<style>
#search-skeleton-container {
 position: fixed !important;
 inset: 0 !important;
 width: 100vw !important;
 height: 100vh !important;
 z-index: 999990 !important;
 background: radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.98) 0%, rgba(14, 11, 8, 0.99) 60%, #080705 100%) !important;
 display: none;
 align-items: center !important;
 justify-content: center !important;
 padding: 16px !important;
 box-sizing: border-box !important;
 opacity: 0;
 transition: opacity 0.25s ease-out !important;
}
#search-skeleton-container.vip-active {
 display: flex !important;
 opacity: 1 !important;
}
.vip-cancel-btn {
 margin-top: 14px;
 background: rgba(255, 255, 255, 0.08);
 border: 1px solid rgba(253, 230, 138, 0.28);
 color: #fde68a;
 border-radius: 12px;
 padding: 7px 18px;
 font-size: 0.78rem;
 font-weight: 700;
 cursor: pointer;
 transition: background 0.15s ease;
}
.vip-cancel-btn:active {
 background: rgba(239, 68, 68, 0.3);
 border-color: #ef4444;
 color: #fff;
}
</style>
<script>
(function(){
 var safetyTimer = null;
 var progressInterval = null;

 function dismissLoader(){
  clearTimeout(safetyTimer);
  clearInterval(progressInterval);
  var skel = document.getElementById('search-skeleton-container');
  if(skel){
   skel.classList.remove('vip-active');
   skel.style.display = 'none';
  }
  var main = document.getElementById('main-search-content');
  if(main) main.style.display = 'block';
  var aiBar = document.querySelector('.search-view-ai-bar');
  if(aiBar) aiBar.style.display = 'block';
 }
 window.dismissSearchLoader = dismissLoader;

 function initGlobalVipLoader(){
  var skel = document.getElementById('search-skeleton-container');
  if(skel){
   // Si ya hay resultados en pantalla, asegurar que el loader esté oculto
   var hasResults = document.querySelectorAll('.torrent-card').length > 0;
   if(hasResults || location.search.indexOf('q=') !== -1){
    dismissLoader();
   }
   if(skel.parentElement !== document.body){
    document.body.appendChild(skel);
   }
   // Agregar botón cancelar si no lo tiene
   var heroCard = skel.querySelector('.kop-vip-hero-card');
   if(heroCard && !heroCard.querySelector('.vip-cancel-btn')){
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'vip-cancel-btn';
    btn.textContent = '✕ Cancelar espera';
    btn.onclick = dismissLoader;
    heroCard.appendChild(btn);
   }
  }
 }

 // Si el navegador vuelve desde memoria (Atrás/Adelante), cerrar el loader al instante
 window.addEventListener('pageshow', dismissLoader);
 document.addEventListener('DOMContentLoaded', initGlobalVipLoader);

 window.triggerSearchLoading = function(targetText){
  var inp = document.getElementById('search-inp');
  var rawQ = (targetText || (inp ? inp.value : '') || '').trim();
  if(/^magnet:[?]/i.test(rawQ)) return false;
  var qVal = rawQ || 'Película';

  var meta = window.kopLoadingMeta || {};
  if(!meta.poster && typeof currentSuggestions !== 'undefined' && currentSuggestions.length > 0){
   var s0 = currentSuggestions[0];
   if(s0 && s0.poster){
    meta.poster = s0.poster.replace('/w92/', '/w500/');
    meta.year = s0.year || '';
    meta.rating = s0.media_type || '';
   }
  }

  var tEl = document.getElementById('vip-load-title');
  if(tEl) tEl.textContent = qVal;

  var pBox = document.getElementById('vip-load-poster-box');
  var heroPoster = document.querySelector('.movie-hero img')?.src || '';
  var posterUrl = meta.poster || heroPoster || '';
  if(pBox){
   pBox.innerHTML = posterUrl
    ? '<img src="' + posterUrl + '" alt="Poster" />'
    : '<div class="kop-vip-poster-fallback">🎬</div>';
  }

  var yEl = document.getElementById('vip-load-year');
  if(yEl){
   if(meta.year){ yEl.textContent = meta.year; yEl.style.display = 'inline-block'; }
   else { yEl.style.display = 'none'; }
  }
  var rEl = document.getElementById('vip-load-rating');
  if(rEl){
   if(meta.rating){ rEl.textContent = meta.rating; rEl.style.display = 'inline-block'; }
   else { rEl.style.display = 'none'; }
  }

  var vBar = document.getElementById('vip-load-bar');
  if(vBar) vBar.style.width = '20%';

  function setStep(idx, state){
   var s = document.getElementById('vip-step-' + idx);
   var ic = document.getElementById('vip-ico-' + idx);
   if(!s || !ic) return;
   s.className = 'kop-vip-step ' + state;
   if(state === 'active') ic.innerHTML = '<span class="kop-step-spinner"></span>';
   else if(state === 'done') ic.innerHTML = '<span style="color:#fbbf24;">✓</span>';
   else ic.textContent = '⏳';
  }

  setStep(1, 'active'); setStep(2, ''); setStep(3, ''); setStep(4, '');
  setTimeout(function(){ setStep(1, 'done'); setStep(2, 'active'); if(vBar) vBar.style.width = '48%'; }, 400);
  setTimeout(function(){ setStep(2, 'done'); setStep(3, 'active'); if(vBar) vBar.style.width = '75%'; }, 900);
  setTimeout(function(){ setStep(3, 'done'); setStep(4, 'active'); if(vBar) vBar.style.width = '88%'; }, 1500);

  // Avanzar suavemente la barra hacia el 98% sin congelarse
  var curW = 88;
  clearInterval(progressInterval);
  progressInterval = setInterval(function(){
   if(curW < 98 && vBar){
    curW += 1.5;
    vBar.style.width = curW + '%';
   }
  }, 350);

  var sBox = document.getElementById('suggest-box');
  if(sBox) sBox.style.display = 'none';

  var skel = document.getElementById('search-skeleton-container');
  if(skel){
   skel.style.display = 'flex';
   skel.classList.add('vip-active');
  }

  // Límite de seguridad: si pasan 7 segundos, ocultar el loader para no dejar la pantalla bloqueada
  clearTimeout(safetyTimer);
  safetyTimer = setTimeout(dismissLoader, 7000);
 };

 window.executeKopSearch = function(title){
  if(!title || !title.trim()) return;
  title = title.replace(/\[([sS]\d+[eE]\d+)\]/g, "$1").trim();
  try { closeKopPreview(); } catch(e){}
  try { closeKopSheet(); } catch(e){}
  var searchInp = document.getElementById('search-inp');
  if(searchInp) searchInp.value = title;
  window.triggerSearchLoading(title);
  var u = '/?q=' + encodeURIComponent(title) + '&picked=1';
  if(window.kopTargetType === 'tv' || window.kopTargetType === 'anime' || window.kopTargetType === 'kdrama') u += '&type=tv';
  else if(window.kopTargetType === 'movie') u += '&type=movie';
  if(window.kopTargetId) u += '&tmdb_id=' + encodeURIComponent(window.kopTargetId);
  setTimeout(function(){ window.location.href = u; }, 40);
 };
})();
</script>
<!-- === KOP VIP LOADER FIX END === -->
<!-- === KOP STREMIO AUDIO & VIDEO ENGINE START === -->
<svg width="0" height="0" style="position:absolute;pointer-events:none;">
 <defs>
  <filter id="kop-stremio-upscale" color-interpolation-filters="sRGB">
   <feConvolveMatrix order="3" kernelMatrix="0 -0.22 0 -0.22 1.88 -0.22 0 -0.22 0" preserveAlpha="true"/>
  </filter>
 </defs>
</svg>
<style>
#kop-tv-video {
 filter: url(#kop-stremio-upscale) contrast(1.045) saturate(1.04) !important;
 transform: translateZ(0) !important;
}
</style>
<!-- === KOP STREMIO AUDIO & VIDEO ENGINE END === -->
<!-- === KOP DIRECT AUDIO OVERRIDE START === -->
<script>
(function(){
 var auxTrackLoaded = -1;
 var auxLoadTime = 0;

 function startOrResumeAux(v, forceNew) {
  if (!kopDirectAuxAudio) {
   kopDirectAuxAudio = new Audio();
  }
  kopDirectAuxAudio.muted = false;
  kopDirectAuxAudio.volume = 1.0;

  var now = Date.now();
  var vTime = v.currentTime || 0;
  var aTime = kopDirectAudioBase + (kopDirectAuxAudio.currentTime || 0);
  var drift = Math.abs(vTime - aTime);

  // Si se pidió cambio de pista/seek o si hay desfase mayor a 2.2s, recargar /tv_audio en el segundo exacto
  if (forceNew || auxTrackLoaded !== kopTvAudio || !kopDirectAuxAudio.src || (drift > 2.2 && (now - auxLoadTime > 3200))) {
   auxTrackLoaded = kopTvAudio;
   auxLoadTime = now;
   kopDirectAudioBase = vTime;
   kopDirectAuxAudio.src = '/tv_audio?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + vTime.toFixed(2) + '&t=' + now;
   kopDirectAuxAudio.onplaying = function() {
    v.muted = true;
    kopDirectAudioBase = (v.currentTime || 0) - (kopDirectAuxAudio.currentTime || 0);
   };
   kopDirectAuxAudio.load();
   var p = kopDirectAuxAudio.play();
   if (p && p.catch) p.catch(function(){});
   return;
  }

  // Si el evento seeking/waiting del video había pausado el audio auxiliar, reanudarlo inmediatamente
  if (kopDirectAuxAudio.paused && (now - auxLoadTime > 1200)) {
   v.muted = true;
   var p2 = kopDirectAuxAudio.play();
   if (p2 && p2.catch) p2.catch(function(){});
  }
 }

 window.kopSyncAuxAudio = function(forceReload) {
  var v = document.getElementById('kop-tv-video');
  if (!v || kopTvRemux) {
   auxTrackLoaded = -1;
   kopStopAuxAudio();
   if (v) v.muted = false;
   return;
  }
  if (!v.paused && !v.seeking) {
   startOrResumeAux(v, !!forceReload);
  }
 };

 // Vigilante automático cada 450ms exclusivo para el modo Directo (evita que quede en mute tras hacer seek)
 setInterval(function(){
  var modal = document.getElementById('kop-tv-modal');
  var v = document.getElementById('kop-tv-video');
  if (!modal || modal.style.display === 'none' || !v) return;
  if (kopTvRemux) {
   if (kopDirectAuxAudio && kopDirectAuxAudio.src) {
    auxTrackLoaded = -1;
    kopStopAuxAudio();
   }
   v.muted = false;
   return;
  }
  // Estamos en modo Directo (!kopTvRemux)
  if (v.paused || v.seeking || v.readyState < 2) {
   if (kopDirectAuxAudio && !kopDirectAuxAudio.paused) {
    try { kopDirectAuxAudio.pause(); } catch(e){}
   }
   return;
  }
  startOrResumeAux(v, false);
 }, 450);

 // Desbloquear permiso de audio móvil al tocar los botones de Modo o Pista
 document.addEventListener('click', function(e){
  var b = e.target.closest('#kop-tv-mode-btn, #kop-tv-aud-btn, #kop-tv-play-btn');
  if (b) {
   if (!kopDirectAuxAudio) kopDirectAuxAudio = new Audio();
   if (!kopTvRemux && b.id === 'kop-tv-aud-btn') {
    setTimeout(function(){
     var v = document.getElementById('kop-tv-video');
     if (v && !kopTvRemux) startOrResumeAux(v, true);
    }, 100);
   }
  }
 }, true);
})();
</script>
<!-- === KOP DIRECT AUDIO OVERRIDE END === -->
</body></html>"""

DIRECT_CARD_TEMPLATE = """
{% for r in items %}
<div class="torrent-card {% if r.is_multi %}highlight-multi{% endif %}" data-multi="{{ 'true' if r.is_multi else 'false' }}" data-latino="{{ 'true' if r.is_latino else 'false' }}" data-quality="{{ r.quality }}">
  <div class="torrent-title">
    {% if r.is_multi %}<span style="color:#f59e0b; margin-right:3px;">⭐</span>{% endif %}
    {{ r.title }}
  </div>
  <div style="margin-bottom:8px; display:flex; flex-wrap:wrap; gap:4px; align-items:center;">
    <span class="badge badge-source" style="background:#10b981; color:#000; font-weight:bold;">{{ r.source }}</span>
    <span class="badge"><b>{{ r.quality }}</b></span>
    <span class="badge" style="{% if r.is_latino %}background:rgba(168,85,247,0.2); color:#c084fc; border:1px solid rgba(168,85,247,0.3);{% elif r.is_multi %}background:rgba(59,130,246,0.2); color:#93c5fd; border:1px solid rgba(59,130,246,0.3);{% endif %}">{{ r.audio }}</span>
    <span class="badge">{{ r.size }}</span>
    <span class="badge">Seeds: {{ r.seeds }}</span>
  </div>
  <div class="actions-row">
    {% if r.detail_url.startswith('magnet:') %}
    <a class="btn-open" style="background:#059669; color:#fff;" href="{{ r.detail_url }}">
      Descargar / Abrir
    </a>
    {% else %}
    <a class="btn-open" style="background:#059669; color:#fff;" href="/play?url={{ r.detail_url | urlencode }}&source={{ r.source }}">
      Descargar / Abrir
    </a>
    {% endif %}
    {% if subtitles %}
    <button class="btn-sub-toggle" style="background:#1d4ed8; color:#fff;" onclick="toggleSubsDirect({{ start_idx + loop.index0 }})">
      🌩️ Yify ({{ subtitles|length }})
    </button>
    {% endif %}
    <button class="btn-subdivx" onclick="openSubdivxWithCopy('{{ sub_query }}')">
      🔍 SubDivX
    </button>
  </div>
  {% if subtitles %}
  <div id="subs-direct-{{ start_idx + loop.index0 }}" class="sub-vertical-menu">
    <div style="font-size:0.75rem; color:#60a5fa; margin-bottom:8px; font-weight:bold;">
      Subtítulos en Español disponibles para esta película:
    </div>
    {% for s in subtitles %}
    <div class="sub-item-card">
      <div class="sub-item-header">
        <span class="sub-item-uploader">Uploader: {{ s.uploader }}</span>
        <div style="display:flex;gap:5px;"><button type="button" class="sub-dl-btn" style="border:none;cursor:pointer;background:#3b82f6;color:#fff;" onclick="kopSelectSub('/sub_dl?url={{ s.link | urlencode }}', this)">🎯 Usar en Video</button><a class="sub-dl-btn" href="/sub_dl?url={{ s.link | urlencode }}" title="Descarga directa de subtítulo .SRT">Descargar .SRT</a></div>
      </div>
      <div class="sub-item-version">{{ s.version }}</div>
    </div>
    {% endfor %}
  </div>
  {% endif %}
</div>
{% endfor %}
"""

def render_direct_cards_html(items, sub_query, subtitles, start_idx=1):
    return render_template_string(DIRECT_CARD_TEMPLATE, items=items, sub_query=sub_query, subtitles=subtitles, start_idx=start_idx)

@functools.lru_cache(maxsize=256)
def _fetch_tmdb_suggest_cached(q_lower):
    try:
        movies_series = []
        actors = []

        url = f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&query={urllib.parse.quote(q_lower)}&language=es-MX"
        resp = SESSION.get(url, headers=HEADERS, timeout=3.5)
        if resp.status_code == 200:
            data = resp.json()
            items = [
                i for i in data.get('results', [])
                if i.get('media_type') in ('movie', 'tv')
            ]
            items.sort(key=lambda x: x.get('popularity', 0), reverse=True)

            for i in items[:6]:
                date = i.get('release_date') or i.get('first_air_date') or ''
                p = i.get('poster_path')
                movies_series.append({
                    'title_es': i.get('title') or i.get('name') or '',
                    'title_orig': i.get('original_title') or i.get('original_name') or '',
                    'year': date.split('-')[0] if date else '',
                    'known_for': '',
                    'poster': f"https://image.tmdb.org/t/p/w92{p}" if p else None,
                    'media_type': 'Serie' if i.get('media_type') == 'tv' else 'Película',
                    'tmdb_id': i.get('id'),
                    'raw_type': i.get('media_type', 'movie')
                })

        person_url = f"https://api.themoviedb.org/3/search/person?api_key={TMDB_API_KEY}&query={urllib.parse.quote(q_lower)}&language=es-MX"
        person_resp = SESSION.get(person_url, headers=HEADERS, timeout=3.5)
        if person_resp.status_code == 200:
            people = person_resp.json().get('results', [])
            people.sort(key=lambda x: x.get('popularity', 0), reverse=True)

            for person in people[:3]:
                kf_titles = [m.get('title') or m.get('name') or '' for m in person.get('known_for', []) if m.get('title') or m.get('name')]
                known_for_str = ', '.join(kf_titles[:3]) if kf_titles else ''
                actors.append({
                    'title_es': person.get('name') or '',
                    'title_orig': person.get('name') or '',
                    'year': '',
                    'known_for': known_for_str,
                    'poster': (
                        f"https://image.tmdb.org/t/p/w92{person.get('profile_path')}"
                        if person.get('profile_path') else None
                    ),
                    'media_type': 'Actor',
                    'person_id': person.get('id')
                })

        return tuple((movies_series + actors)[:9])

    except Exception as e:
        print(f"[Suggest error] {e}")
    return tuple()
ACTOR_HTML = """
<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>{{ person.name }} - Filmografía y Series</title>
<style>
* {
    box-sizing: border-box;
    -webkit-tap-highlight-color: transparent;
}
body {
    margin: 0;
    padding: 0;
    background: #090c13;
    color: #f1f5f9;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    min-height: 100vh;
}
.actor-container {
    max-width: 1080px;
    margin: 0 auto;
    padding: 16px 12px 60px;
}
.top-nav {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 16px;
    padding-bottom: 12px;
    border-bottom: 1px solid rgba(255,255,255,0.06);
}
.back-btn {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    background: #141c2c;
    color: #cbd5e1;
    text-decoration: none;
    font-size: 0.86rem;
    font-weight: 600;
    padding: 8px 16px;
    border-radius: 20px;
    border: 1px solid #25334a;
    transition: all 0.15s ease;
    cursor: pointer;
}
.back-btn:hover {
    background: #1e293b;
    color: #fff;
    border-color: #3b82f6;
}
.back-btn:active {
    transform: scale(0.96);
}
.brand-hint {
    font-size: 0.78rem;
    color: #64748b;
    font-weight: 500;
}
.actor-profile-card {
    display: flex;
    align-items: center;
    gap: 16px;
    margin-bottom: 20px;
    padding: 14px 16px;
    background: #101624;
    border-radius: 16px;
    border: 1px solid #1e293b;
    box-shadow: 0 4px 20px rgba(0,0,0,0.4);
}
.actor-avatar {
    width: 72px;
    height: 72px;
    border-radius: 50%;
    object-fit: cover;
    object-position: top;
    border: 2.5px solid #3b82f6;
    background: #1e293b;
    flex-shrink: 0;
    box-shadow: 0 4px 14px rgba(0,0,0,0.5);
}
.actor-avatar-placeholder {
    width: 72px;
    height: 72px;
    border-radius: 50%;
    border: 2.5px solid #3b82f6;
    background: #1e293b;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 1.8rem;
    flex-shrink: 0;
}
.actor-info {
    flex: 1;
    min-width: 0;
}
.actor-name {
    font-size: 1.5rem;
    font-weight: 800;
    color: #ffffff;
    margin: 0 0 4px;
    letter-spacing: -0.02em;
    line-height: 1.2;
}
.actor-meta {
    font-size: 0.84rem;
    color: #94a3b8;
    margin: 0;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
}
.actor-badge {
    background: rgba(168,85,247,0.18);
    color: #d8b4fe;
    border: 1px solid rgba(168,85,247,0.35);
    padding: 2px 8px;
    border-radius: 12px;
    font-size: 0.74rem;
    font-weight: 600;
}
.controls-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 20px;
    flex-wrap: wrap;
}
.filter-tabs {
    display: flex;
    gap: 6px;
    background: #101624;
    padding: 4px;
    border-radius: 12px;
    border: 1px solid #1e293b;
}
.tab-btn {
    background: transparent;
    border: none;
    color: #94a3b8;
    padding: 6px 14px;
    border-radius: 8px;
    font-size: 0.82rem;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.15s ease;
}
.tab-btn.active {
    background: #2563eb;
    color: #ffffff;
}
.sort-select {
    background: #101624;
    color: #cbd5e1;
    border: 1px solid #1e293b;
    border-radius: 10px;
    padding: 7px 12px;
    font-size: 0.82rem;
    font-weight: 500;
    cursor: pointer;
    outline: none;
}
.sort-select:focus {
    border-color: #3b82f6;
}
.movie-grid {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 18px 10px;
}
@media (min-width: 600px) {
    .movie-grid {
        grid-template-columns: repeat(4, 1fr);
        gap: 22px 14px;
    }
}
@media (min-width: 900px) {
    .movie-grid {
        grid-template-columns: repeat(5, 1fr);
        gap: 24px 16px;
    }
}
.movie-card {
    cursor: pointer;
    display: flex;
    flex-direction: column;
    min-width: 0;
    transition: transform 0.18s cubic-bezier(0.2, 0, 0, 1);
    user-select: none;
}
.movie-card:hover {
    transform: translateY(-4px);
}
.movie-card:active {
    transform: scale(0.96);
}
.poster-wrap {
    position: relative;
    width: 100%;
    aspect-ratio: 2 / 3;
    border-radius: 14px;
    overflow: hidden;
    background: #171d2b;
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.6);
}
.poster-img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
    border-radius: 14px;
    transition: transform 0.25s ease;
}
.movie-card:hover .poster-img {
    transform: scale(1.03);
}
.type-badge {
    position: absolute;
    top: 6px;
    right: 6px;
    background: rgba(15, 23, 42, 0.85);
    color: #60a5fa;
    padding: 2px 6px;
    border-radius: 6px;
    font-size: 0.64rem;
    font-weight: 700;
    backdrop-filter: blur(4px);
    border: 1px solid rgba(255,255,255,0.12);
}
.movie-info {
    margin-top: 8px;
    display: flex;
    flex-direction: column;
}
.movie-title {
    font-size: 0.92rem;
    font-weight: 700;
    color: #ffffff;
    line-height: 1.25;
    margin: 0;
    overflow: hidden;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
}
.movie-year {
    font-size: 0.82rem;
    color: #9ca3af;
    font-weight: 500;
    margin-top: 3px;
}
.movie-rating {
    font-size: 0.82rem;
    color: #f1f5f9;
    font-weight: 600;
    display: flex;
    align-items: center;
    gap: 4px;
    margin-top: 2px;
}
.star-icon {
    color: #eab308;
    font-size: 0.9rem;
}
.empty-state {
    text-align: center;
    padding: 48px 16px;
    background: #101624;
    border-radius: 16px;
    border: 1px solid #1e293b;
    margin-top: 20px;
}
.empty-state h3 {
    margin: 0 0 8px;
    font-size: 1.2rem;
    color: #f8fafc;
}
.empty-state p {
    margin: 0 0 16px;
    font-size: 0.88rem;
    color: #94a3b8;
}
.loading-overlay {
    position: fixed;
    top: 0;
    left: 0;
    right: 0;
    bottom: 0;
    background: rgba(9,12,19,0.88);
    backdrop-filter: blur(6px);
    display: none;
    align-items: center;
    justify-content: center;
    flex-direction: column;
    z-index: 9999;
}
.spinner {
    width: 42px;
    height: 42px;
    border: 3px solid rgba(59,130,246,0.2);
    border-top-color: #3b82f6;
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
}
@keyframes spin {
    to { transform: rotate(360deg); }
}
.loading-text {
    margin-top: 14px;
    font-size: 0.92rem;
    color: #e2e8f0;
    font-weight: 600;
}
.loading-subtext {
    margin-top: 4px;
    font-size: 0.78rem;
    color: #94a3b8;
}


/* === KOP GLASSMORPHISM THEME: AURORA IMPERIAL GOLD === */
html, body {
  background: #080705 !important;
  color: #fafaf9 !important;
}
body::before {
  content: "";
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: -1;
  background:
    radial-gradient(circle at 18% 12%, rgba(180, 138, 62, 0.30), transparent 44%),
    radial-gradient(circle at 84% 26%, rgba(120, 53, 15, 0.38), transparent 50%),
    radial-gradient(circle at 50% 88%, rgba(202, 138, 4, 0.16), transparent 52%);
}

/* 1. Las 6 tarjetas superiores de portales iguales a las de torrents */
.grid-cards > div, .card, .portal-card {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(20, 16, 10, 0.96)) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 10px 26px -8px rgba(0, 0, 0, 0.8) !important;
  contain: layout paint;
}

/* Título azul claro y subtítulo de las 6 tarjetas superiores igual que las de torrents */
.grid-cards > div h3, .grid-cards > div h4, .grid-cards > div .card-title, .grid-cards > div > div:first-child {
  color: #93c5fd !important;
  font-weight: 700 !important;
}
.grid-cards > div p, .grid-cards > div small {
  color: #9ca3af !important;
}

/* Los 2 botones dentro de cada tarjeta de portal iguales al botón Copiar Magnet */
.grid-cards a, .grid-cards button, .card a, .card button {
  background: rgba(69, 26, 3, 0.65) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.16) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 2. Tarjetas de Torrents optimizadas para Scroll a 60/120 FPS (0 Lag) */
.torrent-card {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(20, 16, 10, 0.96)) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 10px 26px -8px rgba(0, 0, 0, 0.8) !important;
  contain: layout paint;
}
.actions-row > button:first-child, .btn-play {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.78), rgba(161, 98, 7, 0.78)) !important;
  color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.55) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.3) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.actions-row .btn-open, .btn-open {
  background: rgba(255, 255, 255, 0.08) !important;
  color: #f5f5f4 !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 11px !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.actions-row .btn-copy-magnet, .btn-copy-magnet {
  background: rgba(69, 26, 3, 0.65) !important;
  color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.16) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.modal-box, #stream-modal > div {
  background: rgba(20, 16, 10, 0.92) !important;
  backdrop-filter: blur(20px) !important;
  -webkit-backdrop-filter: blur(20px) !important;
  border: 1px solid rgba(253, 230, 138, 0.26) !important;
  border-radius: 24px !important;
}
/* === END KOP GLASSMORPHISM THEME === */





/* === KOP LOGO & JARVIS THEME === */
/* 1. Quitar cualquier marco/recuadro dorado exterior que rodee toda la página */
html, body, .container, main, #app {
  border: none !important;
  outline: none !important;
  box-shadow: none !important;
}
.container, main {
  background: transparent !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}

/* 2. Logo THE KOP CINEMA siempre en 1 sola línea horizontal y en paleta Imperial Gold */
.kop-logo-inline {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: baseline !important;
  justify-content: center !important;
  gap: 7px !important;
  white-space: nowrap !important;
  flex-wrap: nowrap !important;
  max-width: 100% !important;
}
.kop-t1 {
  font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important;
  font-size: clamp(1.08rem, 4.2vw, 1.65rem) !important;
  letter-spacing: 0.08em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  background: linear-gradient(180deg, #fef3c7 0%, #fbbf24 55%, #b45309 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  text-shadow: none !important;
  filter: drop-shadow(0 2px 8px rgba(251, 191, 36, 0.28)) !important;
}
.kop-t2 {
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-style: normal !important;
  font-size: clamp(0.72rem, 2.7vw, 0.98rem) !important;
  letter-spacing: 0.22em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  background: none !important;
  text-shadow: none !important;
  margin-left: 0 !important;
}

/* 3. Tarjetas unificadas con Cristal Esmerilado Real (Blur profundo) y Cero Azules */
.kop-gold-card {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.68), rgba(18, 14, 9, 0.78)) !important;
  backdrop-filter: blur(26px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(26px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 12px 28px -8px rgba(0, 0, 0, 0.82) !important;
}

/* 4. Botones estilo DonTorrent / Copiar Magnet */
.kop-amber-btn {
  background: rgba(69, 26, 3, 0.74) !important;
  backdrop-filter: blur(14px) !important;
  -webkit-backdrop-filter: blur(14px) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.18) !important;
  font-weight: 700 !important;
}

/* 5. Botones principales dorados (Ver / Smart Play) */
.kop-gold-btn {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.88), rgba(161, 98, 7, 0.88)) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.58) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.32) !important;
  font-weight: 700 !important;
}

/* 6. Barra de pegar magnet, pestañas y filtros unificados con Blur */
#portal-magnet-inp, input[placeholder*="magnet"], .search-box input, #search-inp {
  background: rgba(24, 19, 12, 0.72) !important;
  backdrop-filter: blur(20px) !important;
  -webkit-backdrop-filter: blur(20px) !important;
  border: 1px solid rgba(253, 230, 138, 0.25) !important;
  color: #fffbeb !important;
  border-radius: 12px !important;
}
.tabs-nav {
  background: rgba(24, 19, 12, 0.72) !important;
  backdrop-filter: blur(24px) saturate(160%) !important;
  -webkit-backdrop-filter: blur(24px) saturate(160%) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 16px !important;
}
.tab-btn {
  color: #d6d3d1 !important;
  border-radius: 12px !important;
}
.tab-btn.active {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.45), rgba(120, 53, 15, 0.55)) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  color: #fde68a !important;
}
.filter-btn {
  background: rgba(26, 21, 14, 0.72) !important;
  backdrop-filter: blur(16px) !important;
  -webkit-backdrop-filter: blur(16px) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  color: #e7e5e4 !important;
  border-radius: 12px !important;
}
.filter-btn.active {
  background: rgba(69, 26, 3, 0.85) !important;
  border-color: rgba(252, 211, 77, 0.55) !important;
  color: #fde68a !important;
}

/* 7. Fondo detrás de la ventana abierta de J.A.R.V.I.S. con desenfoque (Blur) real y sin borde dorado */
.kop-jarvis-backdrop {
  background: rgba(6, 5, 3, 0.56) !important;
  backdrop-filter: blur(22px) saturate(150%) !important;
  -webkit-backdrop-filter: blur(22px) saturate(150%) !important;
  border: none !important;
  outline: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
}

/* 8. Ventana principal abierta de J.A.R.V.I.S. y sus tarjetas internas */
.kop-jarvis-dialog {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.84), rgba(16, 12, 8, 0.90)) !important;
  backdrop-filter: blur(28px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(28px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  border-radius: 22px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.25), 0 25px 65px rgba(0, 0, 0, 0.92) !important;
}
.kop-jarvis-inner-card {
  background: linear-gradient(180deg, rgba(38, 30, 20, 0.76), rgba(22, 17, 11, 0.84)) !important;
  backdrop-filter: blur(18px) !important;
  -webkit-backdrop-filter: blur(18px) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  border-radius: 14px !important;
}
.kop-jarvis-reason-box {
  background: rgba(14, 11, 7, 0.78) !important;
  border: 1px solid rgba(253, 230, 138, 0.14) !important;
  border-radius: 10px !important;
  color: #e7e5e4 !important;
}

/* Títulos unificados en oro champagne (cero azules antiguos) */
.portal-title, .torrent-title, .card-title, h1, h2, h3 {
  color: #fde68a !important;
}
/* === END KOP LOGO & JARVIS THEME === */





/* === ESTILO EXACTO BOTON J.A.R.V.I.S AI === */
#gemini-btn,
button#gemini-btn.gemini-btn,
button#gemini-btn.kop-gold-card {
  background: linear-gradient(180deg, #1b150d 0%, #110d08 100%) !important;
  border: 1.5px solid rgba(175, 145, 78, 0.42) !important;
  border-radius: 16px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.16), 0 6px 18px rgba(0, 0, 0, 0.75) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
#gemini-btn .gemini-btn-text {
  background: linear-gradient(90deg, #f5b82e 0%, #d8a84e 22%, #a8a3b5 48%, #8b8df2 74%, #b37cf8 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  font-weight: 700 !important;
}
/* === FIN BOTON J.A.R.V.I.S AI === */


/* === MENUS DE CATEGORIAS Y CAJON DE ACTORES EN IMPERIAL GOLD === */
.kop-filter-chip {
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.92), rgba(20, 16, 10, 0.96)) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  color: #f5f5f4 !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.14) !important;
}
.kop-filter-chip.active {
  background: rgba(69, 26, 3, 0.78) !important;
  border-color: rgba(252, 211, 77, 0.55) !important;
  color: #fde68a !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.22), 0 4px 14px rgba(180, 83, 9, 0.28) !important;
}
.kop-filter-chip.active .kop-filter-arrow {
  color: #fbbf24 !important;
}

/* Panel desplegable inferior (Tipo de Contenido, Categorías, Plataformas) */
.kop-sheet-backdrop {
  background: rgba(6, 5, 3, 0.76) !important;
  backdrop-filter: blur(8px) !important;
  -webkit-backdrop-filter: blur(8px) !important;
}
.kop-sheet-panel {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.97), rgba(14, 11, 7, 0.99)) !important;
  border-top: 1.5px solid rgba(252, 211, 77, 0.38) !important;
  box-shadow: 0 -12px 40px rgba(0, 0, 0, 0.9), inset 0 1px 1px rgba(253, 230, 138, 0.22) !important;
}
.kop-sheet-handle-bar {
  background: rgba(253, 230, 138, 0.35) !important;
}
.kop-sheet-header {
  border-bottom: 1px solid rgba(253, 230, 138, 0.16) !important;
  color: #fde68a !important;
}
.kop-sheet-list {
  scrollbar-color: rgba(251, 191, 36, 0.45) transparent !important;
}
.kop-sheet-item {
  color: #e7e5e4 !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.07) !important;
  transition: background 0.15s ease !important;
}
.kop-sheet-item:active {
  background: rgba(253, 230, 138, 0.10) !important;
}
.kop-sheet-item.selected {
  color: #fde68a !important;
  background: linear-gradient(90deg, rgba(180, 83, 9, 0.30), rgba(69, 26, 3, 0.45)) !important;
  border-left: 3.5px solid #fbbf24 !important;
}
.kop-sheet-check {
  color: #fbbf24 !important;
}

/* Cajón desplegable de Actores y Sagas en la vista de Torrents (#hc-box) */
#hc-box.sub-vertical-menu {
  margin: 8px 0 18px 0 !important;
  padding: 14px !important;
  max-height: 300px !important;
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(18, 14, 9, 0.97)) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.2), 0 10px 26px -8px rgba(0, 0, 0, 0.85) !important;
}
#hc-box .hc-grid {
  display: grid !important;
  grid-template-columns: repeat(2, 1fr) !important;
  gap: 10px 12px !important;
}
#hc-box .hc-item {
  display: flex !important;
  align-items: center !important;
  gap: 10px !important;
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.20) !important;
  border-radius: 12px !important;
  padding: 8px 10px !important;
  color: #f5f5f4 !important;
  font-size: 0.80rem !important;
  text-decoration: none !important;
  transition: transform 0.12s ease, background 0.15s ease !important;
}
#hc-box .hc-item:active {
  background: rgba(69, 26, 3, 0.72) !important;
  border-color: rgba(252, 211, 77, 0.48) !important;
  transform: scale(0.97) !important;
}
#hc-box .hc-item img {
  width: 34px !important;
  height: 34px !important;
  border-radius: 50% !important;
  object-fit: cover !important;
  border: 1.5px solid rgba(252, 211, 77, 0.45) !important;
  flex-shrink: 0 !important;
}
#hc-box .hc-item span b {
  color: #fde68a !important;
}
#hc-box .hc-saga {
  display: block !important;
  margin-top: 10px !important;
  padding: 9px 12px !important;
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.38) !important;
  border-radius: 11px !important;
  color: #fde68a !important;
  font-size: 0.78rem !important;
  font-weight: 700 !important;
}
.sub-vertical-menu {
  background: rgba(20, 16, 10, 0.95) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 14px !important;
}
.sub-item-card {
  background: rgba(34, 28, 19, 0.9) !important;
  border: 1px solid rgba(253, 230, 138, 0.16) !important;
  border-radius: 10px !important;
}
/* === FIN MENUS Y ACTORES IMPERIAL GOLD === */


/* === PANTALLA DE CARGA VIP (POSTER EN VIVO + CHECKLIST MOTORES) === */
.kop-vip-loader {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 18px 12px 36px;
  animation: kopVipFadeIn 0.22s ease-out;
}
@keyframes kopVipFadeIn {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}
.kop-vip-hero-card {
  width: 100%;
  max-width: 420px;
  background: linear-gradient(180deg, rgba(34, 28, 19, 0.94), rgba(18, 14, 9, 0.98)) !important;
  border: 1px solid rgba(253, 230, 138, 0.28) !important;
  border-radius: 22px !important;
  padding: 20px 16px 18px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 16px 38px rgba(0, 0, 0, 0.85) !important;
  position: relative;
  overflow: hidden;
}
.kop-vip-poster-wrap {
  position: relative;
  width: 118px;
  height: 174px;
  border-radius: 14px;
  margin-bottom: 14px;
  box-shadow: 0 0 32px rgba(251, 191, 36, 0.28), 0 10px 22px rgba(0, 0, 0, 0.8);
  border: 1.5px solid rgba(252, 211, 77, 0.5);
  overflow: hidden;
  background: #14100a;
  display: flex;
  align-items: center;
  justify-content: center;
}
.kop-vip-poster-wrap img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.kop-vip-poster-fallback {
  font-size: 2.8rem;
  color: #fbbf24;
}
.kop-vip-title {
  font-size: 1.18rem;
  font-weight: 800;
  color: #fde68a !important;
  line-height: 1.25;
  margin-bottom: 8px;
}
.kop-vip-badges {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.kop-vip-badge {
  background: rgba(69, 26, 3, 0.75);
  border: 1px solid rgba(252, 211, 77, 0.4);
  color: #fde68a;
  font-size: 0.74rem;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 20px;
}
.kop-vip-bar-bg {
  width: 100%;
  height: 6px;
  background: rgba(255, 255, 255, 0.08);
  border-radius: 99px;
  overflow: hidden;
  margin-bottom: 16px;
}
.kop-vip-bar-fill {
  height: 100%;
  width: 18%;
  background: linear-gradient(90deg, #b45309, #fbbf24, #fef3c7);
  border-radius: 99px;
  box-shadow: 0 0 12px rgba(251, 191, 36, 0.8);
  transition: width 0.45s cubic-bezier(0.22, 1, 0.36, 1);
}
.kop-vip-steps {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
  text-align: left;
}
.kop-vip-step {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 12px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(253, 230, 138, 0.12);
  font-size: 0.80rem;
  color: #a8a29e;
  transition: all 0.25s ease;
}
.kop-vip-step.active {
  background: rgba(69, 26, 3, 0.55);
  border-color: rgba(252, 211, 77, 0.42);
  color: #fffbeb;
  font-weight: 700;
}
.kop-vip-step.done {
  background: rgba(255, 255, 255, 0.06);
  border-color: rgba(253, 230, 138, 0.24);
  color: #fde68a;
}
.kop-step-icon {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  font-weight: 900;
  font-size: 0.85rem;
}
.kop-step-spinner {
  width: 15px;
  height: 15px;
  border: 2.2px solid rgba(251, 191, 36, 0.25);
  border-top-color: #fbbf24;
  border-radius: 50%;
  animation: kopVipSpin 0.65s linear infinite;
}
@keyframes kopVipSpin {
  to { transform: rotate(360deg); }
}
/* === FIN PANTALLA DE CARGA VIP === */


/* === FONDO UNIFORME OBSIDIANA AHUMADO CON BLUR (SIN CORTE A MITAD) === */
html {
  background: #0a0907 !important;
  min-height: 100% !important;
}
body {
  background: transparent !important;
  min-height: 100vh !important;
  position: relative !important;
}
body::before {
  content: "" !important;
  position: fixed !important;
  inset: 0 !important;
  pointer-events: none !important;
  z-index: -1 !important;
  background:
    radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.42) 0%, rgba(16, 13, 10, 0.88) 55%, #090806 100%) !important;
  backdrop-filter: blur(28px) !important;
  -webkit-backdrop-filter: blur(28px) !important;
}
#kop-search-results-view {
  min-height: calc(100vh - 24px) !important;
  display: flex;
  flex-direction: column;
}
#search-skeleton-container {
  flex: 1 !important;
  min-height: calc(100vh - 95px) !important;
  display: none;
  align-items: center !important;
  justify-content: center !important;
}
.kop-vip-loader {
  width: 100% !important;
  min-height: calc(100vh - 110px) !important;
  display: flex !important;
  flex-direction: column !important;
  align-items: center !important;
  justify-content: center !important;
  padding: 10px 12px 28px !important;
}
.kop-vip-hero-card {
  background: linear-gradient(180deg, rgba(26, 22, 16, 0.78), rgba(14, 12, 9, 0.88)) !important;
  backdrop-filter: blur(24px) saturate(150%) !important;
  -webkit-backdrop-filter: blur(24px) saturate(150%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.18), 0 24px 60px rgba(0, 0, 0, 0.92) !important;
}
/* === FIN FONDO UNIFORME OBSIDIANA === */


/* === BOTONES DE TORRENTS RESALTADOS CON TIPOGRAFIA DEL TITULO === */
.torrent-card .actions-row {
  gap: 6px !important;
  margin-top: 8px !important;
}
.torrent-card .actions-row > button,
.torrent-card .actions-row > a,
.torrent-card .actions-row .btn-play-stream,
.torrent-card .actions-row .btn-open,
.torrent-card .actions-row .btn-copy-magnet,
.torrent-card .actions-row .btn-sub-toggle,
.torrent-card .actions-row .btn-subdivx,
.torrent-card .sub-vertical-menu .sub-dl-btn,
button[onclick*="pasteAndOpenPortalMagnet"] {
  background: linear-gradient(180deg, rgba(82, 40, 9, 0.85) 0%, rgba(46, 20, 4, 0.94) 100%) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.50) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 1px rgba(254, 243, 199, 0.28), 0 4px 12px rgba(0, 0, 0, 0.65) !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
  font-family: inherit !important;
  font-size: 0.82rem !important;
  font-weight: 700 !important;
  padding: 8px 12px !important;
  text-decoration: none !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  gap: 4px !important;
  cursor: pointer !important;
  transition: transform 0.12s ease, border-color 0.15s ease !important;
}
.torrent-card .actions-row > button:active,
.torrent-card .actions-row > a:active,
button[onclick*="pasteAndOpenPortalMagnet"]:active {
  background: linear-gradient(180deg, rgba(120, 58, 12, 0.95) 0%, rgba(69, 26, 3, 0.98) 100%) !important;
  border-color: #fbbf24 !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  transform: scale(0.96) !important;
}
/* === FIN BOTONES DE TORRENTS RESALTADOS === */


/* === FONDO OBSIDIANA AHUMADO EN PAGINA PRINCIPAL ATRAS DE LAS PELICULAS === */
#kop-modal,
.kop-modal-backdrop {
  background:
    radial-gradient(circle at 50% 28%, rgba(46, 36, 22, 0.42) 0%, rgba(16, 13, 10, 0.88) 55%, #090806 100%),
    #0a0907 !important;
}
.kop-modal-card,
.kop-catalog-container {
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  backdrop-filter: none !important;
  -webkit-backdrop-filter: none !important;
}
.kop-modal-header,
.kop-filters-bar {
  background: rgba(12, 10, 8, 0.80) !important;
  backdrop-filter: blur(20px) saturate(140%) !important;
  -webkit-backdrop-filter: blur(20px) saturate(140%) !important;
  border-bottom: 1px solid rgba(253, 230, 138, 0.12) !important;
}
/* === FIN FONDO PAGINA PRINCIPAL === */


/* === ESTETICA IMPERIAL GOLD PARA EL MENU DE REPRODUCTORES === */
#stream-modal {
  background: rgba(6, 5, 3, 0.76) !important;
  backdrop-filter: blur(18px) saturate(140%) !important;
  -webkit-backdrop-filter: blur(18px) saturate(140%) !important;
}
#stream-modal > div {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.96) 0%, rgba(15, 12, 8, 0.99) 100%) !important;
  border: 1.5px solid rgba(252, 211, 77, 0.38) !important;
  border-radius: 24px !important;
  padding: 22px 20px !important;
  box-shadow: inset 0 1px 1px rgba(254, 243, 199, 0.25), 0 24px 60px rgba(0, 0, 0, 0.92) !important;
}
#stream-modal h3 {
  color: #fde68a !important;
  font-size: 1.18rem !important;
  font-weight: 800 !important;
  letter-spacing: 0.02em !important;
  margin: 0 0 12px 0 !important;
}
#stream-modal-movie {
  background: rgba(255, 255, 255, 0.04) !important;
  border: 1px solid rgba(253, 230, 138, 0.18) !important;
  border-radius: 13px !important;
  padding: 10px 12px !important;
  color: #f5f5f4 !important;
  font-size: 0.83rem !important;
  line-height: 1.4 !important;
  margin: 0 0 10px 0 !important;
}
#stream-modal-status {
  min-height: 0 !important;
  margin: 0 0 10px 0 !important;
  font-weight: 600 !important;
  text-align: center !important;
}
#stream-modal-status:empty {
  display: none !important;
}

/* Botones VLC, Just, MX + Estrellas de Favorito */
#stream-modal button[onclick*="startStreamAndOpen('vlc')"],
#stream-modal button[onclick*="startStreamAndOpen('just')"],
#stream-modal button[onclick*="startStreamAndOpen('mx')"] {
  background: linear-gradient(180deg, rgba(82, 40, 9, 0.85) 0%, rgba(46, 20, 4, 0.95) 100%) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  border-radius: 12px 0 0 12px !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  font-weight: 800 !important;
  font-size: 0.86rem !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.24), 0 4px 10px rgba(0, 0, 0, 0.5) !important;
  transition: transform 0.12s ease, background 0.15s ease !important;
}
#stream-modal #fav-p-vlc,
#stream-modal #fav-p-just,
#stream-modal #fav-p-mx {
  background: rgba(28, 16, 6, 0.95) !important;
  border: 1px solid rgba(252, 211, 77, 0.48) !important;
  border-left: none !important;
  border-radius: 0 12px 12px 0 !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.14), 0 4px 10px rgba(0, 0, 0, 0.5) !important;
}

/* Selector de archivos RD dentro del modal */
#rd-files-btn {
  background: rgba(69, 26, 3, 0.65) !important;
  border: 1px solid rgba(252, 211, 77, 0.40) !important;
  color: #fde68a !important;
  border-radius: 11px !important;
  padding: 9px 12px !important;
  margin-top: 10px !important;
}
#rd-files-box {
  background: rgba(14, 11, 7, 0.95) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 12px !important;
}
.rdf-it {
  background: rgba(34, 28, 19, 0.9) !important;
  border: 1px solid rgba(253, 230, 138, 0.14) !important;
  color: #f5f5f4 !important;
  border-radius: 8px !important;
}

/* Boton Reproductor Integrado (Web / Audio Dual) en Oro Imperial */
#stream-modal button[onclick*="startStreamAndOpen('web')"] {
  margin-top: 12px !important;
  padding: 12px 14px !important;
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.92) 0%, rgba(202, 138, 4, 0.88) 50%, rgba(146, 64, 14, 0.94) 100%) !important;
  border: 1.5px solid rgba(254, 243, 199, 0.60) !important;
  border-radius: 13px !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  font-weight: 800 !important;
  font-size: 0.86rem !important;
  box-shadow: inset 0 1px 1px rgba(255, 255, 255, 0.35), 0 6px 18px rgba(180, 83, 9, 0.35) !important;
}

/* Boton Cerrar */
#stream-modal button[onclick*="closeStreamModal"] {
  margin-top: 10px !important;
  padding: 10px !important;
  background: rgba(255, 255, 255, 0.06) !important;
  border: 1px solid rgba(253, 230, 138, 0.22) !important;
  border-radius: 12px !important;
  color: #e7e5e4 !important;
  -webkit-text-fill-color: #e7e5e4 !important;
  font-weight: 700 !important;
}

/* Controles del Reproductor Web Integrado (#kop-tv-modal) en Imperial Gold */
.wp-top, .wp-controls {
  background: rgba(14, 11, 7, 0.96) !important;
  border-color: rgba(253, 230, 138, 0.20) !important;
}
.wp-title {
  color: #fde68a !important;
}
.wp-btn {
  background: linear-gradient(180deg, rgba(56, 30, 9, 0.85), rgba(30, 16, 5, 0.95)) !important;
  border: 1px solid rgba(252, 211, 77, 0.40) !important;
  color: #fde68a !important;
  border-radius: 10px !important;
}
#kop-tv-slider {
  accent-color: #fbbf24 !important;
}
#kop-tv-cur-lbl {
  color: #fbbf24 !important;
}
/* === FIN ESTETICA MENU DE REPRODUCTORES === */


/* === CAMINO 1: FORMATO DE PANTALLA, MINI-REPRODUCTOR Y SUBTITULOS PRO === */
#kop-sub-overlay {
  position: absolute;
  left: 6%;
  right: 6%;
  bottom: 9%;
  text-align: center;
  pointer-events: none;
  z-index: 25;
  font-family: 'Plus Jakarta Sans', 'Outfit', sans-serif;
  font-weight: 800;
  font-size: 1.15rem;
  line-height: 1.35;
  color: #fde047;
  text-shadow: 0 2px 4px rgba(0,0,0,0.95), 0 0 8px rgba(0,0,0,0.9), -1px -1px 0 #000, 1px -1px 0 #000, -1px 1px 0 #000, 1px 1px 0 #000;
}
#kop-sub-overlay span {
  background: rgba(8, 7, 5, 0.65);
  padding: 2px 8px;
  border-radius: 6px;
}
#kop-sub-tools {
  display: none;
  gap: 5px;
  justify-content: center;
  flex-wrap: wrap;
  padding: 6px 8px;
  background: rgba(24, 19, 12, 0.94);
  border: 1px solid rgba(253, 230, 138, 0.25);
  border-radius: 10px;
}
#kop-sub-tools.open {
  display: flex;
}
#kop-tv-modal.kop-mini-mode {
  inset: auto 12px 16px auto !important;
  width: 245px !important;
  height: 142px !important;
  border-radius: 16px !important;
  border: 1.5px solid rgba(252, 211, 77, 0.65) !important;
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.92), 0 0 18px rgba(180, 83, 9, 0.35) !important;
  overflow: hidden !important;
  background: #000 !important;
  backdrop-filter: none !important;
}
#kop-tv-modal.kop-mini-mode .wp-top,
#kop-tv-modal.kop-mini-mode .wp-controls {
  display: none !important;
}
#kop-tv-modal.kop-mini-mode #kop-sub-overlay {
  font-size: 0.68rem !important;
  bottom: 6% !important;
}
#kop-mini-bar {
  display: none;
  position: absolute;
  top: 6px;
  right: 6px;
  left: 6px;
  z-index: 35;
  justify-content: space-between;
  pointer-events: none;
}
#kop-tv-modal.kop-mini-mode #kop-mini-bar {
  display: flex;
}
.kop-mini-btn {
  pointer-events: auto;
  background: rgba(14, 11, 7, 0.85);
  border: 1px solid rgba(252, 211, 77, 0.55);
  color: #fde68a;
  border-radius: 8px;
  padding: 4px 8px;
  font-size: 0.72rem;
  font-weight: 800;
  cursor: pointer;
}
#kop-tv-modal .wp-top, #kop-tv-modal .wp-controls {
  transition: opacity 0.28s ease !important;
}
#kop-tv-modal.kop-fs-idle .wp-top,
#kop-tv-modal.kop-fs-idle .wp-controls {
  opacity: 0 !important;
  pointer-events: none !important;
}
/* === FIN CAMINO 1 CSS === */


/* === PANTALLA COMPLETA REAL CON CONTROLES FLOTANTES Y SUBTITULOS VISIBLES === */
#kop-tv-modal:not(.kop-mini-mode) {
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  background: #000 !important;
  overflow: hidden !important;
  display: none;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-video-wrap {
  position: absolute !important;
  inset: 0 !important;
  width: 100% !important;
  height: 100% !important;
  background: #000 !important;
  z-index: 1 !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-video {
  width: 100% !important;
  height: 100% !important;
  max-height: 100% !important;
  max-width: 100% !important;
  object-fit: contain;
  background: #000 !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-top {
  position: absolute !important;
  top: 0 !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 30 !important;
  background: linear-gradient(180deg, rgba(10, 8, 5, 0.92) 0%, rgba(10, 8, 5, 0.55) 75%, transparent 100%) !important;
  border-bottom: none !important;
  padding: 12px 16px 20px 16px !important;
  transition: opacity 0.25s ease, transform 0.25s ease !important;
}
#kop-tv-modal:not(.kop-mini-mode) .wp-controls {
  position: absolute !important;
  bottom: 0 !important;
  left: 0 !important;
  right: 0 !important;
  z-index: 30 !important;
  background: linear-gradient(0deg, rgba(10, 8, 5, 0.95) 0%, rgba(10, 8, 5, 0.78) 75%, transparent 100%) !important;
  border-top: none !important;
  padding: 18px 14px 14px 14px !important;
  transition: opacity 0.25s ease, transform 0.25s ease !important;
}
#kop-tv-modal:not(.kop-mini-mode) #kop-sub-overlay {
  position: absolute !important;
  left: 5% !important;
  right: 5% !important;
  bottom: 22% !important;
  z-index: 20 !important;
  pointer-events: none !important;
  transition: bottom 0.25s ease !important;
}
/* Cuando los controles se ocultan automaticamente, los subtitulos bajan a su posicion de cine */
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) .wp-top {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(-100%) !important;
}
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) .wp-controls {
  opacity: 0 !important;
  pointer-events: none !important;
  transform: translateY(100%) !important;
}
#kop-tv-modal.kop-fs-idle:not(.kop-mini-mode) #kop-sub-overlay {
  bottom: 7% !important;
}
/* === FIN PANTALLA COMPLETA REAL === */


#kop-tv-modal:fullscreen,
#kop-tv-modal:-webkit-full-screen {
  width: 100vw !important;
  height: 100vh !important;
  max-width: 100vw !important;
  max-height: 100vh !important;
  inset: 0 !important;
  margin: 0 !important;
  padding: 0 !important;
  background: #000 !important;
}


/* === CARGA INSTANTANEA IMPERIAL GOLD (CERO PARPADEO AL ACTUALIZAR) === */
.kop-logo-text {
  display: inline-flex !important;
  flex-direction: row !important;
  align-items: baseline !important;
  justify-content: center !important;
  gap: 7px !important;
  white-space: nowrap !important;
  flex-wrap: nowrap !important;
}
.kop-word-the-kop {
  font-family: 'Cinzel Decorative', serif !important;
  font-weight: 900 !important;
  font-size: clamp(1.08rem, 4.2vw, 1.65rem) !important;
  letter-spacing: 0.08em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  background: linear-gradient(180deg, #fef3c7 0%, #fbbf24 55%, #b45309 100%) !important;
  -webkit-background-clip: text !important;
  background-clip: text !important;
  color: transparent !important;
  -webkit-text-fill-color: transparent !important;
  text-shadow: none !important;
  filter: drop-shadow(0 2px 8px rgba(251, 191, 36, 0.28)) !important;
}
.kop-word-cinema {
  font-family: 'Plus Jakarta Sans', sans-serif !important;
  font-weight: 800 !important;
  font-style: normal !important;
  font-size: clamp(0.72rem, 2.7vw, 0.98rem) !important;
  letter-spacing: 0.22em !important;
  white-space: nowrap !important;
  display: inline-block !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  background: none !important;
  text-shadow: none !important;
}

/* Boton Atras, Guardar y Actores desde el primer fotograma */
.kop-back-btn,
.kop-modal-close-btn,
.hc-btns button:not([onclick*="kopSmartPlay"]) {
  background: rgba(69, 26, 3, 0.74) !important;
  backdrop-filter: blur(14px) !important;
  -webkit-backdrop-filter: blur(14px) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.45) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(253, 230, 138, 0.18) !important;
  font-weight: 700 !important;
}

/* Ficha de la pelicula y etiqueta del año (2026) sin destello azul */
.movie-hero {
  background: linear-gradient(180deg, rgba(32, 25, 16, 0.68), rgba(18, 14, 9, 0.78)) !important;
  backdrop-filter: blur(26px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(26px) saturate(165%) !important;
  border: 1px solid rgba(253, 230, 138, 0.24) !important;
  border-radius: 18px !important;
  box-shadow: inset 0 1px 1px rgba(253, 230, 138, 0.22), 0 12px 28px -8px rgba(0, 0, 0, 0.82) !important;
}
.hero-year {
  background: rgba(69, 26, 3, 0.78) !important;
  color: #fde68a !important;
  -webkit-text-fill-color: #fde68a !important;
  border: 1px solid rgba(252, 211, 77, 0.42) !important;
  border-radius: 6px !important;
}

/* Botones Smart Play y boton Ver de la barra Magnet sin destello verde */
.hc-btns button[onclick*="kopSmartPlay"],
form.search-bar button.s {
  background: linear-gradient(135deg, rgba(180, 83, 9, 0.88), rgba(161, 98, 7, 0.88)) !important;
  color: #fffbeb !important;
  -webkit-text-fill-color: #fffbeb !important;
  border: 1px solid rgba(252, 211, 77, 0.58) !important;
  border-radius: 11px !important;
  box-shadow: inset 0 1px 0 rgba(254, 243, 199, 0.28), 0 4px 14px rgba(180, 83, 9, 0.32) !important;
  font-weight: 700 !important;
}
/* === FIN CARGA INSTANTANEA IMPERIAL GOLD === */


#kop-sub-picker {
  display: none;
  position: absolute;
  bottom: 92px;
  left: 50%;
  transform: translateX(-50%);
  width: 90%;
  max-width: 340px;
  max-height: 55vh;
  overflow-y: auto;
  background: rgba(16, 13, 9, 0.96);
  border: 1.5px solid rgba(252, 211, 77, 0.55);
  border-radius: 16px;
  padding: 10px;
  z-index: 45;
  box-shadow: 0 16px 40px rgba(0,0,0,0.95);
}
#kop-sub-picker.open { display: block; }
.kop-sp-item {
  padding: 10px 12px;
  margin-bottom: 5px;
  border-radius: 10px;
  background: rgba(255,255,255,0.05);
  border: 1px solid rgba(253,230,138,0.14);
  color: #f5f5f4;
  font-size: 0.82rem;
  font-weight: 700;
  cursor: pointer;
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.kop-sp-item.active {
  background: rgba(180, 83, 9, 0.45);
  border-color: #fbbf24;
  color: #fde68a;
}

</style>
<link id="kop-google-fonts" rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Cinzel+Decorative:wght@700;900&family=Plus+Jakarta+Sans:wght@700;800&display=swap">
<script id="kop-logo-enhancer">
(function(){
  var oldBlueBgRegex = /#131b2e|#0f172a|#1e293b|#162032|#1a2333|#111827|#1e1b4b|#312e81|rgb\\(\\s*(19,\\s*27,\\s*46|15,\\s*23,\\s*42|30,\\s*41,\\s*59|17,\\s*24,\\s*39|22,\\s*32,\\s*50|30,\\s*27,\\s*75)/i;
  var oldPurpleBtnRegex = /#6d28d9|#7c3aed|#8b5cf6|#9333ea|#4f46e5|#6366f1|#3b82f6|#2563eb|rgb\\(\\s*(109,\\s*40,\\s*217|124,\\s*58,\\s*237|139,\\s*92,\\s*246|99,\\s*102,\\s*241|59,\\s*130,\\s*246|37,\\s*99,\\s*235)/i;

  function unifyKopTheme(){
    // 0. Asegurar que .container nunca tenga borde dorado ni fondo sólido
    document.querySelectorAll('.container, main, #app').forEach(function(c){
      c.classList.remove('kop-gold-card', 'kop-jarvis-card', 'kop-jarvis-banner', 'kop-jarvis-dialog');
      c.style.setProperty('border', 'none', 'important');
      c.style.setProperty('box-shadow', 'none', 'important');
      c.style.setProperty('background', 'transparent', 'important');
    });

    // 1. Logo THE KOP CINEMA siempre en 1 sola línea horizontal
    document.querySelectorAll('span, h1, h2, a, div').forEach(function(el){
      if (el.children.length === 0) {
        var t = (el.textContent || '').trim().toUpperCase();
        if (t === 'CINEMA') {
          el.classList.add('kop-t2');
          var parent = el.parentElement;
          if (parent) {
            parent.classList.add('kop-logo-inline');
            if (!parent.querySelector('.kop-t1')) {
              Array.from(parent.childNodes).forEach(function(node){
                if (node.nodeType === 3 && node.nodeValue && node.nodeValue.toUpperCase().indexOf('THE KOP') !== -1) {
                  var s = document.createElement('span');
                  s.className = 'kop-t1';
                  s.textContent = 'THE KOP';
                  parent.replaceChild(s, node);
                }
              });
            }
          }
        } else if (t === 'THE KOP') {
          el.classList.add('kop-t1');
          if (el.parentElement) el.parentElement.classList.add('kop-logo-inline');
        }
      }
    });

    // 2. Barra cerrada de J.A.R.V.I.S AI
    document.querySelectorAll('button, a, div').forEach(function(el){
      var txt = (el.textContent || '').trim();
      if (txt.indexOf('J.A.R.V.I.S') !== -1 && txt.indexOf('Recomendaciones') !== -1 && txt.length < 95 && el.children.length <= 3 && !el.classList.contains('container')) {
        el.classList.add('kop-gold-card');
        el.style.setProperty('color', '#fde68a', 'important');
      }
    });

    // 3. Ficha de la película (póster, año, Smart Play, Guardar, Actores) + Barra Magnet
    document.querySelectorAll('button, a').forEach(function(btn){
      var btxt = (btn.textContent || '').trim();
      if (btxt.indexOf('Guardar') !== -1 || btxt.indexOf('Actores') !== -1 || btxt.indexOf('Atrás') !== -1 || btxt.indexOf('Catálogo') !== -1) {
        btn.classList.add('kop-amber-btn');
      }
      if (btxt.indexOf('Smart Play') !== -1 || (btxt === 'Ver' && !btn.closest('.actions-row'))) {
        btn.classList.add('kop-gold-btn');
      }
      if (btxt.indexOf('Smart Play') !== -1) {
        var p = btn.parentElement;
        while (p && p !== document.body && !p.classList.contains('container')) {
          if (p.tagName === 'DIV' && p.querySelector('img')) {
            p.classList.add('kop-gold-card');
            break;
          }
          p = p.parentElement;
        }
      }
    });

    // 4. Convertir cualquier contenedor con fondo azul/morado antiguo (Ficha, barra magnet, cajón de actores) a cristal Imperial Gold con Blur
    document.querySelectorAll('div, section, article').forEach(function(el){
      if (el.classList.contains('container') || el === document.body || el.closest('#kop-modal') || el.closest('#kop-vault-backdrop')) return;
      var st = el.getAttribute('style') || '';
      var compBg = window.getComputedStyle(el).backgroundColor || '';
      if (oldBlueBgRegex.test(st) || oldBlueBgRegex.test(compBg)) {
        if (window.getComputedStyle(el).position !== 'fixed') {
          el.classList.add('kop-gold-card');
        }
      }
    });

    // 5. Ventana abierta de J.A.R.V.I.S. (Fondo con Blur real + Tarjetas internas + Botones Buscar)
    document.querySelectorAll('div').forEach(function(el){
      var st = el.getAttribute('style') || '';
      var txt = (el.textContent || '');
      if ((st.indexOf('fixed') !== -1 || window.getComputedStyle(el).position === 'fixed') && txt.indexOf('J.A.R.V.I.S') !== -1) {
        el.classList.remove('kop-gold-card', 'kop-jarvis-card', 'kop-jarvis-banner', 'kop-jarvis-dialog');
        el.classList.add('kop-jarvis-backdrop');
        var dialog = el.firstElementChild;
        if (dialog) {
          dialog.classList.remove('kop-gold-card', 'kop-jarvis-backdrop');
          dialog.classList.add('kop-jarvis-dialog');
          dialog.querySelectorAll('div').forEach(function(d){
            d.classList.remove('kop-jarvis-banner', 'kop-jarvis-card', 'kop-gold-card');
            var dst = (d.getAttribute('style') || '');
            var dcomp = window.getComputedStyle(d).backgroundColor || '';
            var dtxt = (d.textContent || '').trim();
            // Franja superior neón -> dorada suave
            if (d.offsetHeight > 0 && d.offsetHeight <= 6) {
              d.style.setProperty('background', 'linear-gradient(90deg, transparent, #fbbf24, transparent)', 'important');
            }
            // Cuadro del icono ✦
            if (dtxt === '✦' || dtxt === '✨') {
              d.classList.add('kop-amber-btn');
            }
            // Recuadro interior de la bombilla 💡
            if (dtxt.indexOf('💡') === 0 && d.children.length <= 2) {
              d.classList.add('kop-jarvis-reason-box');
            } else if ((d.querySelector('button, a') && dtxt.indexOf('Match') !== -1 && d.children.length >= 2 && d.children.length <= 5) || oldBlueBgRegex.test(dst) || oldBlueBgRegex.test(dcomp)) {
              // Tarjetas internas de películas recomendadas o cajas de ficha/chat
              if (d !== dialog && d.offsetHeight > 36) {
                d.classList.add('kop-jarvis-inner-card');
              }
            }
          });
          dialog.querySelectorAll('button, a').forEach(function(b){
            b.classList.add('kop-amber-btn');
          });
          dialog.querySelectorAll('input, textarea').forEach(function(inp){
            inp.style.setProperty('background', 'rgba(18, 14, 9, 0.85)', 'important');
            inp.style.setProperty('border', '1px solid rgba(253, 230, 138, 0.28)', 'important');
            inp.style.setProperty('color', '#fffbeb', 'important');
          });
        }
      }
    });

    // 6. Limpiar textos o botones morados/azules sueltos (como el año 2026 o botones secundarios)
    document.querySelectorAll('span, b, strong, p, h1, h2, h3, h4, button, a').forEach(function(el){
      var st = el.getAttribute('style') || '';
      if (oldPurpleBtnRegex.test(st)) {
        if (el.tagName === 'BUTTON' || el.tagName === 'A') {
          el.classList.add('kop-amber-btn');
        } else {
          el.style.setProperty('color', '#fde68a', 'important');
        }
      }
    });
  }

  unifyKopTheme();
  document.addEventListener('DOMContentLoaded', unifyKopTheme);
  window.addEventListener('load', unifyKopTheme);

  var kopThemeTimer = null;
  var obs = new MutationObserver(function(){
    if (kopThemeTimer) return;
    kopThemeTimer = setTimeout(function(){
      obs.disconnect();
      try { unifyKopTheme(); } catch(e){}
      kopThemeTimer = null;
      if (document.body) obs.observe(document.body, { childList: true, subtree: false });
    }, 350);
  });
  document.addEventListener('DOMContentLoaded', function(){
    if (document.body) obs.observe(document.body, { childList: true, subtree: false });
  });
})();
</script><link rel="stylesheet" href="/kop_series.css?v=1791929064">
</head>
<body>

<div class="actor-container">
    <div class="top-nav">
        <a href="javascript:void(0)" onclick="goBack()" class="back-btn">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5M12 19l-7-7 7-7"/></svg>
            <span>Volver al buscador</span>
        </a>
        <span class="brand-hint">Filmografía TMDB</span>
    </div>

    <div class="actor-profile-card">
        {% if person.avatar %}
        <img src="{{ person.avatar }}" alt="{{ person.name }}" class="actor-avatar">
        {% else %}
        <div class="actor-avatar-placeholder">👤</div>
        {% endif %}
        <div class="actor-info">
            <h1 class="actor-name">{{ person.name }}</h1>
            <div class="actor-meta">
                <span class="actor-badge">🎭 {{ person.department }}</span>
                <span>🎬 {{ items|length }} producciones</span>
            </div>
        </div>
    </div>

    {% if items %}
    <div class="controls-row">
        <div class="filter-tabs">
            <button type="button" class="tab-btn active" data-filter="all" onclick="setFilter('all')">Todos ({{ items|length }})</button>
            {% if movies_count %}
            <button type="button" class="tab-btn" data-filter="movie" onclick="setFilter('movie')">Películas ({{ movies_count }})</button>
            {% endif %}
            {% if series_count %}
            <button type="button" class="tab-btn" data-filter="tv" onclick="setFilter('tv')">Series ({{ series_count }})</button>
            {% endif %}
        </div>
        <select class="sort-select" onchange="changeSort(this.value)">
            <option value="pop">⭐ Más populares</option>
            <option value="year">📅 Más recientes</option>
            <option value="rating">★ Mejor valoradas</option>
        </select>
    </div>

    <div class="movie-grid" id="movie-grid">
        {% for item in items %}
        <div class="movie-card" 
             data-type="{{ item.media_type }}" 
             data-year="{{ item.year }}" 
             data-rating="{{ item.rating }}" 
             data-pop="{{ item.popularity }}" 
             data-title="{{ item.title_orig or item.title_es }}"
             onclick="openMovie(this)">
            <div class="poster-wrap">
                <img src="{{ item.poster }}" alt="{{ item.display_title }}" class="poster-img" loading="lazy">
                {% if item.media_type == 'tv' %}
                <span class="type-badge">Serie</span>
                {% endif %}
            </div>
            <div class="movie-info">
                <div class="movie-title" title="{{ item.display_title }}">{{ item.display_title }}</div>
                {% if item.year %}
                <div class="movie-year">{{ item.year }}</div>
                {% endif %}
                <div class="movie-rating">
                    <span class="star-icon">★</span> {{ item.rating }}
                </div>
            </div>
        </div>
        {% endfor %}
    </div>
    {% else %}
    <div class="empty-state">
        <h3>No se encontraron producciones</h3>
        <p>No se pudieron obtener películas o series para este actor.</p>
        <a href="/" class="back-btn">Ir al buscador principal</a>
    </div>
    {% endif %}
</div>

<div class="loading-overlay" id="loading-overlay">
    <div class="spinner"></div>
    <div class="loading-text" id="loading-title">Cargando opciones...</div>
    <div class="loading-subtext">Buscando torrents, Real-Debrid y servidores...</div>
</div>

<script>
let currentFilter = 'all';
let currentSort = 'pop';

function goBack() {
    if (window.history.length > 1) {
        window.history.back();
    } else {
        location.href = '/';
    }
}

function openMovie(cardEl) {
    const title = cardEl.getAttribute('data-title');
    if (!title) return;
    const overlay = document.getElementById('loading-overlay');
    const titleEl = document.getElementById('loading-title');
    if (overlay) overlay.style.display = 'flex';
    if (titleEl) titleEl.textContent = 'Buscando opciones para "' + title + '"...';
    location.href = '/?q=' + encodeURIComponent(title);
}

function setFilter(type) {
    currentFilter = type;
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.getAttribute('data-filter') === type);
    });
    applyFilterAndSort();
}

function changeSort(val) {
    currentSort = val;
    applyFilterAndSort();
}

function applyFilterAndSort() {
    const grid = document.getElementById('movie-grid');
    if (!grid) return;
    const cards = Array.from(grid.querySelectorAll('.movie-card'));
    
    cards.forEach(card => {
        const mType = card.getAttribute('data-type');
        const matches = (currentFilter === 'all') || (currentFilter === 'movie' && mType === 'movie') || (currentFilter === 'tv' && mType === 'tv');
        card.style.display = matches ? 'flex' : 'none';
    });

    cards.sort((a, b) => {
        if (currentSort === 'pop') {
            const popA = parseFloat(a.getAttribute('data-pop') || 0);
            const popB = parseFloat(b.getAttribute('data-pop') || 0);
            return popB - popA;
        } else if (currentSort === 'year') {
            const yrA = parseInt(a.getAttribute('data-year') || 0);
            const yrB = parseInt(b.getAttribute('data-year') || 0);
            return yrB - yrA;
        } else if (currentSort === 'rating') {
            const rA = parseFloat(a.getAttribute('data-rating') || 0);
            const rB = parseFloat(b.getAttribute('data-rating') || 0);
            return rB - rA;
        }
        return 0;
    });

    cards.forEach(c => grid.appendChild(c));
}
</script>


    
    




<script src="/kop_series.js?v=202605"></script></body>
</html>
"""
@functools.lru_cache(maxsize=128)
def _fetch_actor_data_cached(person_id):
    try:
        p_url = f"https://api.themoviedb.org/3/person/{person_id}?api_key={TMDB_API_KEY}&language=es-MX"
        p_resp = SESSION.get(p_url, headers=HEADERS, timeout=4)
        person_info = p_resp.json() if p_resp.status_code == 200 else {}
        
        name = person_info.get("name") or "Actor"
        profile_path = person_info.get("profile_path")
        avatar = f"https://image.tmdb.org/t/p/w300{profile_path}" if profile_path else ""
        department = person_info.get("known_for_department") or "Actuación"
        if department == "Acting":
            department = "Actuación"
        elif department == "Directing":
            department = "Dirección"
            
        c_url = f"https://api.themoviedb.org/3/person/{person_id}/combined_credits?api_key={TMDB_API_KEY}&language=es-MX"
        c_resp = SESSION.get(c_url, headers=HEADERS, timeout=5)
        if c_resp.status_code != 200:
            return {"person": {"name": name, "avatar": avatar, "department": department}, "items": tuple()}
            
        credits_data = c_resp.json()
        cast_list = credits_data.get("cast", [])
        crew_list = [c for c in credits_data.get("crew", []) if c.get("job") in ("Director", "Directing", "Creator")]
        
        raw_items = cast_list + crew_list
        seen = set()
        items = []
        
        for c in raw_items:
            m_type = c.get("media_type")
            if m_type not in ("movie", "tv"):
                continue
            tmdb_id = c.get("id")
            poster = c.get("poster_path")
            if not tmdb_id or not poster or tmdb_id in seen:
                continue
            seen.add(tmdb_id)
            
            title = c.get("title") or c.get("name") or ""
            orig = c.get("original_title") or c.get("original_name") or title
            date = c.get("release_date") or c.get("first_air_date") or ""
            year = date[:4] if date else ""
            vote_avg = c.get("vote_average") or 0
            rating_str = f"{vote_avg:.1f}" if vote_avg > 0 else "N/D"
            vote_count = c.get("vote_count") or 0
            pop = c.get("popularity") or 0
            
            items.append({
                "tmdb_id": tmdb_id,
                "media_type": m_type,
                "title_es": title,
                "title_orig": orig,
                "display_title": orig or title,
                "year": year,
                "poster": f"https://image.tmdb.org/t/p/w500{poster}",
                "rating": rating_str,
                "vote_count": vote_count,
                "popularity": pop
            })
            
        items.sort(key=lambda x: (x["vote_count"], x["popularity"]), reverse=True)
        
        return {
            "person": {
                "name": name,
                "avatar": avatar,
                "department": department
            },
            "items": tuple(items[:90])
        }
    except Exception as e:
        print(f"[Actor error] {e}")
        return {"person": {"name": "Actor", "avatar": "", "department": "Actuación"}, "items": tuple()}


def _fetch_actor_filmography_cached(person_id):
    return list(_fetch_actor_data_cached(person_id).get("items", tuple()))


@app.route('/actor/<int:person_id>')
def actor_page(person_id):
    data = _fetch_actor_data_cached(person_id)
    items = list(data.get("items", tuple()))
    person = data.get("person", {})
    movies_count = sum(1 for x in items if x.get("media_type") == "movie")
    series_count = sum(1 for x in items if x.get("media_type") == "tv")
    return render_template_string(
        ACTOR_HTML,
        items=items,
        person=person,
        movies_count=movies_count,
        series_count=series_count
    )




VAULT_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_vault_cache_full.json")
VAULT_SEEDS_FILE = os.path.expanduser("~/kop_vault_seeds.json")
VAULT_MEM_LIST = []

def _init_vault_mem():
 global VAULT_MEM_LIST
 if os.path.exists(VAULT_CACHE_FILE):
  try:
   VAULT_MEM_LIST = json.load(open(VAULT_CACHE_FILE, "r", encoding="utf-8"))
   if len(VAULT_MEM_LIST) > 200: return
  except Exception: pass
 if os.path.exists(VAULT_SEEDS_FILE):
  seeds = json.load(open(VAULT_SEEDS_FILE, "r", encoding="utf-8"))
  VAULT_MEM_LIST = [{
   "id": 0, "title": s["q"], "orig": s["q"], "year": "", "rating": 8.0,
   "poster": "", "overview": "Cargando sinopsis oficial de TMDB...",
   "cat": s["cat"], "sub": s["sub"], "type": s.get("type", "movie")
  } for s in seeds]

def _resolve_one_vault(idx_seed):
 idx, seed = idx_seed
 q = seed["q"]
 pref_type = seed.get("type", "movie")
 try:
  r = SESSION.get(f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(q)}", headers=HEADERS, timeout=4.5)
  res = [x for x in (r.json().get("results", []) if r.status_code == 200 else []) if x.get("media_type") in ("movie", "tv")]
  if res:
   typed = [x for x in res if x.get("media_type") == pref_type]
   it = typed[0] if typed else res[0]
   mt = it.get("media_type", pref_type)
   p = it.get("poster_path")
   dt = it.get("release_date") or it.get("first_air_date") or ""
   VAULT_MEM_LIST[idx] = {
    "id": it.get("id") or 0,
    "title": it.get("title") or it.get("name") or q,
    "orig": it.get("original_title") or it.get("original_name") or q,
    "year": dt[:4] if dt else "",
    "rating": round(it.get("vote_average") or 7.8, 1),
    "poster": f"https://image.tmdb.org/t/p/w342{p}" if p else "",
    "overview": it.get("overview") or "Toca en Tráiler & Ficha para ver más detalles.",
    "cat": seed["cat"],
    "sub": seed["sub"],
    "type": mt
   }
 except Exception:
  pass

def _warm_vault_bg():
 _init_vault_mem()
 if os.path.exists(VAULT_CACHE_FILE) and len(VAULT_MEM_LIST) > 200 and VAULT_MEM_LIST[0].get("poster"):
  return
 if not os.path.exists(VAULT_SEEDS_FILE): return
 seeds = json.load(open(VAULT_SEEDS_FILE, "r", encoding="utf-8"))
 list(GLOBAL_EXECUTOR.map(_resolve_one_vault, enumerate(seeds)))
 try:
  json.dump(VAULT_MEM_LIST, open(VAULT_CACHE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
 except Exception: pass

threading.Thread(target=_warm_vault_bg, daemon=True).start()

@app.route("/api/kop/vault")
def api_kop_vault():
 if not VAULT_MEM_LIST: _init_vault_mem()
 return jsonify({"items": VAULT_MEM_LIST})


@app.route("/api/kop/vault/remove", methods=["POST"])
def api_kop_vault_remove():
 global VAULT_MEM_LIST
 d = request.get_json(silent=True) or {}
 t = (d.get("title") or "").strip().lower()
 orig = (d.get("orig") or "").strip().lower()
 if not t and not orig:
  return jsonify({"ok": False})
 VAULT_MEM_LIST = [
  x for x in VAULT_MEM_LIST
  if (x.get("title") or "").strip().lower() != t
  and (x.get("orig") or "").strip().lower() != orig
 ]
 try:
  json.dump(VAULT_MEM_LIST, open(VAULT_CACHE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
 except Exception: pass
 try:
  if os.path.exists(VAULT_SEEDS_FILE):
   seeds = json.load(open(VAULT_SEEDS_FILE, "r", encoding="utf-8"))
   seeds = [s for s in seeds if s.get("q", "").strip().lower() not in (t, orig)]
   json.dump(seeds, open(VAULT_SEEDS_FILE, "w", encoding="utf-8"), ensure_ascii=False)
 except Exception: pass
 return jsonify({"ok": True, "count": len(VAULT_MEM_LIST)})

@app.route('/api/kop/discover')
def api_kop_discover():
    content_type = request.args.get('type', 'movie').strip()
    catalog = request.args.get('catalog', 'popular').strip()
    genre_id = request.args.get('genre', '').strip()
    provider_id = request.args.get('provider', '').strip()

    tmdb_type = 'movie'
    extra_params = []

    if content_type == 'tv':
        tmdb_type = 'tv'
    elif content_type == 'anime':
        tmdb_type = 'tv'
        extra_params.append('with_genres=16')
        extra_params.append('with_original_language=ja')
    elif content_type == 'kdrama':
        tmdb_type = 'tv'
        extra_params.append('with_original_language=ko')
    elif content_type == 'docu':
        extra_params.append('with_genres=99')
    elif content_type == 'animation':
        extra_params.append('with_genres=16')
    elif content_type == 'spanish':
        extra_params.append('with_original_language=es')
    elif content_type == 'scifi':
        extra_params.append('with_genres=878|14|10765')
    elif content_type == 'horror':
        extra_params.append('with_genres=27|53')
    elif content_type == 'classic_cinema':
        extra_params.append('primary_release_date.lte=1999-12-31')
        extra_params.append('vote_count.gte=100')
    elif content_type == 'action':
        extra_params.append('with_genres=28|12|10759')
    elif content_type == 'comedy':
        extra_params.append('with_genres=35')

    if genre_id and genre_id != 'all':
        if tmdb_type == 'tv':
            genre_tv_map = {
                '28': '10759',
                '12': '10759',
                '878': '10765',
                '14': '10765',
                '10752': '10768'
            }
            extra_params.append(f"with_genres={urllib.parse.quote(genre_tv_map.get(genre_id, genre_id))}")
        else:
            extra_params.append(f"with_genres={urllib.parse.quote(genre_id)}")

    watch_region = 'MX'
    if provider_id in ['15', '386']:
        watch_region = 'US'
    elif provider_id in ['149', '63']:
        watch_region = 'ES'

    if provider_id and provider_id != 'all':
        extra_params.append(f"with_watch_providers={urllib.parse.quote(provider_id)}")
        extra_params.append(f"watch_region={watch_region}")

    if catalog == 'top_rated':
        extra_params.append('sort_by=vote_average.desc&vote_count.gte=300')
    elif catalog == 'now_playing':
        if tmdb_type == 'movie':
            extra_params.append('with_release_type=2|3&sort_by=popularity.desc')
        else:
            extra_params.append('air_date.gte=2024-01-01&sort_by=popularity.desc')
    elif catalog == 'new':
        if tmdb_type == 'movie':
            extra_params.append('sort_by=primary_release_date.desc&vote_count.gte=15')
        else:
            extra_params.append('sort_by=first_air_date.desc&vote_count.gte=15')
    elif catalog == 'classics':
        if tmdb_type == 'movie':
            extra_params.append('primary_release_date.lte=1999-12-31&vote_average.gte=7.5&vote_count.gte=400&sort_by=vote_average.desc')
        else:
            extra_params.append('first_air_date.lte=2005-12-31&vote_average.gte=7.5&vote_count.gte=250&sort_by=vote_average.desc')
    elif catalog == 'hidden_gems':
        extra_params.append('vote_average.gte=7.6&vote_count.gte=80&vote_count.lte=900&sort_by=vote_average.desc')
    elif catalog == 'most_voted':
        extra_params.append('sort_by=vote_count.desc')
    elif catalog == 'blockbusters':
        if tmdb_type == 'movie':
            extra_params.append('sort_by=revenue.desc')
        else:
            extra_params.append('sort_by=vote_count.desc')
    elif catalog == 'family_favorites':
        extra_params.append('with_genres=10751&sort_by=popularity.desc')
    elif catalog == 'upcoming':
        if tmdb_type == 'movie':
            extra_params.append('primary_release_date.gte=2025-01-01&sort_by=popularity.desc')
        else:
            extra_params.append('air_date.gte=2025-01-01&sort_by=popularity.desc')
    elif catalog == 'trending_day':
        extra_params.append('sort_by=popularity.desc')
    else:
        extra_params.append('sort_by=popularity.desc')

    page_str = request.args.get('page', '1').strip()
    try:
        page_num = max(1, min(100, int(page_str)))
    except Exception:
        page_num = 1

    cache_key = f"kop_disc_{tmdb_type}_{catalog}_{genre_id}_{provider_id}_{content_type}_p{page_num}"
    cached = kop_cache_get(cache_key)
    if cached and cached.get('results'):
        return jsonify(cached)

    url = f"https://api.themoviedb.org/3/discover/{tmdb_type}?api_key={TMDB_API_KEY}&language=es-MX&page={page_num}&include_adult=false"
    if extra_params:
        url += "&" + "&".join(extra_params)

    items = []
    total_pages = 1
    try:
        r = SESSION.get(url, headers=HEADERS, timeout=8.0)
        if r.status_code == 200:
            data = r.json()
            total_pages = data.get('total_pages', 1)
            for row in data.get('results', []):
                p_path = row.get('poster_path')
                title = row.get('title') or row.get('name') or ''
                rel_date = row.get('release_date') or row.get('first_air_date') or ''
                year = rel_date[:4] if rel_date else ''
                vote = row.get('vote_average') or 0
                if title:
                    items.append({
                        'id': row.get('id'),
                        'title': title,
                        'original_title': row.get('original_title') or row.get('original_name') or title,
                        'poster': f"https://image.tmdb.org/t/p/w500{p_path}" if p_path else '',
                        'year': year,
                        'rating': round(vote, 1),
                        'overview': row.get('overview') or 'Sin sinopsis disponible.',
                        'type': tmdb_type
                    })
    except Exception as e:
        print(f"[Kop Discover Error] {e}")

    if not items and page_num == 1:
        backup_list = [
            {'id': 533535, 'title': 'Deadpool & Wolverine', 'original_title': 'Deadpool & Wolverine', 'poster': 'https://image.tmdb.org/t/p/w500/8cdWjvZQUExUUTzyp4t6EDMubfO.jpg', 'year': '2024', 'rating': 7.7, 'overview': 'Un apático Wade Wilson se afana en la vida civil tras dejar atrás sus días como Deadpool. Cuando su mundo se enfrenta a una amenaza existencial, debe volver a ponerse el traje.', 'type': 'movie'},
            {'id': 558449, 'title': 'Gladiator II', 'original_title': 'Gladiator II', 'poster': 'https://image.tmdb.org/t/p/w500/2cxhvwyEwRlysAmRH4iodkvo0z5.jpg', 'year': '2024', 'rating': 6.8, 'overview': 'Años después de presenciar la muerte del admirado héroe Máximo, Lucio debe entrar en el Coliseo tras la conquista de su hogar por los emperadores tiranos.', 'type': 'movie'},
            {'id': 693134, 'title': 'Dune: Parte Dos', 'original_title': 'Dune: Part Two', 'poster': 'https://image.tmdb.org/t/p/w500/8b8R8l88Qje9dn9OE8PY05Nxl1X.jpg', 'year': '2024', 'rating': 8.2, 'overview': 'Paul Atreides se une a Chani y a los Fremen mientras busca venganza contra los conspiradores que destruyeron a su familia.', 'type': 'movie'},
            {'id': 1022789, 'title': 'Del revés 2 (Inside Out 2)', 'original_title': 'Inside Out 2', 'poster': 'https://image.tmdb.org/t/p/w500/vpnVM9B6NMmQpWeZvzLvDESb2QY.jpg', 'year': '2024', 'rating': 7.6, 'overview': 'La sede central en la mente de Riley sufre una repentina demolición para hacer espacio a algo totalmente inesperado: ¡nuevas emociones!', 'type': 'movie'},
            {'id': 945961, 'title': 'Alien: Romulus', 'original_title': 'Alien: Romulus', 'poster': 'https://image.tmdb.org/t/p/w500/b33nnKl1GSFbao8l3urDDgr4YxF.jpg', 'year': '2024', 'rating': 7.2, 'overview': 'Jóvenes colonizadores espaciales se encuentran cara a cara con la forma de vida más aterradora del universo en una estación espacial desierta.', 'type': 'movie'},
            {'id': 889737, 'title': 'Joker: Folie à Deux', 'original_title': 'Joker: Folie à Deux', 'poster': 'https://image.tmdb.org/t/p/w500/aciPqi0o99oPFFJJNXGH29KWYQI.jpg', 'year': '2024', 'rating': 5.6, 'overview': 'Arthur Fleck en Arkham esperando el juicio por sus crímenes como Joker, luchando con su doble identidad y tropezando con el amor.', 'type': 'movie'},
            {'id': 194764, 'title': 'El Pingüino (The Penguin)', 'original_title': 'The Penguin', 'poster': 'https://image.tmdb.org/t/p/w500/smGv2E7c191a7AilzM1w7a45Xh5.jpg', 'year': '2024', 'rating': 8.5, 'overview': 'Tras la caída del imperio de Falcone, Oz Cobb busca dominar el submundo criminal de Gotham City.', 'type': 'tv'},
            {'id': 94605, 'title': 'Arcane', 'original_title': 'Arcane', 'poster': 'https://image.tmdb.org/t/p/w500/fqldf2t8ztc9aiwn397rDit3QgL.jpg', 'year': '2024', 'rating': 8.7, 'overview': 'Dos hermanas luchan en bandos opuestos de una guerra tecnológica y mágica entre Piltóver y Zaun.', 'type': 'tv'},
            {'id': 126308, 'title': 'Shōgun', 'original_title': 'Shōgun', 'poster': 'https://image.tmdb.org/t/p/w500/7O4iVfOMQmdCSxhOg1WnzG1AgYT.jpg', 'year': '2024', 'rating': 8.5, 'overview': 'En el Japón feudal de 1600, Lord Yoshii Toranaga lucha por su supervivencia frente a la alianza de sus enemigos.', 'type': 'tv'},
            {'id': 872585, 'title': 'Oppenheimer', 'original_title': 'Oppenheimer', 'poster': 'https://image.tmdb.org/t/p/w500/ncKCQVJelvfnR2q9hV5k0tq8b1p.jpg', 'year': '2023', 'rating': 8.1, 'overview': 'La historia del físico J. Robert Oppenheimer y el desarrollo de la bomba atómica en el Proyecto Manhattan.', 'type': 'movie'},
            {'id': 569094, 'title': 'Spider-Man: Cruzando el Multiverso', 'original_title': 'Spider-Man: Across the Spider-Verse', 'poster': 'https://image.tmdb.org/t/p/w500/8j58iPlW987114v97P6E4J9p9d5.jpg', 'year': '2023', 'rating': 8.4, 'overview': 'Miles Morales emprende una aventura épica a través del Multiverso junto a Gwen Stacy y una sociedad de Spider-Héroes.', 'type': 'movie'},
            {'id': 1034541, 'title': 'Terrifier 3', 'original_title': 'Terrifier 3', 'poster': 'https://image.tmdb.org/t/p/w500/ju10W5ga264n82rC3L5fQ5h4G4U.jpg', 'year': '2024', 'rating': 6.8, 'overview': 'Art the Clown regresa para sembrar el terror entre los desprevenidos residentes de Miles County en víspera navideña.', 'type': 'movie'}
        ]
        items = backup_list

    payload = {
        'results': items,
        'page': page_num,
        'has_more': len(items) >= 12 and page_num < total_pages,
        'total_pages': total_pages
    }
    if items:
        kop_cache_set(cache_key, payload)
    return jsonify(payload)

@app.route('/api/kop/tv_seasons')
def api_kop_tv_seasons():
    tid = request.args.get('tmdb_id', '').strip()
    iid = request.args.get('imdb_id', '').strip()
    q = request.args.get('q', '').strip()
    ck = f"tv_s_{tid}_{iid}_{q}"
    c = kop_cache_get(ck, 1800)
    if c: return jsonify(c)
    if not tid and iid:
        try:
            fr = SESSION.get(f"https://api.themoviedb.org/3/find/{iid}?api_key={TMDB_API_KEY}&external_source=imdb_id", headers=HEADERS, timeout=4)
            if fr.status_code == 200 and fr.json().get('tv_results'):
                tid = str(fr.json()['tv_results'][0].get('id', ''))
        except Exception: pass
    seasons, sname, mposter = [], q, ""
    if tid:
        try:
            r = SESSION.get(f"https://api.themoviedb.org/3/tv/{tid}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=4.5)
            if r.status_code == 200:
                d = r.json()
                sname = q if (q and re.search(r'[a-zA-Z]', q)) else (d.get('name') or d.get('original_name') or q)
                if d.get('poster_path'): mposter = f"https://image.tmdb.org/t/p/w342{d['poster_path']}"
                for s in d.get('seasons') or []:
                    sn, ec = s.get('season_number'), s.get('episode_count') or 0
                    if sn is None or sn <= 0 or ec <= 0: continue
                    sp = f"https://image.tmdb.org/t/p/w342{s['poster_path']}" if s.get('poster_path') else mposter
                    seasons.append({'season': sn, 'name': s.get('name') or f"Temp {sn}", 'poster': sp, 'episode_count': ec})
        except Exception: pass
    out = {'tmdb_id': tid, 'imdb_id': iid, 'series_name': sname, 'poster': mposter, 'seasons': seasons}
    if seasons: kop_cache_set(ck, out)
    return jsonify(out)

@app.route('/api/kop/tv_episodes')
def api_kop_tv_episodes():
    tid = request.args.get('tmdb_id', '').strip()
    iid = request.args.get('imdb_id', '').strip()
    sn = request.args.get('season', '1').strip()
    ck = f"tv_e_{tid}_{iid}_s{sn}"
    c = kop_cache_get(ck, 1800)
    if c: return jsonify(c)
    eps = []
    if tid:
        try:
            r = SESSION.get(f"https://api.themoviedb.org/3/tv/{tid}/season/{sn}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=4.5)
            if r.status_code == 200:
                for ep in r.json().get('episodes') or []:
                    en = ep.get('episode_number')
                    if not en: continue
                    st = f"https://image.tmdb.org/t/p/w300{ep['still_path']}" if ep.get('still_path') else ""
                    eps.append({'episode': en, 'title': ep.get('name') or f"Episodio {en}", 'overview': ep.get('overview') or "", 'thumbnail': st})
        except Exception: pass
    if not eps and iid:
        try:
            rl = SESSION.get(f"https://api.tvmaze.com/lookup/shows?imdb={iid}", timeout=4)
            if rl.status_code == 200:
                sid = rl.json().get('id')
                re_r = SESSION.get(f"https://api.tvmaze.com/shows/{sid}/episodes", timeout=4.5)
                if re_r.status_code == 200:
                    for ep in re_r.json():
                        if str(ep.get('season')) == str(sn):
                            eps.append({'episode': ep.get('number'), 'title': ep.get('name') or f"Episodio {ep.get('number')}", 'overview': re.sub(r'<[^>]+>', '', ep.get('summary') or '').strip(), 'thumbnail': (ep.get('image') or {}).get('medium') or ""})
        except Exception: pass
    out = {'season': int(sn) if sn.isdigit() else 1, 'episodes': eps}
    if eps: kop_cache_set(ck, out)
    return jsonify(out)

@app.route('/api/kop/details')
def api_kop_details():
    media_id = request.args.get('id', '').strip()
    media_type = request.args.get('type', 'movie').strip()
    if not media_id:
        return jsonify({'error': 'Missing id'}), 400

    cache_key = f"kop_det_{media_type}_{media_id}"
    cached = kop_cache_get(cache_key)
    if cached:
        return jsonify(cached)

    url = f"https://api.themoviedb.org/3/{media_type}/{media_id}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=videos,credits"
    data_out = {}
    try:
        r = SESSION.get(url, headers=HEADERS, timeout=5.0)
        if r.status_code == 200:
            d = r.json()
            title = d.get('title') or d.get('name') or ''
            overview = d.get('overview') or ''
            if not overview:
                url_en = f"https://api.themoviedb.org/3/{media_type}/{media_id}?api_key={TMDB_API_KEY}&language=en-US"
                r_en = SESSION.get(url_en, headers=HEADERS, timeout=3.5)
                if r_en.status_code == 200:
                    overview = r_en.json().get('overview') or 'Sin descripción disponible.'

            vids = d.get('videos', {}).get('results', [])
            yt_key = ''
            for v in vids:
                if v.get('site') == 'YouTube' and (v.get('type') == 'Trailer' or not yt_key):
                    yt_key = v.get('key')
                    if v.get('type') == 'Trailer':
                        break

            if not yt_key:
                url_v_en = f"https://api.themoviedb.org/3/{media_type}/{media_id}/videos?api_key={TMDB_API_KEY}"
                r_v = SESSION.get(url_v_en, headers=HEADERS, timeout=3.5)
                if r_v.status_code == 200:
                    v_data = r_v.json()
                    for v in v_data.get('results', []):
                        if v.get('site') == 'YouTube' and (v.get('type') == 'Trailer' or not yt_key):
                            yt_key = v.get('key')
                            if v.get('type') == 'Trailer':
                                break

            genres_list = [g.get('name') for g in d.get('genres', []) if g.get('name')]
            genres_str = " • ".join(genres_list[:3])
            rel_date = d.get('release_date') or d.get('first_air_date') or ''
            year = rel_date[:4] if rel_date else ''

            cx = _extract_tmdb_extra(d)
            data_out = {
                'id': d.get('id'),
                'title': title,
                'year': year,
                'rating': round(d.get('vote_average') or 0, 1),
                'vote_count': d.get('vote_count') or 0,
                'overview': overview or 'Sinopsis no disponible en este momento.',
                'genres': genres_str,
                'trailer_key': yt_key,
                'poster': f"https://image.tmdb.org/t/p/w500{d.get('poster_path')}" if d.get('poster_path') else '',
                'backdrop': f"https://image.tmdb.org/t/p/w780{d.get('backdrop_path')}" if d.get('backdrop_path') else '',
                'cast': cx[0],
                'saga': cx[1]
            }
    except Exception as e:
        print(f"[Kop Details Error] {e}")

    kop_cache_set(cache_key, data_out)
    return jsonify(data_out)

@app.route('/api/suggest')
def api_suggest():
    q = request.args.get('q', '').strip()
    if not q or len(q) < 2:
        return jsonify({'suggestions': []})
    res = _fetch_tmdb_suggest_cached(q.lower())
    return jsonify({'suggestions': list(res)})

def _jarvis_tmdb_context(q_str):
    ctx = {
        "title": q_str, "orig": q_str, "year": "2025", "duration": "Por confirmar (aprox. 2h 15m)",
        "director": "No disponible", "cast": "Reparto en actualización", "overview": "",
        "genres": "", "rating": "8.0", "curiosity": "", "similar": [], "saga": []
    }
    try:
        q_clean = re.sub(r"\bs\d+e\d+\b", "", q_str, flags=re.I).strip() or q_str
        r = SESSION.get(f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(q_clean)}", headers=HEADERS, timeout=4)
        items = [x for x in (r.json().get("results", []) if r.status_code == 200 else []) if x.get("media_type") in ("movie", "tv")]
        if not items:
            return ctx
        it = items[0]
        mtype, tid = it.get("media_type", "movie"), it.get("id")
        dr = SESSION.get(f"https://api.themoviedb.org/3/{mtype}/{tid}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=credits,recommendations,similar", headers=HEADERS, timeout=4.5)
        if dr.status_code != 200:
            return ctx
        d = dr.json()
        ctx["title"] = d.get("title") or d.get("name") or q_str
        ctx["orig"] = d.get("original_title") or d.get("original_name") or ctx["title"]
        rel = d.get("release_date") or d.get("first_air_date") or ""
        ctx["year"] = rel[:4] if rel else ""
        ctx["overview"] = d.get("overview") or "Sin sinopsis oficial registrada aún."
        ctx["rating"] = f"{d.get('vote_average', 0):.1f}"
        ctx["genres"] = ", ".join([g.get("name", "") for g in d.get("genres", []) if g.get("name")])

        # Duración exacta
        if mtype == "movie":
            rt = d.get("runtime") or 0
            ctx["duration"] = f"{rt // 60}h {rt % 60}m ({rt} min)" if rt > 0 else "En cartelera / Por confirmar"
        else:
            ns, ne = d.get("number_of_seasons", 1), d.get("number_of_episodes", 1)
            ert = (d.get("episode_run_time") or [45])[0]
            ctx["duration"] = f"{ns} Temp · {ne} Eps (~{ert} min/ep)"

        # Director y Actores principales
        cr = d.get("credits", {})
        dirs = [c.get("name") for c in cr.get("crew", []) if c.get("job") == "Director"]
        if not dirs and d.get("created_by"):
            dirs = [c.get("name") for c in d.get("created_by", [])]
        ctx["director"] = ", ".join(dirs[:2]) if dirs else "Dirección confirmada por estudio"

        cast_arr = []
        for c in cr.get("cast", [])[:6]:
            nm, ch = c.get("name", ""), c.get("character", "")
            cast_arr.append(f"{nm} ({ch})" if ch else nm)
        if cast_arr:
            ctx["cast"] = ", ".join(cast_arr)

        # Curiosidad real de producción
        bud, rev = d.get("budget") or 0, d.get("revenue") or 0
        tag = d.get("tagline") or ""
        parts_cur = [f"Título original: '{ctx['orig']}' ({ctx['year']})."]
        if tag: parts_cur.append(f"Lema oficial: «{tag}».")
        if bud > 0: parts_cur.append(f"Presupuesto estimado: ${bud/1e6:.0f}M USD.")
        if rev > 0: parts_cur.append(f"Recaudación mundial: ${rev/1e6:.0f}M USD.")
        if ctx["genres"]: parts_cur.append(f"Géneros: {ctx['genres']} · Valoración TMDB: ⭐ {ctx['rating']}/10.")
        ctx["curiosity"] = " ".join(parts_cur)

        # Películas similares reales
        recs = (d.get("recommendations", {}).get("results") or []) + (d.get("similar", {}).get("results") or [])
        seen_t = set()
        for rc in recs:
            rt_title = rc.get("title") or rc.get("name")
            if not rt_title or rt_title in seen_t: continue
            seen_t.add(rt_title)
            ry = (rc.get("release_date") or rc.get("first_air_date") or "")[:4]
            rv = rc.get("vote_average") or 7.5
            match_pct = min(99, max(82, int(rv * 10 + 8)))
            ov = (rc.get("overview") or "Recomendada por compartir universo, estilo visual y ritmo narrativo.").strip()
            if len(ov) > 135: ov = ov[:132].rsplit(" ", 1)[0] + "..."
            ctx["similar"].append({"title": rt_title, "year": ry or "Cine", "match": match_pct, "reason": ov})
            if len(ctx["similar"]) >= 4: break

        # Saga / Cronología
        col = d.get("belongs_to_collection")
        if col and col.get("id"):
            cr_col = SESSION.get(f"https://api.themoviedb.org/3/collection/{col['id']}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=3.5)
            if cr_col.status_code == 200:
                pts = cr_col.json().get("parts", [])
                pts.sort(key=lambda x: x.get("release_date") or "9999")
                ctx["saga"] = [f"{p.get('title')} ({(p.get('release_date') or '')[:4]})" for p in pts if p.get("title")]
    except Exception as e:
        print("[Jarvis TMDB Context Warn]", e)
    return ctx

def _ask_jarvis_free_ai(sys_msg, usr_msg):
    # 1. Intentar motor gratuito sin API Key (Pollinations OpenAI Endpoint)
    try:
        r = SESSION.post(
            "https://text.pollinations.ai/openai",
            headers={"Content-Type": "application/json"},
            json={
                "model": "openai",
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": usr_msg}
                ]
            },
            timeout=9
        )
        if r.status_code == 200:
            j = r.json()
            txt = ((j.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            if txt and len(txt) > 5:
                return txt
    except Exception:
        pass

    # 2. Segundo endpoint GET directo sin API Key
    try:
        full_p = urllib.parse.quote(f"{sys_msg}\n\nPregunta: {usr_msg}")
        r2 = SESSION.get(f"https://text.pollinations.ai/{full_p}?model=openai", headers=HEADERS, timeout=8)
        if r2.status_code == 200 and len(r2.text.strip()) > 5 and "<html" not in r2.text[:100].lower():
            return r2.text.strip()
    except Exception:
        pass
    return ""

@app.route('/api/gemini', methods=['POST'])
def api_gemini():
    try:
        d = request.get_json(silent=True) or request.form.to_dict() or {}
        act = d.get('action', '')
        q = (d.get('q') or d.get('query') or 'Película').strip()
        msg = d.get('question') or d.get('message') or d.get('prompt') or d.get('text') or q
        if isinstance(msg, list): msg = str(msg[-1])

        ctx = _jarvis_tmdb_context(q)

        if act == 'overview':
            if not ctx["similar"]:
                ctx["similar"] = [
                    {"title": "Dune: Parte Dos", "year": "2024", "match": 96, "reason": "Épica visual de gran escala ideal para pantallas IMAX y sonido envolvente."},
                    {"title": "Spider-Man: Across the Spider-Verse", "year": "2023", "match": 95, "reason": "Ritmo vertiginoso, acción espectacular y desarrollo profundo de personajes."},
                    {"title": "Avengers: Endgame", "year": "2019", "match": 93, "reason": "Evento cinematográfico imprescindible dentro del género de superhéroes y acción."},
                    {"title": "The Batman", "year": "2022", "match": 91, "reason": "Dirección cinematográfica de primer nivel con atmósfera inmersiva."}
                ]
            return jsonify({
                "similar": ctx["similar"],
                "details": {
                    "duration": ctx["duration"],
                    "director": ctx["director"],
                    "cast": ctx["cast"],
                    "curiosity": ctx["curiosity"] or ctx["overview"]
                }
            })

        # Modo Chat: Pasar el contexto verificado de TMDB a la IA gratuita
        saga_txt = (" -> ".join(ctx["saga"])) if ctx["saga"] else "Película independiente o saga en curso."
        sys_prompt = (
            "Eres J.A.R.V.I.S., el asistente experto en cine y series de The Kop Cinema. "
            "Responde siempre en español de forma clara, atractiva, directa y en máximo 4-5 líneas. "
            f"Datos oficiales de la obra analizada: Título: {ctx['title']} ({ctx['year']}), "
            f"Título original: {ctx['orig']}, Duración: {ctx['duration']}, Dirección: {ctx['director']}, "
            f"Reparto principal: {ctx['cast']}, Géneros: {ctx['genres']}, Nota: {ctx['rating']}/10, "
            f"Orden de la saga: {saga_txt}. Sinopsis: {ctx['overview']}"
        )
        ans = _ask_jarvis_free_ai(sys_prompt, str(msg))

        # Respaldo instantáneo inteligente si el servidor externo tarda
        if not ans:
            ml = str(msg).lower()
            if "dura" in ml or "imax" in ml or "formato" in ml:
                ans = f"⏱️ **{ctx['title']} ({ctx['year']})** tiene una duración registrada de **{ctx['duration']}** bajo la dirección de {ctx['director']}.\n\n🎬 Por su escala visual ({ctx['genres'] or 'Acción/Cine'}), vale totalmente la pena verla en **1080p BluRay / 4K o formato IMAX** con buen sistema de sonido."
            elif "actor" in ml or "reparto" in ml or "elenco" in ml:
                ans = f"🎭 **Reparto principal de {ctx['title']}:**\n{ctx['cast']}.\n\n🎬 Dirigida por: **{ctx['director']}**."
            elif "cronolog" in ml or "orden" in ml or "saga" in ml:
                if ctx["saga"]:
                    ans = f"📅 **Orden cronológico / de estreno de la saga:**\n• " + "\n• ".join(ctx["saga"])
                else:
                    ans = f"📅 **{ctx['title']} ({ctx['year']})** se puede disfrutar directamente. {ctx['overview'][:180]}"
            elif "crédito" in ml or "credito" in ml or "post" in ml:
                ans = f"🎬 En producciones de este corte ({ctx['genres'] or 'Blockbuster'}), te recomiendo quedarte tras el primer bloque de créditos gráficos, ya que suelen incluir avances clave para futuras entregas de la franquicia."
            else:
                ans = f"✨ **{ctx['title']} ({ctx['year']})** — Dirigida por {ctx['director']}.\n\n{ctx['overview']}\n\n🎭 **Protagonistas:** {ctx['cast']}."

        return jsonify({
            "response": ans, "reply": ans, "text": ans, "message": ans, "answer": ans,
            "candidates": [{"content": {"parts": [{"text": ans}]}}, {"text": ans}]
        })
    except Exception as e:
        err = "Error procesando consulta: " + str(e)
        return jsonify({"response": err, "reply": err, "answer": err}), 200


@app.route('/api/delayed_results')
def delayed_results():
    s_id = request.args.get('id', '')
    with pending_searches_lock:
        entry = PENDING_SEARCHES.get(s_id)
    if not entry:
        return jsonify({'done': True, 'results': [], 'html': '', 'total_count': 0})

    pending = entry.get('futures', [])
    new_items = []
    still_running = []

    for f in pending:
        if f.done():
            try:
                res = f.result() or []
                new_items.extend(res)
            except Exception:
                pass
        else:
            still_running.append(f)

    entry['futures'] = still_running
    is_done = (len(still_running) == 0)

    rendered_html = ""
    if new_items:
        new_items = filter_clean_results(new_items)
        def sort_direct(item):
            prio = item.get('priority', 4)
            try:
                seeds = -int(str(item.get('seeds', 0)).replace(',', '').strip())
            except Exception:
                seeds = 0
            return (prio, seeds)
        new_items.sort(key=sort_direct)

        start_idx = entry.get('initial_count', 0) + entry.get('accumulated', 0) + 1
        rendered_html = render_direct_cards_html(new_items, entry.get('sub_query', ''), entry.get('subtitles', []), start_idx)
        entry['accumulated'] = entry.get('accumulated', 0) + len(new_items)
        entry['direct_results'].extend(new_items)

    total = entry.get('initial_count', 0) + entry.get('accumulated', 0)

    if is_done:
        c_key = entry.get('cache_key')
        if c_key:
            SEARCH_CACHE[c_key] = {
                'time': time.time(),
                'meta': entry.get('meta', {}),
                'target_es': entry.get('target_es', ''),
                'target_en': entry.get('target_en', ''),
                'sub_query': entry.get('sub_query', ''),
                'subtitles': entry.get('subtitles', []),
                'dmm_results': entry.get('dmm_results', []),
                'direct_results': entry.get('direct_results', []),
                'nyaa_results': entry.get('nyaa_results', [])
            }
        with pending_searches_lock:
            PENDING_SEARCHES.pop(s_id, None)

    return jsonify({
        'done': is_done,
        'has_new': len(new_items) > 0,
        'html': rendered_html,
        'total_count': total
    })
@app.route('/')
def home():
    q = request.args.get('q', '').strip()
    dmm_results = []
    direct_results = []
    nyaa_results = []
    meta = {}
    subtitles = []
    target_es = q
    target_en = meta.get('title_orig') if (meta.get('found') and re.search(r'[a-zA-Z]', meta.get('title_orig',''))) else q
    sub_query = q
    pending_search_id = ""

    if q:
        req_type = request.args.get('type', '').strip().lower()
        req_id = request.args.get('tmdb_id', '').strip()
        cache_key = f"{q.lower().strip()}|{req_type}|{req_id}|{request.args.get('picked','')}"
        now = time.time()

        with pending_searches_lock:
            expired_keys = [k for k, v in PENDING_SEARCHES.items() if now - v.get('start_time', now) > 90]
            for k in expired_keys:
                PENDING_SEARCHES.pop(k, None)

        if cache_key in SEARCH_CACHE and (now - SEARCH_CACHE[cache_key]['time'] < 300):
            cached = SEARCH_CACHE[cache_key]
            return render_template_string(
                HTML,
                query=q,
                meta=cached['meta'],
                target_es=cached['target_es'],
                target_en=cached['target_en'],
                sub_query=cached['sub_query'],
                subtitles=cached['subtitles'],
                dmm_results=cached['dmm_results'],
                direct_results=cached['direct_results'],
                nyaa_results=cached.get('nyaa_results', []),
                results=cached['direct_results'],
                pending_search_id="",
                active_dontorrent=get_active_dontorrent()
            )

        is_picked = bool(req_id or request.args.get('picked') == '1')
        meta = get_movie_metadata(q, req_type, req_id)
        if is_picked and meta.get('media_type') == 'person' and meta.get('person_id'):
            return redirect(f"/actor/{meta['person_id']}")

        # Verificar si la ficha de TMDB realmente se llama como lo que escribió el usuario
        q_clean_low = re.sub(r'\bs\d+e\d+\b', '', q, flags=re.I).strip().lower()
        meta_names = {
            (meta.get('title_latino') or '').lower().strip(),
            (meta.get('title_orig') or '').lower().strip()
        }
        is_exact_meta = (q_clean_low in meta_names)

        if is_picked and meta.get('found'):
            target_es = meta.get('title_latino') or q
            target_en = meta.get('title_orig') or q
            year = meta.get('year', '')
            sub_query = f"{target_en} {year}".strip() if year else target_en
        else:
            # Búsqueda manual directa: mantener EXACTAMENTE el nombre que puso el usuario
            target_es = q
            target_en = meta.get('title_orig') if (meta.get('found') and re.search(r'[a-zA-Z]', meta.get('title_orig',''))) else q
            sub_query = q
            pass

        imdb_id = meta.get('imdb_id', '')
        media_type = meta.get('media_type', 'movie')
        ep_match0 = re.search(r's(\d+)e(\d+)', q, re.I)
        s_num0 = int(ep_match0.group(1)) if ep_match0 else None
        e_num0 = int(ep_match0.group(2)) if ep_match0 else None

        fut_dmm = GLOBAL_EXECUTOR.submit(search_debrid_media_manager, imdb_id, target_en, media_type, s_num0, e_num0)
        if not is_picked:
            # Buscar en TODOS los motores exactamente por el nombre escrito (q) sin filtrar por un solo IMDb ID
            fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, q, media_type, s_num0, e_num0)
            fut_tpb = GLOBAL_EXECUTOR.submit(search_thepiratebay, q, 'all')
            fut_yts = GLOBAL_EXECUTOR.submit(search_yts, q, "")
        elif media_type == 'tv':
            fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, target_en, 'tv', s_num0, e_num0)
            ep_m0 = re.search(r"s(\d+)e(\d+)", q, re.I)
            ep_q = f"{target_en} S{int(ep_m0.group(1)):02d}E{int(ep_m0.group(2)):02d}" if ep_m0 else target_en
            fut_tpb = GLOBAL_EXECUTOR.submit(search_thepiratebay, ep_q, 'tv')
            fut_yts = GLOBAL_EXECUTOR.submit(lambda: [])
        else:
            fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, target_en)
            fut_tpb = GLOBAL_EXECUTOR.submit(search_thepiratebay, target_en, 'movie')
            fut_yts = GLOBAL_EXECUTOR.submit(search_yts, target_en, imdb_id)
        ep_match = re.search(r's(\d+)e(\d+)', q, re.I)
        s_num = int(ep_match.group(1)) if ep_match else None
        e_num = int(ep_match.group(2)) if ep_match else None
        fut_latam = GLOBAL_EXECUTOR.submit(search_addon_latam, imdb_id, target_es, media_type, s_num, e_num)
        fut_cine = GLOBAL_EXECUTOR.submit(search_cinecalidad, target_es)
        fut_nyaa = GLOBAL_EXECUTOR.submit(search_nyaa, q, target_en, 'EXACT' if not is_picked else '')

        fut_tio = GLOBAL_EXECUTOR.submit(search_torrentio, imdb_id, media_type, s_num, e_num)
        fut_latadd = GLOBAL_EXECUTOR.submit(search_lat_add, imdb_id, target_es, media_type, s_num, e_num, meta.get('tmdb_id', ''))
        direct_map = {'latadd': fut_latadd, 'latam': fut_latam, 'tio': fut_tio, 'yts': fut_yts, 'tpb': fut_tpb, 'cine': fut_cine}
        all_futures = [fut_dmm, fut_subs, fut_nyaa] + list(direct_map.values())

        done, not_done = concurrent.futures.wait(all_futures, timeout=2.5)

        try:
            if fut_dmm in done:
                dmm_results = fut_dmm.result() or []
            else:
                dmm_results = fut_dmm.result(timeout=0.2) or []
        except Exception as e:
            print(f"[DMM Error] {e}")
            dmm_results = []

        try:
            if fut_subs in done:
                subtitles = fut_subs.result() or []
            else:
                subtitles = fut_subs.result(timeout=1.0) or []
        except Exception:
            subtitles = []

        
        try:
            if fut_nyaa in done:
                nyaa_results = fut_nyaa.result() or []
            else:
                nyaa_results = fut_nyaa.result(timeout=0.2) or []
        except Exception:
            nyaa_results = []
        def _sort_nyaa(item):
            try:
                sd = int(str(item.get('seeds', 0)).replace(',', '').strip())
            except:
                sd = 0
            return (0 if sd > 0 else 1, item.get('match_tier', 1), item.get('priority', 3), -sd)
        nyaa_results.sort(key=_sort_nyaa)
        nyaa_results = filter_clean_results(nyaa_results)

        pending_futures = []
        for name, f in direct_map.items():
            if f.done():
                try:
                    direct_results.extend(f.result() or [])
                except Exception:
                    pass
            else:
                pending_futures.append(f)

        def sort_dmm(item):
            instant = 0 if item.get('instant_rd') else 1
            prio = item.get('priority', 4)
            return (instant, prio)
        dmm_results.sort(key=sort_dmm)

        def sort_direct(item):
            prio = item.get('priority', 4)
            try:
                seeds = -int(str(item.get('seeds', 0)).replace(',', '').strip())
            except Exception:
                seeds = 0
            return (prio, seeds)
        direct_results.sort(key=sort_direct)

        dmm_results = filter_clean_results(dmm_results)
        direct_results = filter_clean_results(direct_results)

        if pending_futures:
            search_id = f"s_{int(now*1000)}"
            with pending_searches_lock:
                PENDING_SEARCHES[search_id] = {
                    'futures': pending_futures,
                    'sub_query': sub_query,
                    'subtitles': subtitles,
                    'initial_count': len(direct_results),
                    'accumulated': 0,
                    'cache_key': cache_key,
                    'start_time': now,
                    'meta': meta,
                    'target_es': target_es,
                    'target_en': target_en,
                    'dmm_results': dmm_results,
                    'direct_results': list(direct_results),
                    'nyaa_results': nyaa_results
                }
            pending_search_id = search_id
        else:
            if len(SEARCH_CACHE) > 80: SEARCH_CACHE.pop(next(iter(SEARCH_CACHE)), None)
            SEARCH_CACHE[cache_key] = {
                'time': now,
                'meta': meta,
                'target_es': target_es,
                'target_en': target_en,
                'sub_query': sub_query,
                'subtitles': subtitles,
                'dmm_results': dmm_results,
                'direct_results': direct_results,
                'nyaa_results': nyaa_results
            }

    return render_template_string(
        HTML,
        query=q,
        meta=meta,
        target_es=target_es,
        target_en=target_en,
        sub_query=sub_query,
        subtitles=subtitles,
        dmm_results=dmm_results,
        direct_results=direct_results,
        nyaa_results=nyaa_results,
        results=direct_results,
        pending_search_id=pending_search_id,
        active_dontorrent=get_active_dontorrent()
    )

@app.route('/portal/dontorrent')
def portal_dontorrent():
    q = request.args.get('q', '').strip()
    active = get_active_dontorrent()
    if not q:
        return redirect(active)
    safe_q = q.replace('"', "&quot;")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>DonTorrent</title>


    
    




<link rel="stylesheet" href="/kop_series.css?v=1791929064">
</head><body onload="document.forms[0].submit()">
    <form action="{active}/buscar" method="POST">
      <input type="hidden" name="valor" value="{safe_q}">
      <input type="hidden" name="Buscar" value="Buscar">
    </form>


    
    




<script src="/kop_series.js?v=202605"></script></body></html>"""

@app.route('/rd_download')
def rd_download():
    hash_val = request.args.get('hash', '').lower().strip()
    mag = request.args.get('magnet', '').strip()
    if not hash_val and not mag:
        return "Falta parámetro hash o magnet", 400

    target_magnet = mag or f"magnet:?xt=urn:btih:{hash_val}{TRACKERS}"

    if is_hash_or_magnet_infringing(hash_val, target_magnet):
        return render_template_string(ERROR_BLOCKED_HTML)

    try:
        add_resp = SESSION.post(
            "https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
            headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"},
            data={"magnet": target_magnet},
            timeout=8
        )

        if add_resp.status_code in (403, 451, 400):
            try:
                err_data = add_resp.json()
                if err_data.get("error") == "infringing_file" or err_data.get("error_code") == 35:
                    if hash_val:
                        with cache_lock:
                            BLOCKED_HASHES.add(hash_val)
                        save_cache()
                    return render_template_string(ERROR_BLOCKED_HTML)
            except Exception:
                pass

        if add_resp.status_code in (200, 201):
            t_id = add_resp.json().get('id')
            SESSION.post(
                f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{t_id}",
                headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"},
                data={"files": "all"},
                timeout=8
            )
            info_resp = SESSION.get(
                f"https://api.real-debrid.com/rest/1.0/torrents/info/{t_id}",
                headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"},
                timeout=8
            )
            if info_resp.status_code == 200:
                info_data = info_resp.json()
                links = info_data.get('links', [])
                if info_data.get('status') == 'downloaded' and links:
                    unres_resp = SESSION.post(
                        "https://api.real-debrid.com/rest/1.0/unrestrict/link",
                        headers={"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"},
                        data={"link": _pick_rd_link(info_data, request.args.get("ep","") or target_magnet)},
                        timeout=8
                    )
                    if unres_resp.status_code in (403, 451):
                        return render_template_string(ERROR_BLOCKED_HTML)
                    if unres_resp.status_code == 200:
                        dl = unres_resp.json().get('download')
                        if dl:
                            return redirect(dl)
    except Exception as e:
        print(f"[RD Download Error] {e}")

    return redirect(target_magnet)

@app.route('/api/extract_magnet')
def api_extract_magnet():
    u = request.args.get('url', '')
    m = extract_magnet_from_detail(u, '') if u else ''
    return jsonify({'magnet': m or ''})

@app.route('/play')
def play():
    u = request.args.get('url', '')
    s = request.args.get('source', '')
    if s in ('Lat-Add', 'Addon Latam') or 'lzid.me' in u or 'addonlatam' in u:
        return redirect(u)
    m = extract_magnet_from_detail(u, s)
    if m:
        h_match = re.search(r'urn:btih:([a-zA-Z0-9]{32,40})', m, re.I)
        h = h_match.group(1).lower() if h_match else ''
        if h and is_hash_or_magnet_infringing(h, m):
            return render_template_string(ERROR_BLOCKED_HTML)
        return redirect(m)
    return redirect(u)


@app.route('/tudum.mp3')
def serve_tudum_mp3():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tudum.mp3")
    if os.path.exists(p):
        with open(p, "rb") as f:
            return Response(f.read(), mimetype="audio/mpeg", headers={"Cache-Control": "public, max-age=86400"})
    return "", 404

@app.route('/sw.js')
def service_worker_js():
    sw_code = "self.addEventListener('install', e => self.skipWaiting()); self.addEventListener('activate', e => e.waitUntil(self.clients.claim())); self.addEventListener('fetch', () => {});"
    return Response(sw_code, mimetype='application/javascript')

@app.route('/icon-512.png')
def app_icon_512():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_icon_512.png")
    with open(p, "rb") as f:
        return Response(f.read(), mimetype='image/png', headers={'Cache-Control': 'no-cache'})

@app.route('/icon-192.png')
def app_icon_192():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_icon_192.png")
    with open(p, "rb") as f:
        return Response(f.read(), mimetype='image/png', headers={'Cache-Control': 'no-cache'})

@app.route('/icon.svg')
def app_icon_svg():
    return redirect('/icon-512.png')

@app.route('/manifest.json')
def web_manifest():
    manifest_data = {
        "id": "/",
        "name": "The Kop Cinema",
        "short_name": "The Kop Cinema",
        "description": "The Kop Cinema - Sala VIP, Películas, Series y Streaming",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#0a0907",
        "theme_color": "#0a0907",
        "icons": [
            {
                "src": "/icon-192.png?v=lfc_gold_hd",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any"
            },
            {
                "src": "/icon-512.png?v=lfc_gold_hd",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any"
            }
        ]
    }
    return Response(json.dumps(manifest_data), mimetype='application/manifest+json')

@app.route('/sub_vtt')
def sub_vtt():
    sub_path = request.args.get('url', '')
    if not sub_path:
        return Response("WEBVTT\n\n", mimetype='text/vtt')
    try:
        if sub_path.startswith(('http://', 'https://')) and not sub_path.lower().endswith('.zip'):
            sr = SESSION.get(sub_path, headers=HEADERS, timeout=8)
            if sr.status_code == 200:
                raw = sr.content
                try: txt = raw.decode('utf-8-sig')
                except UnicodeDecodeError: txt = raw.decode('latin-1', errors='replace')
                txt = txt.replace('\r\n', '\n').replace('\r', '\n')
                vtt = "WEBVTT\n\n" + re.sub(r'(\d{2}:\d{2}:\d{2}),(\d{3})', r'\1.\2', txt)
                return Response(vtt, mimetype='text/vtt; charset=utf-8', headers={'Access-Control-Allow-Origin': '*'})
        full_url = urllib.parse.urljoin('https://yts-subs.com/', sub_path)
        resp = SESSION.get(full_url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=6)
        if resp.status_code == 200:
            m = re.search(r'data-link=[\'"]([^\'"]+)[\'"]', resp.text)
            if m:
                dl_url = base64.b64decode(m.group(1)).decode('utf-8')
                zip_resp = SESSION.get(dl_url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=10)
                if zip_resp.status_code == 200:
                    zf = zipfile.ZipFile(io.BytesIO(zip_resp.content))
                    srt_names = [n for n in zf.namelist() if n.lower().endswith('.srt')]
                    if srt_names:
                        chosen = next((n for n in srt_names if any(w in n.lower() for w in ('spa', 'esp', 'spanish', 'castellano'))), srt_names[0])
                        raw = zf.read(chosen)
                        try:
                            txt = raw.decode('utf-8-sig')
                        except UnicodeDecodeError:
                            txt = raw.decode('latin-1', errors='replace')
                        txt = txt.replace('\r\n', '\n').replace('\r', '\n')
                        vtt = "WEBVTT\n\n" + re.sub(r'(\d{2}:\d{2}:\d{2}),(\d{3})', r'\1.\2', txt)
                        return Response(vtt, mimetype='text/vtt; charset=utf-8', headers={'Access-Control-Allow-Origin': '*'})
    except Exception as e:
        print(f"[Sub VTT error] {e}")
    return Response("WEBVTT\n\n", mimetype='text/vtt')

@app.route('/sub_dl')
def sub_dl():
    sub_path = request.args.get('url', '')
    if not sub_path:
        return redirect('/')
    full_url = 'https://yts-subs.com/'
    try:
        if sub_path.startswith(('http://', 'https://')) and not sub_path.lower().endswith('.zip'):
            sr = SESSION.get(sub_path, headers=HEADERS, timeout=8)
            if sr.status_code == 200:
                return Response(
                    sr.content,
                    mimetype='application/x-subrip',
                    headers={
                        'Content-Disposition': 'attachment; filename="subtitulo_es.srt"',
                        'Content-Type': 'application/x-subrip; charset=utf-8'
                    }
                )
        full_url = urllib.parse.urljoin('https://yts-subs.com/', sub_path)
        resp = SESSION.get(full_url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=6)
        if resp.status_code == 200:
            m = re.search(r'data-link=[\'"]([^\'"]+)[\'"]', resp.text)
            if m:
                dl_url = base64.b64decode(m.group(1)).decode('utf-8')
                zip_resp = SESSION.get(dl_url, headers={'User-Agent': HEADERS['User-Agent']}, timeout=10)
                if zip_resp.status_code == 200:
                    try:
                        zf = zipfile.ZipFile(io.BytesIO(zip_resp.content))
                        srt_names = [name for name in zf.namelist() if name.lower().endswith('.srt')]
                        if srt_names:
                            chosen = next((n for n in srt_names if any(w in n.lower() for w in ('spa', 'esp', 'spanish', 'castellano'))), srt_names[0])
                            srt_bytes = zf.read(chosen)
                            out_filename = os.path.basename(chosen)
                            if not out_filename.lower().endswith('.srt'):
                                out_filename += '.srt'
                            quoted_fname = urllib.parse.quote(out_filename)
                            return Response(
                                srt_bytes,
                                mimetype='application/x-subrip',
                                headers={
                                    'Content-Disposition': f'attachment; filename="{out_filename}"; filename*=UTF-8\'\'{quoted_fname}',
                                    'Content-Type': 'application/x-subrip; charset=utf-8'
                                }
                            )
                    except Exception as ze:
                        print(f"[Sub Zip extract error] {ze}")
                return redirect(dl_url)
    except Exception as e:
        print(f"[Sub DL error] {e}")
    return redirect(full_url)

def _cleanup_idle_node_streams():
    now = time.time()
    with STREAM_LOCK:
        for sid, sess in list(STREAM_SESSIONS.items()):
            proc = sess.get("process")
            if not proc or proc.poll() is not None or (now - sess.get("started", now) > 7200):
                if proc and proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=1)
                    except Exception:
                        pass
                STREAM_SESSIONS.pop(sid, None)

@app.route("/stream/start")
def stream_start():
    raw_mag = request.args.get("magnet", "").strip()
    magnet = normalize_p2p_magnet(raw_mag)
    if not magnet.startswith("magnet:"):
        return jsonify({"error": "Magnet invalido"}), 400
    script_path = get_node_script_path()
    if not os.path.exists(script_path):
        return jsonify({"error": "Falta server.js"}), 500
    _cleanup_idle_node_streams()
    host_ip = request.host.split(":")[0] if request.host else "127.0.0.1"
    with STREAM_LOCK:
        for sid, sess in list(STREAM_SESSIONS.items()):
            if sess.get("magnet") == magnet and sess["process"].poll() is None:
                u = re.sub(r"^http://[^:/]+:", f"http://{host_ip}:", sess["file_url"])
                return jsonify({"session_id": sid, "url": u, "reused": True})
            try:
                sess["process"].kill()
                sess["process"].wait(timeout=1)
            except Exception:
                pass
            STREAM_SESSIONS.pop(sid, None)
    port = _find_free_port()
    sid = "st_%d" % int(time.time() * 1000)
    try:
        proc = subprocess.Popen(
            ["node", script_path, magnet, str(port), request.args.get("ep", "").strip()],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True, text=True, bufsize=1
        )
    except Exception as e:
        return jsonify({"error": "Node error: " + str(e)}), 500

    ready_box = []
    def _reader():
        try:
            for ln in iter(proc.stdout.readline, ""):
                ln = ln.strip()
                if ln.startswith("READY "):
                    ready_box.append(ln)
                    break
        except Exception:
            pass
    threading.Thread(target=_reader, daemon=True).start()

    file_url = ""
    deadline = time.time() + 75
    while time.time() < deadline:
        if ready_box:
            parts = ready_box[0].split(" ", 2)
            if len(parts) >= 3:
                file_url = "http://%s:%s%s" % (host_ip, parts[1].strip(), parts[2].strip())
            break
        if proc.poll() is not None:
            return jsonify({"error": "Streaming P2P termino"}), 500
        time.sleep(0.1)

    if not file_url:
        try:
            proc.kill()
            proc.wait(timeout=1)
        except Exception:
            pass
        return jsonify({"error": "Timeout buscando peers"}), 504
    with STREAM_LOCK:
        STREAM_SESSIONS[sid] = {"process": proc, "magnet": magnet, "started": time.time(), "file_url": file_url}
    def _pw(u_loc):
        try:
            with SESSION.get(u_loc, headers={"Range": "bytes=0-524287"}, stream=True, timeout=6) as r:
                for _ in r.iter_content(chunk_size=65536): break
        except Exception: pass
    threading.Thread(target=_pw, args=(file_url.replace(host_ip, "127.0.0.1"),), daemon=True).start()
    return jsonify({"session_id": sid, "url": file_url})


@app.route("/rd_stream")
def rd_stream():
    magnet = request.args.get("magnet", "").strip()
    hv = request.args.get("hash", "").lower().strip()
    if not magnet and not hv:
        return jsonify({"error": "Falta enlace magnet"}), 400
    
    # Asegurar magnet completo con trackers para que RD lo reconozca en caché al instante
    tm = magnet if magnet.startswith("magnet:?") else f"magnet:?xt=urn:btih:{hv}{TRACKERS}"
    m = re.search(r"urn:btih:([a-zA-Z0-9]{32,40})", tm, re.I)
    if not m:
        return jsonify({"error": "Magnet inválido"}), 400
    h = m.group(1).lower()
    f_idx = int(request.args.get("f_idx", -1))
    list_only = request.args.get("list") == "1"
    ep = request.args.get("ep", "").strip().lower()
    if not ep:
        em = re.search(r"(s\d+e\d+)", tm, re.I)
        if em: ep = em.group(1).lower()
    rk = f"{h}_f{f_idx}" if f_idx >= 0 else (f"{h}_{ep}" if ep else h)
    host_base = f"http://{request.host}" if request.host else "http://127.0.0.1:5000"

    if not list_only and rk in RD_STREAMS:
        return jsonify({"url": f"{host_base}/rd_proxy/{rk}.mkv", "direct_url": RD_STREAMS[rk]["url"]})

    headers = {"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"}

    # 1. Agregar magnet a Real-Debrid
    add_r = SESSION.post("https://api.real-debrid.com/rest/1.0/torrents/addMagnet", headers=headers, data={"magnet": tm}, timeout=10)
    if add_r.status_code in (401, 403):
        return jsonify({"error": "Token de Real-Debrid inválido o expirado. Revisa tu cuenta."}), 403
    if add_r.status_code not in (200, 201):
        return jsonify({"error": f"Error Real-Debrid al añadir ({add_r.status_code})"}), 500
    
    tid = add_r.json().get("id")
    if not tid:
        return jsonify({"error": "No se obtuvo ID del torrent en Real-Debrid"}), 500

    # 2. Esperar a que RD analice los archivos y seleccionarlos
    deadline = time.time() + 18
    selected = False
    fu = ""

    while time.time() < deadline:
        try:
            info_r = SESSION.get(f"https://api.real-debrid.com/rest/1.0/torrents/info/{tid}", headers=headers, timeout=8)
            if info_r.status_code == 200:
                info = info_r.json()
                st = info.get("status")
                
                # Seleccionar todos los archivos en cuanto esté listo
                if st == "waiting_files_selection" and not selected:
                    SESSION.post(f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{tid}", headers=headers, data={"files": "all"}, timeout=8)
                    selected = True

                links = info.get("links", [])
                if st == "downloaded" and links:
                    if list_only:
                        sel = [f for f in info.get("files", []) if f.get("selected")]
                        return jsonify({"files": [{"idx": i, "name": os.path.basename(f.get("path", f"Video {i+1}")), "size": f"{f.get('bytes',0)/(1024**2):.0f} MB"} for i, f in enumerate(sel[:40])]})
                    
                    chosen = _pick_rd_link(info, ep or tm, f_idx)
                    unres = SESSION.post("https://api.real-debrid.com/rest/1.0/unrestrict/link", headers=headers, data={"link": chosen}, timeout=10)
                    if unres.status_code == 200:
                        fu = unres.json().get("download", "")
                        break
                elif st in ("magnet_error", "error", "virus", "dead"):
                    return jsonify({"error": f"Real-Debrid reportó error en el torrent: {st}"}), 500
                elif st == "downloading" and not info.get("progress"):
                    time.sleep(0.8)
        except Exception:
            pass
        time.sleep(0.6)

    if not fu:
        return jsonify({"error": "Este archivo específico no está en caché instantáneo de Real-Debrid. Elige otra opción de la lista."}), 504

    if len(RD_STREAMS) > 100: RD_STREAMS.pop(next(iter(RD_STREAMS)), None)
    RD_STREAMS[rk] = {"url": fu, "started": time.time()}
    return jsonify({"url": f"{host_base}/rd_proxy/{rk}.mkv", "direct_url": fu})


@app.route("/rd_proxy/<path:filename>")
def rd_proxy(filename):
    low = filename.lower()
    if low.endswith((".srt", ".ass", ".vtt", ".ssa")):
        return "Subtitle no soportado", 404
    m = re.search(r"([a-z0-9]{32,40})", low)
    if not m:
        return "Hash invalido", 404
    h = m.group(1)
    base_k = low[:-4] if low.endswith(".mkv") else h
    e = RD_STREAMS.get(base_k) or RD_STREAMS.get(h)
    if not e:
        return "No encontrado", 404
    ru = e["url"]
    h_req = {"User-Agent": "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36", "Accept": "*/*"}
    rng = request.headers.get("Range")
    if rng: h_req["Range"] = rng
    try:
        r = SESSION.get(ru, headers=h_req, stream=True, timeout=30, allow_redirects=True)
    except Exception as ex:
        return "Error RD: " + str(ex), 500
    def gen():
        try:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk: yield chunk
        except Exception: pass
        finally:
            try: r.close()
            except Exception: pass
    hdrs = {"Content-Type": r.headers.get("Content-Type", "video/x-matroska"), "Accept-Ranges": "bytes"}
    if "Content-Length" in r.headers: hdrs["Content-Length"] = r.headers["Content-Length"]
    if "Content-Range" in r.headers: hdrs["Content-Range"] = r.headers["Content-Range"]
    return Response(gen(), status=r.status_code, headers=hdrs, direct_passthrough=True)

TV_FF_PROC = [None]
TV_AUD_PROC = [None]
TV_DIR_SUB_PROC = [None]
LIVE_VTT_LINES = ["WEBVTT\n\n"]
LIVE_PROBE = {"url": "", "duration": 0, "audios": 1, "tracks": [], "mkv_subs": [], "active_s": -1, "sub_ss": 0}

def _resolve_mkv_url(u):
    if not u: return ""
    if "/latam_stream/video.mp4?u=" in u:
        try:
            return urllib.parse.unquote(u.split("?u=", 1)[1].split("&")[0])
        except Exception:
            pass
    m = re.search(r"/rd_proxy/([a-z0-9_]+)\.mkv", u, re.I)
    if m:
        rk = m.group(1).lower()
        e = RD_STREAMS.get(rk) or RD_STREAMS.get(rk.split("_")[0])
        if e and e.get("url"): return e["url"]
    elif u.startswith("http://") and ":5000/" not in u:
        return re.sub(r"^http://[^:/]+:", "http://127.0.0.1:", u)
    return u

def _read_sub_pipe(fd_r):
    try:
        with os.fdopen(fd_r, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                LIVE_VTT_LINES.append(ln)
    except Exception:
        pass

def _parse_ffmpeg_stderr(proc, u, s_idx):
    buf = []
    parsed = False
    try:
        for line in iter(proc.stderr.readline, b""):
            if not parsed:
                txt = line.decode("utf-8", errors="replace")
                buf.append(txt)
                if "Output #0" in txt or "Stream mapping:" in txt or "Press [q]" in txt or len(buf) > 900:
                    parsed = True
                    info = "".join(buf)
                    dm = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info)
                    if dm:
                        LIVE_PROBE["duration"] = round(int(dm.group(1))*3600 + int(dm.group(2))*60 + float(dm.group(3)))
                    s_blocks = list(re.finditer(r"Stream #0:(\d+)(?:\[[^\]]+\])?(?:\(([^)]+)\))?: (Audio|Subtitle): ([^\r\n]+)", info))
                    tracks, mkv_subs, ai, si = [], [], 0, 0
                    for i, sm in enumerate(s_blocks):
                        lang = (sm.group(2) or "und").upper()
                        st_type, codec_line = sm.group(3), sm.group(4).lower()
                        b_end = s_blocks[i+1].start() if (i + 1) < len(s_blocks) else len(info)
                        tm = re.search(r"title\s*:\s*([^\r\n]+)", info[sm.end():b_end], re.I)
                        t_meta = tm.group(1).strip() if tm else ""
                        if st_type == "Audio":
                            tracks.append({"idx": ai, "lang": f"{t_meta[:14]} ({lang})" if t_meta else lang})
                            ai += 1
                        elif st_type == "Subtitle":
                            if not any(b in codec_line for b in ("pgs", "dvd_subtitle", "dvb_subtitle", "xsub")):
                                tl = (t_meta + " " + codec_line).lower()
                                is_forced = any(w in tl for w in ("forced", "forzado", "signs", "songs", "cartel"))
                                if "lat" in tl or lang in ("SPN", "SPL", "ES-419"):
                                    p = 3 if is_forced else 1
                                    fl, tag = "🇲🇽 ", (" (Carteles)" if is_forced else " (Completo)")
                                elif lang.startswith("SPA") or lang.startswith("ES") or any(w in tl for w in ("esp", "span", "cast")):
                                    p = 3 if is_forced else 2
                                    fl, tag = "🇪🇸 ", (" (Carteles)" if is_forced else "")
                                elif lang.startswith("ENG") or lang.startswith("EN") or "eng" in tl:
                                    p = 5 if is_forced else 4
                                    fl, tag = "🇬🇧 ", (" (Signs)" if is_forced else "")
                                else:
                                    p, fl, tag = 6, "💬 ", ""
                                base_lbl = t_meta[:20] if t_meta else f"{lang} #{si+1}"
                                mkv_subs.append({"idx": si, "lang": lang, "label": f"{fl}{base_lbl}{tag}", "prio": p})
                            si += 1
                    mkv_subs.sort(key=lambda x: (x["prio"], x["idx"]))
                    if tracks: LIVE_PROBE["tracks"] = tracks; LIVE_PROBE["audios"] = len(tracks)
                    if mkv_subs: LIVE_PROBE["mkv_subs"] = mkv_subs
                    LIVE_PROBE["url"] = u
                    if s_idx >= 0: LIVE_PROBE["active_s"] = s_idx
    except Exception:
        pass

@app.route("/tv_probe")
def tv_probe():
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u) if raw_u else LIVE_PROBE.get("url", "")
    if u and (LIVE_PROBE.get("url") != u or not LIVE_PROBE.get("tracks")):
        try:
            cmd = [
                "ffprobe", "-v", "quiet", "-user_agent", HEADERS["User-Agent"],
                "-analyzeduration", "2000000", "-probesize", "2000000",
                "-print_format", "json", "-show_format", "-show_streams", u
            ]
            pr = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
            if pr.returncode == 0 and pr.stdout:
                jd = json.loads(pr.stdout)
                dur = float((jd.get("format") or {}).get("duration") or 0)
                if dur > 0:
                    LIVE_PROBE["duration"] = round(dur)
                tracks = []
                mkv_subs = []
                ai = 0
                si = 0
                for st in (jd.get("streams") or []):
                    ctype = st.get("codec_type")
                    tags = st.get("tags") or {}
                    lang = (tags.get("language") or tags.get("LANGUAGE") or "und").upper()
                    title_m = (tags.get("title") or tags.get("TITLE") or "").strip()
                    codec_n = (st.get("codec_name") or "").upper()
                    if ctype == "audio":
                        lbl = f"{lang}"
                        if title_m:
                            lbl = f"{title_m[:12]} ({lang})"
                        elif codec_n:
                            lbl = f"{lang} · {codec_n}"
                        tracks.append({"idx": ai, "lang": lbl})
                        ai += 1
                    elif ctype == "subtitle":
                        if codec_n.lower() not in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"):
                            mkv_subs.append({"idx": si, "lang": lang, "label": f"{title_m[:18] or lang} #{si+1}", "prio": 1 if "SPA" in lang or "ES" in lang else 3})
                        si += 1
                if tracks:
                    LIVE_PROBE["tracks"] = tracks
                    LIVE_PROBE["audios"] = len(tracks)
                if mkv_subs:
                    LIVE_PROBE["mkv_subs"] = mkv_subs
                LIVE_PROBE["url"] = u
        except Exception as e:
            print("[ffprobe warn]", e)
    return jsonify(LIVE_PROBE)

@app.route("/tv_live_state")
def tv_live_state():
    return jsonify({
        "duration": LIVE_PROBE.get("duration", 0),
        "audios": LIVE_PROBE.get("audios", 1),
        "tracks": LIVE_PROBE.get("tracks", []),
        "mkv_subs": LIVE_PROBE.get("mkv_subs", []),
        "active_s": LIVE_PROBE.get("active_s", -1),
        "sub_ss": LIVE_PROBE.get("sub_ss", 0),
        "vtt": "".join(LIVE_VTT_LINES) if len(LIVE_VTT_LINES) > 1 else ""
    })

@app.route("/tv_direct_sub")
def tv_direct_sub():
    u = _resolve_mkv_url(request.args.get("u", "").strip())
    if ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u:
        return jsonify({"ok": True, "skipped_p2p": True})
    s_idx = int(request.args.get("s", 0))
    ss = float(request.args.get("ss", 0))
    if not u: return jsonify({"ok": False})
    if TV_DIR_SUB_PROC[0] and TV_DIR_SUB_PROC[0].poll() is None:
        try: TV_DIR_SUB_PROC[0].kill(); TV_DIR_SUB_PROC[0].wait(timeout=1)
        except Exception: pass
    LIVE_VTT_LINES.clear()
    LIVE_VTT_LINES.append("WEBVTT\n\n")
    LIVE_PROBE["active_s"] = s_idx
    LIVE_PROBE["sub_ss"] = ss
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "info", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4", "-analyzeduration", "4M", "-probesize", "5M"]
    if ss > 0: cmd += ["-noaccurate_seek", "-ss", f"{ss:.2f}"]
    cmd += ["-i", u]
    if s_idx >= 0:
        sub_r, sub_w = os.pipe()
        cmd += ["-vn", "-an", "-map", f"0:s:{s_idx}", "-c:s", "webvtt", "-avoid_negative_ts", "disabled", "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}"]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, pass_fds=(sub_w,))
        os.close(sub_w)
        threading.Thread(target=_read_sub_pipe, args=(sub_r,), daemon=True).start()
    else:
        cmd += ["-vn", "-an", "-f", "null", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    TV_DIR_SUB_PROC[0] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx), daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/kop/log", methods=["POST"])
def api_kop_log():
    return jsonify({"ok": True})

@app.route("/tv_audio")
def tv_audio():
    u = _resolve_mkv_url(request.args.get("u", "").strip())
    a_idx = int(request.args.get("a", 0))
    ss = float(request.args.get("ss", 0))
    if not u: return "Falta URL", 400
    if TV_AUD_PROC[0] and TV_AUD_PROC[0].poll() is None:
        try: TV_AUD_PROC[0].kill(); TV_AUD_PROC[0].wait(timeout=1)
        except Exception: pass
    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-user_agent", HEADERS["User-Agent"]]
    if is_local_p2p and ss <= 0:
        cmd += ["-seekable", "0"]
    else:
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4"]
    cmd += ["-analyzeduration", "1000000", "-probesize", "1500000", "-fflags", "+genpts+discardcorrupt+nobuffer"]
    if ss > 0: cmd += ["-noaccurate_seek", "-ss", f"{ss:.3f}"]
    cmd += ["-i", u, "-vn", "-map", f"0:a:{a_idx}?", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-af", "volume=1.6", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
        TV_AUD_PROC[0] = proc
        first_chunk = proc.stdout.read(4096)
    except Exception as ex:
        return "Err: " + str(ex), 500
    def gen():
        try:
            if first_chunk: yield first_chunk
            while True:
                c = proc.stdout.read(65536)
                if not c: break
                yield c
        finally:
            try: proc.kill(); proc.wait(timeout=1)
            except Exception: pass
    return Response(gen(), mimetype="audio/mp4", headers={"Cache-Control": "no-store", "Accept-Ranges": "none"}, direct_passthrough=True)

@app.route("/tv_remux")
def tv_remux():
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u)
    a_idx = int(request.args.get("a", 0))
    s_idx = int(request.args.get("s", -1))
    ss = float(request.args.get("ss", 0))
    if not u: return "Falta URL", 400
    if TV_FF_PROC[0] and TV_FF_PROC[0].poll() is None:
        try: TV_FF_PROC[0].kill(); TV_FF_PROC[0].wait(timeout=1)
        except Exception: pass
    if LIVE_PROBE.get("url") != u:
        LIVE_VTT_LINES.clear()
        LIVE_VTT_LINES.append("WEBVTT\n\n")
        LIVE_PROBE.update({"url": u, "duration": 0, "audios": 1, "tracks": [], "mkv_subs": [], "active_s": s_idx, "sub_ss": ss})
    elif s_idx >= 0:
        LIVE_VTT_LINES.clear()
        LIVE_VTT_LINES.append("WEBVTT\n\n")
        LIVE_PROBE["active_s"] = s_idx
        LIVE_PROBE["sub_ss"] = ss

    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    base = ["ffmpeg", "-hide_banner", "-loglevel", "info", "-user_agent", HEADERS["User-Agent"]]
    if is_local_p2p and ss <= 0:
        base += ["-seekable", "0"]
    else:
        base += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4"]
    base += ["-analyzeduration", "500000", "-probesize", "800000", "-fflags", ("+genpts+discardcorrupt+nobuffer" if ss > 0 else "+discardcorrupt+nobuffer")]
    if ss > 0: base += ["-noaccurate_seek", "-ss", f"{ss:.2f}"]
    base += ["-i", u]
    va = ["-map", "0:V:0", "-map", f"0:a:{a_idx}?", "-c:v", "copy", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-af", "volume=1.6", "-avoid_negative_ts", "make_zero", "-max_muxing_queue_size", "4096", "-flush_packets", "1", "-flags", "low_delay", "-threads", "2", "-f", "matroska", "-flush_packets", "1", "pipe:1"]

    proc = None
    if s_idx >= 0:
        sub_r, sub_w = os.pipe()
        sub = ["-map", f"0:s:{s_idx}?", "-c:s", "webvtt", "-avoid_negative_ts", "disabled", "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}"]
        proc = subprocess.Popen(base + va + sub, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(sub_w,), bufsize=65536)
        os.close(sub_w)
        threading.Thread(target=_read_sub_pipe, args=(sub_r,), daemon=True).start()
    else:
        proc = subprocess.Popen(base + va, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=65536)

    TV_FF_PROC[0] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx), daemon=True).start()
    first_chunk = proc.stdout.read(4096)
    out_mime = "video/x-matroska"

    # Si MP4 falla (por ejemplo video HEVC sin hvc1 o XviD), reintentar con contenedor Matroska universal
    if not first_chunk:
        try: proc.kill(); proc.wait(timeout=1)
        except Exception: pass
        LIVE_PROBE["active_s"] = -1
        va_mkv = ["-map", "0:V:0", "-map", f"0:a:{a_idx}?", "-c:v", "copy", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-f", "matroska", "-flush_packets", "1", "pipe:1"]
        proc = subprocess.Popen(base + va_mkv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=65536)
        TV_FF_PROC[0] = proc
        threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, -1), daemon=True).start()
        first_chunk = proc.stdout.read(4096)
        out_mime = "video/x-matroska"

    def gen():
        try:
            if first_chunk: yield first_chunk
            while True:
                c = proc.stdout.read(65536)
                if not c: break
                yield c
        finally:
            try: proc.kill(); proc.wait(timeout=1)
            except Exception: pass
    return Response(gen(), mimetype=out_mime, headers={"Cache-Control": "no-store"}, direct_passthrough=True)

@app.route("/kop_player_pro.js")
def serve_kop_player_pro_js():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_player_pro.js")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            return Response(f.read(), mimetype="application/javascript", headers={"Cache-Control": "no-store", "Accept-Ranges": "none"})
    return Response("", mimetype="application/javascript")

@app.route("/raw/app.py")
def raw_app_py():
    with open(__file__, "rb") as f:
        data = f.read()
    return Response(
        data,
        mimetype="application/octet-stream",
        headers={
            "Content-Disposition": 'attachment; filename="app.py"',
            "Content-Length": str(len(data)),
            "Cache-Control": "no-store"
        }
    )

@app.route("/raw/server.js")
def raw_server_js():
    s_path = get_node_script_path()
    if os.path.exists(s_path):
        with open(s_path, "r", encoding="utf-8") as f:
            return Response(f.read(), mimetype="text/plain; charset=utf-8")
    return "Not found", 404


@app.route('/kop_series.css')
def kop_series_css():
    css = '''
    #series-explorer { margin: 20px 0; }
    .carousel-container { display: flex; overflow-x: auto; gap: 12px; padding-bottom: 10px; scrollbar-width: none; }
    .carousel-container::-webkit-scrollbar { display: none; }
    .season-card { background: #111827; border: 1px solid #1f2937; border-radius: 8px; min-width: 105px; max-width: 105px; flex-shrink: 0; cursor: pointer; overflow: hidden; transition: 0.2s; }
    .season-card.active { border-color: #ff2a4b; }
    .season-card img { width: 100%; height: 145px; object-fit: cover; }
    .season-title { color: white; font-size: 13px; font-weight: bold; padding: 8px; text-align: center; }
    .episode-card { background: #111827; border: 1px solid #1f2937; border-radius: 8px; min-width: 230px; max-width: 230px; flex-shrink: 0; cursor: pointer; overflow: hidden; position: relative; transition: 0.2s; }
    .episode-card img { width: 100%; height: 125px; object-fit: cover; background: #070a13; }
    .ep-badge { position: absolute; top: 8px; left: 8px; background: rgba(0,0,0,0.8); color: white; font-size: 12px; font-weight: bold; padding: 3px 6px; border-radius: 4px; border: 1px solid #374151; }
    .ep-info { padding: 10px; }
    .ep-title { color: white; font-size: 14px; font-weight: bold; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-bottom: 4px; }
    .ep-desc { color: #9ca3af; font-size: 11px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
    '''
    return css, 200, {'Content-Type': 'text/css'}

@app.route('/kop_series.js')
def kop_series_js():
    js = r"""
    document.addEventListener("DOMContentLoaded", () => {
        const exp = document.getElementById('series-explorer');
        const q = new URLSearchParams(window.location.search).get('q') || '';
        if (!exp || !q) return;
        const mType = exp.getAttribute('data-media-type') || 'movie';
        const tId = exp.getAttribute('data-tmdb-id') || '';
        const iId = exp.getAttribute('data-imdb-id') || '';
        const sTitle = (exp.getAttribute('data-series-title') || q).replace(/S\d+E\d+/i, '').trim();
        if (mType === 'movie' && !/S\d+E\d+/i.test(q)) { exp.style.display = 'none'; return; }

        fetch(`/api/kop/tv_seasons?tmdb_id=${encodeURIComponent(tId)}&imdb_id=${encodeURIComponent(iId)}&q=${encodeURIComponent(sTitle)}`)
        .then(r => r.json()).then(d => {
            if (!d || !d.seasons || !d.seasons.length) return;
            exp.style.display = 'block';
            const sc = document.getElementById('seasons-carousel');
            sc.innerHTML = '';
            let first = null;
            const cName = (d.series_name || sTitle).replace(/S\d+E\d+/i, '').trim();
            const useTid = d.tmdb_id || tId, useIid = d.imdb_id || iId;
            d.seasons.forEach(s => {
                const card = document.createElement('div');
                card.className = 'season-card'; card.dataset.s = s.season;
                card.innerHTML = `<img src="${s.poster || 'https://placehold.co/200x300/14100a/fde68a?text=Temp+'+s.season}"><div class="season-title">Temp ${s.season} (${s.episode_count})</div>`;
                card.onclick = () => {
                    document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
                    card.classList.add('active');
                    loadEps(useTid, useIid, s.season, cName);
                };
                sc.appendChild(card);
                if (!first) first = card;
            });
            const lastS = localStorage.getItem("kop_last_s_" + (useIid || useTid));
            const target = (lastS && document.querySelector(`.season-card[data-s="${lastS}"]`)) || first;
            if (target) target.click();
        }).catch(() => {});

        function loadEps(tid, iid, sNum, sName) {
            const ec = document.getElementById('episodes-carousel'), et = document.getElementById('episodes-title');
            if (!ec || !et) return;
            et.style.display = 'block'; et.innerText = `Temporada ${sNum} — Cargando...`; ec.innerHTML = '';
            fetch(`/api/kop/tv_episodes?tmdb_id=${encodeURIComponent(tid)}&imdb_id=${encodeURIComponent(iid)}&season=${sNum}`)
            .then(r => r.json()).then(d => {
                const eps = (d && d.episodes) || [];
                et.innerText = `Temporada ${sNum} (${eps.length} capítulos)`;
                eps.forEach(ep => {
                    const card = document.createElement('div');
                    card.className = 'episode-card';
                    const epCode = `S${String(sNum).padStart(2,'0')}E${String(ep.episode).padStart(2,'0')}`;
                    const wKey = sName.toLowerCase() + '_' + epCode;
                    const isW = (JSON.parse(localStorage.getItem('kop_watched_eps')||'[]')).includes(wKey);
                    const th = ep.thumbnail || `https://placehold.co/230x125/14100a/fde68a?text=${epCode}`;
                    card.innerHTML = `<div style="position:relative"><img src="${th}" loading="lazy"><div class="ep-badge">${epCode}${isW ? " <span style='color:#fbbf24'>✓ Visto</span>" : ""}</div></div><div class="ep-info"><div class="ep-title">${ep.title || 'Episodio '+ep.episode}</div><div class="ep-desc">${ep.overview || ''}</div></div>`;
                    card.onclick = () => {
                        document.querySelectorAll(".episode-card").forEach(c => c.style.borderColor = "#1f2937");
                        card.style.borderColor = "#fbbf24";
                        try {
                            localStorage.setItem("kop_last_s_" + (iid || tid), sNum);
                            let wl = JSON.parse(localStorage.getItem("kop_watched_eps")||"[]");
                            if (!wl.includes(wKey)) { wl.push(wKey); localStorage.setItem("kop_watched_eps", JSON.stringify(wl.slice(-400))); }
                            const bd = card.querySelector(".ep-badge");
                            if (bd && !bd.innerHTML.includes("Visto")) bd.innerHTML += " <span style='color:#fbbf24'>✓ Visto</span>";
                        } catch(e){}
                        if (window.kopSaveContinue) window.kopSaveContinue(epCode);
                        const tUrl = `/?q=${encodeURIComponent(sName + " " + epCode)}&type=tv${tid ? ('&tmdb_id=' + tid) : ''}`;
                        history.replaceState(null, "", tUrl);
                        const dSec = document.getElementById("section-dmm"); if (dSec) dSec.style.opacity = "0.4";
                        fetch(tUrl).then(r => r.text()).then(html => {
                            const doc = new DOMParser().parseFromString(html, "text/html");
                            [".tabs-nav", "#section-dmm", "#section-direct", "#section-nyaa"].forEach(sel => {
                                const a = document.querySelector(sel), b = doc.querySelector(sel);
                                if (a && b) a.innerHTML = b.innerHTML;
                            });
                            if (dSec) dSec.style.opacity = "1";
                            if (window.initPlayBtns) window.initPlayBtns();
                            const dCnt = parseInt(document.querySelector("#tab-btn-dmm .tab-count")?.textContent||"0");
                            const dirCnt = parseInt(document.getElementById("direct-tab-count")?.textContent||"0");
                            if (dCnt > 0) switchSectionTab("dmm"); else if (dirCnt > 0) switchSectionTab("direct"); else switchSectionTab("nyaa");
                        }).catch(() => location.href = tUrl);
                    };
                    ec.appendChild(card);
                });
            });
        }
    });
    """
    return js, 200, {'Content-Type': 'application/javascript'}

if __name__ == '__main__':
    print("\nServidor activo en http://localhost:5000")
    app.run(host='0.0.0.0', port=5000, threaded=True)
