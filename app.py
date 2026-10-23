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
REAL_DEBRID_API_KEY = os.environ.get("REAL_DEBRID_API_KEY", "ADXLYJ2XLR5ZHLTYC2PBYSXKZS5FOYS7BN53YYDOJHQXTX5U347Q")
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

def sanitize_magnet(mag_or_hash, title=""):
    if not mag_or_hash:
        return ""
    text = str(mag_or_hash).strip()
    if text.startswith("magnet:?"):
        if "&tr=" not in text:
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
ERROR_BLOCKED_HTML = """<!DOCTYPE html>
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
  var oldBlueBgRegex = /#131b2e|#0f172a|#1e293b|#162032|#1a2333|#111827|#1e1b4b|#312e81|rgb\\(\\s*(19,\s*27,\s*46|15,\s*23,\s*42|30,\s*41,\s*59|17,\s*24,\s*39|22,\s*32,\s*50|30,\s*27,\s*75)/i;
  var oldPurpleBtnRegex = /#6d28d9|#7c3aed|#8b5cf6|#9333ea|#4f46e5|#6366f1|#3b82f6|#2563eb|rgb\\(\\s*(109,\s*40,\s*217|124,\s*58,\s*237|139,\s*92,\s*246|99,\s*102,\s*241|59,\s*130,\s*246|37,\s*99,\s*235)/i;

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
      if (el.classList.contains('container') || el === document.body) return;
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

def filter_clean_results(items, max_to_check=15):
    if not items or not REAL_DEBRID_API_KEY:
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

    if uncached:
        DMCA_EXECUTOR.submit(_background_dmca_check, list(uncached))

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
    meta = {'found':False,'tmdb_id':'','title_latino':q_lower,'title_orig':q_lower,'year':'','overview':'','poster_url':'','imdb_id':'','media_type':'movie','person_id':None,'trailer_key':'','alt_type':'','alt_id':'','alt_title':''}
    try:
        q_clean = re.sub(r"\bs\d+e\d+\b", "", q_lower, flags=re.I).strip() or q_lower
        has_ep = bool(re.search(r"\b(s\d+e\d+|temporada|season|episodio|capitulo|anime)\b", q_lower, re.I))
        qs = re.sub(r"\b(anime|serie|pelicula|película)\b", "", q_clean, flags=re.I).strip() or q_clean
        item, alt_item = None, None
        if force_id and force_type in ('movie', 'tv'):
            r_id = SESSION.get(f"https://api.themoviedb.org/3/{force_type}/{force_id}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=4)
            if r_id.status_code == 200:
                item = r_id.json(); item['media_type'] = force_type
        resp = SESSION.get(f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(qs)}", headers=HEADERS, timeout=4)
        res_list = [r for r in (resp.json().get('results', []) if resp.status_code == 200 else []) if r.get('media_type') in ('movie', 'tv', 'person')]
        if not item and res_list:
            if force_type in ('movie', 'tv'):
                t_m = [r for r in res_list if r.get('media_type') == force_type]
                item = t_m[0] if t_m else res_list[0]
            elif has_ep:
                tvs = [r for r in res_list if r.get('media_type') == 'tv']
                item = tvs[0] if tvs else res_list[0]
            else:
                first = res_list[0]
                if first.get('media_type') == 'movie':
                    for c in res_list[1:6]:
                        if c.get('media_type') == 'tv':
                            nms = [(c.get('name') or '').lower().strip(), (c.get('original_name') or '').lower().strip()]
                            if qs in nms and ((16 in (c.get('genre_ids') or [])) or (c.get('vote_average') or 0) >= 7.8) and (c.get('vote_average') or 0) > (first.get('vote_average') or 0):
                                item, alt_item = c, first; break
                if not item: item = first
        if item:
            ct = item.get('media_type', 'movie')
            if not alt_item and ct in ('movie', 'tv'):
                ot = 'tv' if ct == 'movie' else 'movie'
                for c in res_list[:6]:
                    if c.get('media_type') == ot and c.get('id') != item.get('id'): alt_item = c; break
            if alt_item:
                meta['alt_type'] = alt_item.get('media_type', '')
                meta['alt_id'] = str(alt_item.get('id', ''))
                meta['alt_title'] = (alt_item.get('title') or alt_item.get('name') or '') + (f" ({(alt_item.get('release_date') or alt_item.get('first_air_date') or '')[:4]})" if (alt_item.get('release_date') or alt_item.get('first_air_date')) else "")
            meta['found'] = True; meta['media_type'] = ct; tid = item.get('id'); meta['tmdb_id'] = str(tid or '')
            if ct == 'person':
                meta['person_id'] = tid; meta['title_latino'] = meta['title_orig'] = item.get('name') or q_lower
                meta['poster_url'] = f"https://image.tmdb.org/t/p/w500{item['profile_path']}" if item.get('profile_path') else ''; return meta
            meta['title_latino'] = item.get('title') or item.get('name') or q_lower
            meta['title_orig'] = item.get('original_title') or item.get('original_name') or q_lower
            dt = item.get('release_date') or item.get('first_air_date') or ''
            meta['year'] = dt[:4] if dt else ''; meta['overview'] = item.get('overview', '')
            meta['poster_url'] = f"https://image.tmdb.org/t/p/w500{item['poster_path']}" if item.get('poster_path') else ''
            if tid:
                dr = SESSION.get(f"https://api.themoviedb.org/3/{ct}/{tid}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=credits,external_ids,videos,translations&include_video_language=es,en,null", headers=HEADERS, timeout=4.5)
                if dr.status_code == 200:
                    dj = dr.json()
                    if not meta['overview'] and dj.get('overview'): meta['overview'] = dj.get('overview')
                    meta["imdb_id"] = dj.get("imdb_id") or dj.get("external_ids", {}).get("imdb_id", "")
                    if not re.search(r"[a-zA-Z]{2,}", meta.get("title_orig", "")):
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

def search_debrid_media_manager(imdb_id, title_orig="", media_type='movie', season=None, episode=None):
    results = []
    if not imdb_id:
        return results
    try:
        chal_resp = SESSION.get("https://debridmediamanager.com/api/challenge", headers=HEADERS, timeout=6)
        if chal_resp.status_code != 200:
            return results
        chal = chal_resp.json()
        token = chal.get("token")
        chash = chal.get("hash")
        if not token or not chash:
            return results

        if media_type == 'tv':
            d_resp = None
            data = {}
            for media_endpoint in ('tv', 'series'):
                try:
                    dmm_url = f"https://debridmediamanager.com/api/torrents/{media_endpoint}?imdbId={imdb_id}&dmmProblemKey={token}&solution={chash}"
                    candidate = SESSION.get(dmm_url, headers=HEADERS, timeout=7)
                    if candidate.status_code == 200:
                        candidate_data = candidate.json()
                        candidate_torrents = candidate_data.get('results', [])
                        if isinstance(candidate_torrents, list) and candidate_torrents:
                            d_resp = candidate
                            data = candidate_data
                            break
                except Exception:
                    continue
            if d_resp is None:
                return results
        else:
            dmm_url = f"https://debridmediamanager.com/api/torrents/movie?imdbId={imdb_id}&dmmProblemKey={token}&solution={chash}"
            d_resp = SESSION.get(dmm_url, headers=HEADERS, timeout=7)
            if d_resp.status_code != 200:
                return results
            data = d_resp.json()

        torrents = data.get("results", [])
        if not isinstance(torrents, list) or not torrents:
            return results

        t1080 = [t for t in torrents if t.get("hash")]
        if not t1080:
            return results
        t1080.sort(key=lambda x: (0 if "1080" in x.get("title", "").lower() else 1, -(x.get("fileSize") or 0)))

        hashes = [t["hash"].lower() for t in t1080][:100]
        avail_resp = SESSION.post(
            "https://debridmediamanager.com/api/availability/check",
            headers={**HEADERS, "Content-Type": "application/json"},
            json={"dmmProblemKey": token, "solution": chash, "imdbId": imdb_id, "hashes": hashes},
            timeout=7
        )
        avail_set = set()
        if avail_resp.status_code == 200:
            for item in avail_resp.json().get("available", []):
                if item.get("hash"):
                    avail_set.add(item["hash"].lower())

        for idx_t, t in enumerate(t1080):
            h = t["hash"].lower()
            is_inst = (h in avail_set) if avail_set else (idx_t < 30)
            if avail_set and not is_inst and idx_t >= 25:
                continue

            name = t.get("title") or title_orig
            nl = name.lower()

            is_multi = False
            is_latino = False
            priority = 4

            multi_kws = ["multi", "dual", "multi-audio", "multisubs", "multi-subs", "mvo", "dublado"]
            latino_kws = ["latino", "lat", "audio latino", "latin"]
            castellano_kws = ["castellano", "spanish", "cast", "español", "spa"]

            has_multi = any(k in nl for k in multi_kws)
            has_latino = any(re.search(rf"(^|[^a-z0-9])({re.escape(k)})([^a-z0-9]|$)", nl) for k in latino_kws)
            has_cast = any(re.search(rf"(^|[^a-z0-9])({re.escape(k)})([^a-z0-9]|$)", nl) for k in castellano_kws)

            if has_multi and has_latino:
                audio = "Multi (Latino)"
                is_multi = True
                is_latino = True
                priority = 1
            elif has_multi:
                audio = "Multi (Dual)"
                is_multi = True
                priority = 1
            elif has_latino:
                audio = "Latino"
                is_latino = True
                priority = 2
            elif has_cast:
                audio = "Castellano"
                priority = 3
            else:
                audio = "Original / VOSE"
                priority = 4

            sz_mb = t.get("fileSize") or 0
            sz_str = f"{sz_mb/1024:.2f} GB" if sz_mb >= 1024 else f"{sz_mb:.0f} MB"
            mag = f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(name)}{TRACKERS}"

            results.append({
                "title": name,
                "detail_url": mag,
                "hash": h,
                "size": sz_str,
                "seeds": "Instant RD",
                "source": "Debrid Media Manager",
                "quality": ("1080p" if "1080" in nl else ("4K" if "2160" in nl or "4k" in nl else ("720p" if "720" in nl else "1080p"))),
                "audio": audio,
                "is_multi": is_multi,
                "is_latino": is_latino,
                "instant_rd": is_inst,
                "priority": priority
            })

        if media_type == 'tv' and season is not None:
            s_i = int(season)
            e_i = int(episode) if episode is not None else None
            filtered_tv = []
            for r_item in results:
                tl = r_item['title'].lower()
                if e_i is not None and re.search(rf'(?:s0*{s_i}[.\s_-]*e0*{e_i}\b|\b0*{s_i}x0*{e_i}\b)', tl):
                    r_item['match_tier'] = 0
                    filtered_tv.append(r_item)
                elif re.search(rf'(?:\bs0*{s_i}\b|\bseason\s*0*{s_i}\b|\btemporada\s*0*{s_i}\b)', tl) and not re.search(r'e\d{1,3}\b', tl):
                    r_item['match_tier'] = 1
                    filtered_tv.append(r_item)
                elif not re.search(r'\b(?:s\d{1,2}|season\s*\d{1,2})\b', tl):
                    r_item['match_tier'] = 2
                    filtered_tv.append(r_item)
            if filtered_tv:
                results = filtered_tv
        results.sort(key=lambda x: (x.get("match_tier", 0), x.get("priority", 4)))
    except Exception as e:
        print(f"[DMM Error] {e}")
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

    q_words = [w for w in re.findall(r'[a-z0-9]{2,}', search_title.lower()) if w not in ('the', 'season', 'part')]
    compact_title = re.sub(r'[^a-z0-9]+', '', search_title.lower())

    raw_items = []
    if req_s is not None and req_e is not None:
        ep_query = f"{search_title} {req_e:02d}" if req_s == 1 else f"{search_title} {req_s} {req_e:02d}"
        raw_items.extend(_nyaa_fetch_rss(ep_query))
        if len(raw_items) < 20:
            raw_items.extend(_nyaa_fetch_rss(search_title))
    else:
        raw_items.extend(_nyaa_fetch_rss(search_title))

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

            if q_words:
                if sum(1 for w in q_words if w in nl) < max(1, (len(q_words) + 1) // 2) and (len(compact_title) < 4 or compact_title not in nl_compact):
                    continue

            seen_hashes.add(h)

            is_batch = any(k in nl for k in ('batch', 'complete', 'completa', 'collection', '01-12', '01-13', '01-24', '01-25', '001-'))

            match_tier = 1
            if req_s is not None and req_e is not None:
                if req_s == 1:
                    other_season = bool(re.search(r'\b(s0*[2-9]|season\s*[2-9]|[2-9](?:nd|rd|th)\s+season)\b', nl))
                else:
                    other_season = not bool(re.search(rf'\b(s0*{req_s}|season\s*0*{req_s}|{req_s}(?:nd|rd|th)\s+season)\b', nl))

                has_ep = bool(re.search(rf'(?:s0*{req_s}[.\s_-]*e0*{req_e}\b|-\s*0*{req_e}\b|\bep(?:isode)?\s*0*{req_e}\b|\[\s*0*{req_e}\s*\]|\b0*{req_e}\s*\[)', nl))

                if not other_season and has_ep and not is_batch:
                    match_tier = 0
                elif not other_season and is_batch:
                    match_tier = 1
                elif not other_season:
                    match_tier = 2
                else:
                    match_tier = 3
            else:
                match_tier = 0 if is_batch else 1

            sz_m = re.search(r'<nyaa:size>(.*?)</nyaa:size>', item)
            sz_str = sz_m.group(1) if sz_m else 'N/D'
            sd_m = re.search(r'<nyaa:seeders>(.*?)</nyaa:seeders>', item)
            seeds = sd_m.group(1).strip() if sd_m else '0'
            try:
                seeds_int = int(seeds)
            except Exception:
                seeds_int = 0

            multi_kws = ["multi", "dual", "multisub", "multiple sub", "multi-sub", "multi-audio", "dublado", "latino", "castellano", "spanish", "español", "spa", "esp"]
            multi_groups = ["erai-raws", "toonshub", "varyg", "dkb"]
            cjk_only = bool(re.search(r'(\[cht\]|\[chs\]|\[baha\]|\[big5\]|\[gb\]|\braw\b)', nl))

            if any(k in nl for k in multi_kws) or any(g in nl for g in multi_groups):
                is_multi = True
                priority = 1
                if "dual" in nl or "multi-audio" in nl:
                    audio = "Dual Audio / Multi"
                elif any(w in nl for w in ("latino", "castellano", "spanish", "español", "spa", "esp")):
                    audio = "Español / Multi-Subs"
                else:
                    audio = "Multi (Audio/Subs)"
            elif not cjk_only:
                is_multi = False
                priority = 2
                audio = "Japonés / Subs EN"
            else:
                is_multi = False
                priority = 3
                audio = "Japonés / Otros Subs"

            if is_batch:
                audio = f"📦 Pack · {audio}"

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
    try:
        _kop_log_event("nyaa_ok", {"q": raw_q, "title_used": search_title, "count": len(results)})
    except Exception:
        pass
    return results[:60]

def search_thepiratebay(query, media_type='movie'):
    results = []
    try:
        category = '205' if media_type == 'tv' else '200'
        url = f"https://apibay.org/q.php?q={urllib.parse.quote(query)}&cat={category}"
        resp = scraper.get(url, headers=HEADERS, timeout=6)
        if resp.status_code == 200 and resp.text.strip() != 'no results':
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
                for mv in movies[:4]:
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
.wp-modal{display:none;position:fixed;inset:0;background:rgba(4,7,15,0.98);z-index:10500;flex-direction:column;justify-content:space-between;backdrop-filter:blur(10px);}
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
  var oldBlueBgRegex = /#131b2e|#0f172a|#1e293b|#162032|#1a2333|#111827|#1e1b4b|#312e81|rgb\\(\\s*(19,\s*27,\s*46|15,\s*23,\s*42|30,\s*41,\s*59|17,\s*24,\s*39|22,\s*32,\s*50|30,\s*27,\s*75)/i;
  var oldPurpleBtnRegex = /#6d28d9|#7c3aed|#8b5cf6|#9333ea|#4f46e5|#6366f1|#3b82f6|#2563eb|rgb\\(\\s*(109,\s*40,\s*217|124,\s*58,\s*237|139,\s*92,\s*246|99,\s*102,\s*241|59,\s*130,\s*246|37,\s*99,\s*235)/i;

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
      if (el.classList.contains('container') || el === document.body) return;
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
    if (mag.indexOf('&tr=') < 0) {
      mag += '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce&tr=udp%3A%2F%2Fopen.demonii.com%3A1337%2Fannounce';
    }
    let title = 'Enlace Magnet Directo';
    try {
      const qStr = mag.split('?')[1] || '';
      const dn = new URLSearchParams(qStr).get('dn');
      if (dn) title = decodeURIComponent(dn.replace(/[+]/g, ' '));
    } catch(err) {}
    openStreamMenu(mag, title, true, true);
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
  document.getElementById('search-form').submit();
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

    if (scrollBottom >= scrollHeight - 1200) {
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
    rootMargin: '1200px 0px 1200px 0px',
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
      window.kopTargetType = card.dataset.type || ''; window.kopTargetId = card.dataset.id || ''; executeKopSearch(title);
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
    window.kopTargetType = card.dataset.type || ''; window.kopTargetId = card.dataset.id || ''; executeKopSearch(title);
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
    openKopModal();
  }
});
</script>


    
    




<link rel="stylesheet" href="/kop_series.css?v=1791929064">
</head><body>
<div id="toast"></div>
<!-- === KOP NETFLIX INTRO START === -->
<style>
#kop-nf-intro {
  position: fixed; inset: 0; z-index: 999999; background: #040302 !important; opacity: 1;
  display: none; align-items: center; justify-content: center;
  overflow: hidden; perspective: 900px; user-select: none;
}
#kop-nf-intro::before {
  content: ""; position: absolute; inset: -20%;
  background: radial-gradient(circle, rgba(180,83,9,0.28) 0%, transparent 68%);
  animation: kBg 3.6s ease-out forwards;
}
.knf-stage {
  position: relative; display: flex; flex-direction: column;
  align-items: center; transform-style: preserve-3d;
  animation: kCam 3.6s cubic-bezier(0.7,0,0.2,1) forwards;
}
.knf-logo {
  font-family: 'Cinzel Decorative', serif; font-weight: 900;
  font-size: clamp(2.8rem, 12vw, 6rem); letter-spacing: 0.14em;
  color: transparent; white-space: nowrap;
  background: linear-gradient(180deg, #fffbeb 0%, #fde68a 30%, #f59e0b 68%, #92400e 100%);
  -webkit-background-clip: text; background-clip: text;
  filter: drop-shadow(0 0 25px rgba(245,158,11,0.6));
  animation: kLogo 3.6s cubic-bezier(0.22,1,0.36,1) forwards;
}
.knf-sub {
  font-family: 'Plus Jakarta Sans', sans-serif; font-weight: 800;
  font-size: clamp(0.85rem, 3vw, 1.3rem); letter-spacing: 0.65em;
  color: #fde68a; margin: 8px -0.65em 0 0;
  text-shadow: 0 0 16px rgba(251,191,36,0.8);
  animation: kSub 3.6s ease-out forwards;
}
.knf-flare {
  position: absolute; top: 50%; left: 50%; width: 140vw; height: 3px;
  background: linear-gradient(90deg, transparent, #f59e0b, #fffbeb, #f59e0b, transparent);
  box-shadow: 0 0 25px 4px rgba(251,191,36,0.9); z-index: 4;
  animation: kFlare 3.6s cubic-bezier(0.16,1,0.3,1) forwards;
}
.knf-ribbons {
  position: absolute; inset: -30%; display: flex; justify-content: center;
  align-items: center; gap: 0.9vw; pointer-events: none; z-index: 10;
  animation: kRib 3.6s cubic-bezier(0.65,0,0.15,1) forwards;
}
.knf-bar { width: clamp(3px, 1vw, 9px); height: 140vh; border-radius: 99px; filter: blur(1px); }
.knf-skip {
  position: absolute; bottom: 26px; right: 22px; z-index: 30;
  background: rgba(20,16,10,0.75); border: 1px solid rgba(253,230,138,0.3);
  color: #fde68a; font-size: 0.75rem; font-weight: 700; padding: 6px 14px; border-radius: 20px;
}
@keyframes kBg { 0%,100%{opacity:0} 30%,75%{opacity:1} }
@keyframes kLogo {
  0%{opacity:0;transform:scale(0.6) translateZ(-180px);filter:blur(8px)}
  20%,35%{opacity:1;transform:scale(1) translateZ(0);filter:drop-shadow(0 0 30px #fbbf24)}
  64%{opacity:1;transform:scale(1.06) translateZ(30px)}
  100%{opacity:0;transform:scale(13) translateZ(550px);filter:brightness(2.5) blur(6px)}
}
@keyframes kSub { 0%,18%{opacity:0;transform:translateY(12px)} 30%,60%{opacity:1;transform:none} 76%,100%{opacity:0;transform:scale(1.7)} }
@keyframes kFlare { 0%,12%,65%,100%{opacity:0;transform:translate(-50%,-50%) scaleX(0)} 24%{opacity:1;transform:translate(-50%,-50%) scaleX(1)} }
@keyframes kRib { 0%,58%{opacity:0;transform:scaleX(0.15) scaleY(0.4)} 74%{opacity:1;transform:scaleX(0.95) scaleY(1.1)} 100%{opacity:0;transform:scaleX(4.5) scaleY(1.5)} }
@keyframes kCam { 0%,62%{transform:scale(1)} 100%{transform:scale(1.3)} }
</style>
<div id="kop-nf-intro" onclick="playKopTudum()">
  <div class="knf-flare"></div>
  <div class="knf-stage">
    <div class="knf-logo">THE KOP</div>
    <div class="knf-sub">CINEMA</div>
  </div>
  <div class="knf-ribbons" id="knf-ribbons"></div>
  <button type="button" class="knf-skip" onclick="endKopIntro(event)">SALTAR ✕</button>
</div>
<script>
(function(){
  var sndOk = false, timer = null;
  function makeBars(){
    var box = document.getElementById('knf-ribbons');
    if(!box || box.children.length) return;
    var cols = ['#fef3c7','#fde68a','#fbbf24','#f59e0b','#d97706','#b45309','#e11d48','#fffbeb'];
    for(var i=0; i<36; i++){
      var b = document.createElement('div');
      b.className = 'knf-bar';
      var c = cols[i % cols.length];
      b.style.background = 'linear-gradient(180deg,transparent,'+c+',#fffbeb,'+c+',transparent)';
      b.style.boxShadow = '0 0 16px '+c;
      b.style.transform = 'scaleY('+(0.6+(i%5)*0.15)+')';
      box.appendChild(b);
    }
  }
  window.playKopTudum = function(){
    if(sndOk) return;
    try {
      var AC = window.AudioContext || window.webkitAudioContext;
      if(!AC) return;
      var ctx = new AC(); if(ctx.state === 'suspended') ctx.resume();
      sndOk = true; var t = ctx.currentTime;
      function hit(f1, f2, start, dur, vol, type){
        var o = ctx.createOscillator(), g = ctx.createGain();
        o.type = type; o.frequency.setValueAtTime(f1, start);
        o.frequency.exponentialRampToValueAtTime(f2, start + dur*0.4);
        g.gain.setValueAtTime(vol, start);
        g.gain.exponentialRampToValueAtTime(0.001, start + dur);
        o.connect(g); g.connect(ctx.destination);
        o.start(start); o.stop(start + dur);
      }
      hit(115, 38, t, 0.19, 0.9, 'sine');
      hit(145, 42, t+0.20, 1.8, 1.0, 'triangle');
      [220, 329.6, 440, 659.2].forEach(function(f){
        hit(f*0.99, f, t+0.24, 2.3, 0.08, 'sawtooth');
      });
    } catch(e){}
  };
  window.endKopIntro = function(e){
    if(e) e.stopPropagation();
    clearTimeout(timer);
    var el = document.getElementById('kop-nf-intro');
    if(el){ el.style.transition='opacity 0.35s'; el.style.opacity='0'; setTimeout(function(){el.style.display='none';},350); }
    sessionStorage.setItem('kop_intro_seen','1');
  };
  window.startKopIntro = function(force){
    var el = document.getElementById('kop-nf-intro');
    if(!el) return;
    if(!force && (location.search.indexOf('q=')!==-1)) return;
    makeBars(); sndOk = false;
    el.style.opacity = '1'; el.style.display = 'flex';
    playKopTudum();
    clearTimeout(timer);
    timer = setTimeout(function(){ endKopIntro(); }, 3550);
  };
  document.addEventListener('DOMContentLoaded', function(){ startKopIntro(false); });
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
    {% if meta.alt_type and meta.alt_id %}<div style="margin:-4px 0 12px 0;"><a href="/?q={{ query | urlencode }}&type={{ meta.alt_type }}&tmdb_id={{ meta.alt_id }}" class="kop-amber-btn" style="display:inline-flex;padding:7px 12px;font-size:0.78rem;text-decoration:none;border-radius:10px;">{% if meta.alt_type == 'tv' %}📺 Ver Serie / Anime: {{ meta.alt_title }} →{% else %}🎬 Ver Película: {{ meta.alt_title }} →{% endif %}</a></div>{% endif %}<div id="series-explorer" data-media-type="{{ meta.media_type or 'movie' }}" data-tmdb-id="{{ meta.tmdb_id or '' }}" data-imdb-id="{{ meta.imdb_id or '' }}" data-series-title="{{ meta.title_orig or meta.title_latino or query }}" style="display: none;">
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
  <button type="submit" class="s">Ver</button>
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
  let mag = val.indexOf('&tr=') < 0
    ? val + '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce&tr=udp%3A%2F%2Ftracker.openbittorrent.com%3A6969%2Fannounce'
    : val;
  let title = 'Enlace Magnet Directo';
  try {
    const dn = new URLSearchParams(mag.split('?')[1] || '').get('dn');
    if (dn) title = decodeURIComponent(dn.replace(/[+]/g, ' '));
  } catch(err) {}
  openStreamMenu(mag, title, true, true);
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
    <button class="filter-btn filter-btn-latino" style="border-color:#a855f7; color:#c084fc;" onclick="toggleFilter('latino', 'section-dmm')">🇲🇽 Latino</button><button class="filter-btn" onclick="kopSortCards('section-dmm','gb')">↕️ Menor GB</button>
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
    <button class="filter-btn filter-btn-latino" style="border-color:#a855f7; color:#c084fc;" onclick="toggleFilter('latino', 'section-direct')">🇲🇽 Latino</button><button class="filter-btn" onclick="kopSortCards('section-direct','gb')">↕️ Menor GB</button><button class="filter-btn" onclick="kopSortCards('section-direct','seeds')">↕️ Más Seeds</button>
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
    <button class="filter-btn multi filter-btn-multi" style="border-color:#ec4899; color:#fbcfe8;" onclick="toggleFilter('multi', 'section-nyaa')">⭐ Multi / Dual</button>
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
  const fav = localStorage.getItem('kop_fav_player') || '';
  if (fav && !forceMenu) startStreamAndOpen(fav);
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
  if (!v || kopTvRemux || kopTvAudio === 0 || (/\.mp4($|\?)/i.test(kopTvRawUrl))) {
    kopStopAuxAudio();
    if (v) v.muted = false;
    return;
  }
  v.muted = true;
  if (!kopDirectAuxAudio) {
    kopDirectAuxAudio = new Audio();
  }
  var vTime = v.currentTime || 0;
  var aTime = kopDirectAudioBase + (kopDirectAuxAudio.currentTime || 0);
  var drift = +(vTime - aTime).toFixed(3);
  if (forceReload || !kopDirectAuxAudio.src || Math.abs(drift) > 0.45) {
    kopDirectAudioBase = vTime;
    kopLog('aux_audio_sync', {video_sec: +vTime.toFixed(2), prev_audio_sec: +aTime.toFixed(2), drift_sec: drift, track: kopTvAudio + 1, forced: !!forceReload});
    kopDirectAuxAudio.src = '/tv_audio?u=' + encodeURIComponent(kopTvRawUrl) + '&a=' + kopTvAudio + '&ss=' + vTime.toFixed(3) + '&t=' + Date.now();
    kopDirectAuxAudio.load();
    if (!v.paused) {
      var p = kopDirectAuxAudio.play();
      if (p && p.catch) p.catch(function(err){ kopLog('aux_audio_err', {err: String(err)}); });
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
  kopTvRemux = !(/\.mp4($|\?)/i.test(rawUrl));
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
      if (Math.abs(drift) > 0.45) {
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
  }, 120);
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
    } else if (v.audioTracks && v.audioTracks.length > 1) {
      for (var i = 0; i < v.audioTracks.length; i++) {
        v.audioTracks[i].enabled = (i === (kopTvAudio % v.audioTracks.length));
      }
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
  const isDirectVideo = /\.(mkv|mp4|avi|m3u8)($|\?)|\/rd_proxy\/|addonlatam|:5000\//i.test(streamMagnet);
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
      it = 'intent://' + urlWithoutScheme + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;S.title=' + safeTitle + ';package=com.brouken.player;' + (window.kopGetSubIntent ? window.kopGetSubIntent() : '') + 'end';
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
  fetch((streamUseRD ? '/rd_stream?magnet=' : '/stream/start?magnet=') + encodeURIComponent(streamMagnet) + epParam)
    .then(r => r.json())
    .then(async d => {
      if (d.error && streamUseRD && !/DMCA/i.test(d.error)) {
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
        const u = d.url.replace(/^https?:\/\//, ''); const sb = window.kopGetSubIntent ? window.kopGetSubIntent() : '';
        let it = '';
        if (player === 'vlc') {
          it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=http;type=video/*;' + sb + 'package=org.videolan.vlc;end';
        } else if (player === 'just') {
          it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=http;type=video/*;' + sb + 'package=com.brouken.player;end';
        } else if (player === 'mx') {
          it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=http;type=video/*;' + sb + 'package=com.mxtech.videoplayer.ad;end';
        }
        st.textContent = (player === 'just' && !streamUseRD) ? 'Llenando búfer para Just Player (espera 18s)...' : 'Abriendo ' + player + '...';
        st.style.color = '#34d399';
        try { window.location.href = it; } catch(e) { window.location.href = d.url; }
        setTimeout(function() {
          st.innerHTML = 'No se abrio? <a href="' + d.url + '" target="_blank" style="color:#38bdf8;">Abrir en navegador</a>';
        }, 5000);
      }, streamUseRD ? 500 : (player === 'just' ? 18000 : 8000));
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


    
    




<script src="/kop_series.js?v=202605"></script></body></html>"""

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
                    'media_type': 'Serie' if i.get('media_type') == 'tv' else 'Película'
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
  var oldBlueBgRegex = /#131b2e|#0f172a|#1e293b|#162032|#1a2333|#111827|#1e1b4b|#312e81|rgb\\(\\s*(19,\s*27,\s*46|15,\s*23,\s*42|30,\s*41,\s*59|17,\s*24,\s*39|22,\s*32,\s*50|30,\s*27,\s*75)/i;
  var oldPurpleBtnRegex = /#6d28d9|#7c3aed|#8b5cf6|#9333ea|#4f46e5|#6366f1|#3b82f6|#2563eb|rgb\\(\\s*(109,\s*40,\s*217|124,\s*58,\s*237|139,\s*92,\s*246|99,\s*102,\s*241|59,\s*130,\s*246|37,\s*99,\s*235)/i;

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
      if (el.classList.contains('container') || el === document.body) return;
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
                sname = d.get('name') or d.get('original_name') or q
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

@app.route('/api/gemini', methods=['POST'])
def api_gemini():
    try:
        d = request.get_json(silent=True) or request.form.to_dict() or {}
        act, q = d.get('action', ''), (d.get('q') or d.get('query') or '')
        msg = d.get('question') or d.get('message') or d.get('prompt') or d.get('text') or q or str(d)
        if isinstance(msg, list): msg = str(msg[-1])
        h = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
        if act == 'overview':
            sp = 'Responde SOLO JSON valido sin markdown: {"similar":[{"title":"...","year":"2020","match":95,"reason":"..."}],"details":{"duration":"...","director":"...","cast":"...","curiosity":"..."}} en espanol.'
            up = f"Analiza: {q} (4 similares)"
        else:
            sp = "Eres J.A.R.V.I.S. de The Kop Cinema. Responde en espanol breve e inteligente."
            up = f"Sobre '{q}': {msg}" if (q and msg != q) else str(msg)
        r = SESSION.post("https://api.groq.com/openai/v1/chat/completions", headers=h, json={"model": GROQ_MODEL, "messages": [{"role": "system", "content": sp}, {"role": "user", "content": up}]}, timeout=15)
        res = r.json()['choices'][0]['message']['content'] if r.status_code == 200 else f"Error ({r.status_code})"
        if act == 'overview':
            m = re.search(r'\{.*\}', res, re.S)
            if m:
                try: return jsonify(json.loads(m.group(0)))
                except Exception: pass
        return jsonify({"response": res, "reply": res, "text": res, "message": res, "answer": res, "candidates": [{"content": {"parts": [{"text": res}]}, "text": res}]})
    except Exception as e:
        err = "Error: " + str(e)
        return jsonify({"response": err, "reply": err, "answer": err, "candidates": [{"content": {"parts": [{"text": err}]}}]}), 200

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
    target_en = q
    sub_query = q
    pending_search_id = ""

    if q:
        req_type = request.args.get('type', '').strip().lower()
        req_id = request.args.get('tmdb_id', '').strip()
        cache_key = f"{q.lower().strip()}|{req_type}|{req_id}"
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

        meta = get_movie_metadata(q, req_type, req_id)
        if meta.get('media_type') == 'person' and meta.get('person_id'):
            return redirect(f"/actor/{meta['person_id']}")
        if meta.get('found'):
            target_es = meta.get('title_latino') or q
            target_en = meta.get('title_orig') or q
            year = meta.get('year', '')
            sub_query = f"{target_en} {year}".strip() if year else target_en

        imdb_id = meta.get('imdb_id', '')
        media_type = meta.get('media_type', 'movie')
        ep_match0 = re.search(r's(\d+)e(\d+)', q, re.I)
        s_num0 = int(ep_match0.group(1)) if ep_match0 else None
        e_num0 = int(ep_match0.group(2)) if ep_match0 else None

        fut_dmm = GLOBAL_EXECUTOR.submit(search_debrid_media_manager, imdb_id, target_en, media_type, s_num0, e_num0)
        if media_type == 'tv':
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
        fut_nyaa = GLOBAL_EXECUTOR.submit(search_nyaa, q, target_es if not re.search(r'[a-zA-Z]', target_en or '') else target_en)

        fut_tio = GLOBAL_EXECUTOR.submit(search_torrentio, imdb_id, media_type, s_num, e_num)
        direct_map = {'tio': fut_tio, 'latam': fut_latam, 'yts': fut_yts, 'tpb': fut_tpb, 'cine': fut_cine}
        all_futures = [fut_dmm, fut_subs, fut_nyaa] + list(direct_map.values())

        done, not_done = concurrent.futures.wait(all_futures, timeout=3.5)

        try:
            if fut_dmm in done:
                dmm_results = fut_dmm.result() or []
            else:
                dmm_results = fut_dmm.result(timeout=1.5) or []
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
                nyaa_results = fut_nyaa.result(timeout=3.5) or []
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
    m = extract_magnet_from_detail(u, s)
    if m:
        h_match = re.search(r'urn:btih:([a-zA-Z0-9]{32,40})', m, re.I)
        h = h_match.group(1).lower() if h_match else ''
        if h and is_hash_or_magnet_infringing(h, m):
            return render_template_string(ERROR_BLOCKED_HTML)
        return redirect(m)
    return redirect(u)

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
    magnet = request.args.get("magnet", "").strip()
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
            ["node", script_path, magnet, str(port)],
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
        time.sleep(0.25)

    if not file_url:
        try:
            proc.kill()
            proc.wait(timeout=1)
        except Exception:
            pass
        return jsonify({"error": "Timeout buscando peers"}), 504
    with STREAM_LOCK:
        STREAM_SESSIONS[sid] = {"process": proc, "magnet": magnet, "started": time.time(), "file_url": file_url}
    return jsonify({"session_id": sid, "url": file_url})


@app.route("/rd_stream")
def rd_stream():
    magnet = request.args.get("magnet", "").strip()
    hv = request.args.get("hash", "").lower().strip()
    if not magnet and not hv:
        return jsonify({"error": "Falta magnet"}), 400
    tm = magnet if magnet else "magnet:?xt=urn:btih:" + hv
    m = re.search(r"urn:btih:([a-zA-Z0-9]{32,40})", tm, re.I)
    if not m:
        return jsonify({"error": "Magnet invalido"}), 400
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
        return jsonify({"url": f"{host_base}/rd_proxy/{rk}.mkv"})
    with cache_lock:
        if h in BLOCKED_HASHES:
            return jsonify({"error": "Bloqueado por DMCA"}), 403
    tid = None
    try:
        tor = SESSION.get("https://api.real-debrid.com/rest/1.0/torrents",
                          headers={"Authorization": "Bearer " + REAL_DEBRID_API_KEY}, timeout=8)
        if tor.status_code == 200:
            for t in tor.json():
                if t.get("hash", "").lower() == h:
                    tid = t.get("id")
                    break
    except Exception:
        pass
    if not tid:
        try:
            a = SESSION.post("https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
                             headers={"Authorization": "Bearer " + REAL_DEBRID_API_KEY},
                             data={"magnet": "magnet:?xt=urn:btih:" + h}, timeout=10)
            if a.status_code in (403, 451, 400):
                err = a.text[:200]
                if "infringing" in err.lower() or '"error_code": 35' in err or '"error_code":35' in err:
                    with cache_lock: BLOCKED_HASHES.add(h)
                    save_cache()
                    return jsonify({"error": "Bloqueado por DMCA"}), 403
                return jsonify({"error": "RD: " + err}), 400
            if a.status_code not in (200, 201):
                return jsonify({"error": "RD status " + str(a.status_code)}), 500
            tid = a.json().get("id")
            if not tid:
                return jsonify({"error": "RD sin ID"}), 500
            with cache_lock: SAFE_HASHES.add(h)
            SESSION.post("https://api.real-debrid.com/rest/1.0/torrents/selectFiles/" + str(tid),
                         headers={"Authorization": "Bearer " + REAL_DEBRID_API_KEY},
                         data={"files": "all"}, timeout=10)
        except Exception as e:
            return jsonify({"error": "RD error: " + str(e)}), 500
    fu = ""
    deadline = time.time() + 28
    while time.time() < deadline:
        try:
            ir = SESSION.get("https://api.real-debrid.com/rest/1.0/torrents/info/" + str(tid),
                             headers={"Authorization": "Bearer " + REAL_DEBRID_API_KEY}, timeout=8)
            if ir.status_code == 200:
                info = ir.json()
                st = info.get("status")
                links = info.get("links", [])
                if st == "downloaded" and links:
                    if list_only:
                        sel = [f for f in info.get("files", []) if f.get("selected")]
                        return jsonify({"files": [{"idx": i, "name": os.path.basename(f.get("path", f"Video {i+1}")), "size": f"{f.get('bytes',0)/(1024**2):.0f} MB"} for i, f in enumerate(sel[:40])]})
                    u = SESSION.post("https://api.real-debrid.com/rest/1.0/unrestrict/link",
                                     headers={"Authorization": "Bearer " + REAL_DEBRID_API_KEY},
                                     data={"link": _pick_rd_link(info, ep or tm, f_idx)}, timeout=10)
                    if u.status_code == 200:
                        fu = u.json().get("download", "")
                        break
                elif st in ("magnet_error", "error", "virus", "dead"):
                    return jsonify({"error": "RD estado: " + st}), 500
        except Exception:
            pass
        time.sleep(0.8)
    if not fu:
        return jsonify({"error": "RD no disponible en cache"}), 504
    if len(RD_STREAMS) > 100: RD_STREAMS.pop(next(iter(RD_STREAMS)), None)
    RD_STREAMS[rk] = {"url": fu, "started": time.time()}
    return jsonify({"url": f"{host_base}/rd_proxy/{rk}.mkv"})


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
            for chunk in r.iter_content(chunk_size=524288):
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
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4", "-analyzeduration", "4M", "-probesize", "5M"]
    if ss > 0: cmd += ["-ss", f"{ss:.3f}"]
    cmd += ["-i", u, "-vn", "-map", f"0:a:{a_idx}", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-f", "adts", "pipe:1"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
        TV_AUD_PROC[0] = proc
        first_chunk = proc.stdout.read(12288)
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
    return Response(gen(), mimetype="audio/aac", headers={"Cache-Control": "no-store"}, direct_passthrough=True)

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

    base = ["ffmpeg", "-hide_banner", "-loglevel", "info", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_at_eof", "1", "-reconnect_delay_max", "4", "-analyzeduration", "4M", "-probesize", "5M", "-fflags", "+genpts+discardcorrupt"]
    if ss > 0: base += ["-noaccurate_seek", "-ss", f"{ss:.2f}"]
    base += ["-i", u]
    va = ["-map", "0:v:0", "-map", f"0:a:{a_idx}", "-c:v", "copy", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-af", "aresample=async=1", "-avoid_negative_ts", "make_zero", "-max_muxing_queue_size", "4096", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "pipe:1"]

    proc = None
    if s_idx >= 0:
        sub_r, sub_w = os.pipe()
        sub = ["-map", f"0:s:{s_idx}", "-c:s", "webvtt", "-avoid_negative_ts", "disabled", "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}"]
        proc = subprocess.Popen(base + va + sub, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(sub_w,), bufsize=131072)
        os.close(sub_w)
        threading.Thread(target=_read_sub_pipe, args=(sub_r,), daemon=True).start()
    else:
        proc = subprocess.Popen(base + va, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=131072)

    TV_FF_PROC[0] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx), daemon=True).start()
    first_chunk = proc.stdout.read(32768)
    if not first_chunk and s_idx >= 0:
        try: proc.kill(); proc.wait(timeout=1)
        except Exception: pass
        LIVE_PROBE["active_s"] = -1
        proc = subprocess.Popen(base + va, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=131072)
        TV_FF_PROC[0] = proc
        threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, -1), daemon=True).start()
        first_chunk = proc.stdout.read(32768)
    def gen():
        try:
            if first_chunk: yield first_chunk
            while True:
                c = proc.stdout.read(131072)
                if not c: break
                yield c
        finally:
            try: proc.kill(); proc.wait(timeout=1)
            except Exception: pass
    return Response(gen(), mimetype="video/mp4", headers={"Cache-Control": "no-store"}, direct_passthrough=True)

@app.route("/kop_player_pro.js")
def serve_kop_player_pro_js():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_player_pro.js")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            return Response(f.read(), mimetype="application/javascript", headers={"Cache-Control": "no-store"})
    return Response("", mimetype="application/javascript")

@app.route("/raw/app.py")
def raw_app_py():
    with open(__file__, "r", encoding="utf-8") as f:
        return Response(f.read(), mimetype="text/plain; charset=utf-8")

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
