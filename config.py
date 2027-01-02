import base64
import concurrent.futures
import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import warnings

import cloudscraper
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

warnings.filterwarnings("ignore", category=requests.packages.urllib3.exceptions.InsecureRequestWarning)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Keys loader (reads from env, .env, or kop_keys.json; never hardcoded)
# ---------------------------------------------------------------------------
KEYS_FILE = os.path.join(BASE_DIR, "kop_keys.json")


def _load_local_keys():
    data = {}
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    data[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            pass
    if os.path.exists(KEYS_FILE):
        try:
            with open(KEYS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                if isinstance(raw, dict):
                    data.update({k: str(v) for k, v in raw.items() if v is not None})
        except Exception:
            pass
    return data


_LOCAL_KEYS = _load_local_keys()


def get_key(name, default=""):
    return os.environ.get(name) or _LOCAL_KEYS.get(name) or default


TMDB_API_KEY = get_key("TMDB_API_KEY", "")
REAL_DEBRID_API_KEY = get_key("REAL_DEBRID_API_KEY", "")
GROQ_API_KEY = get_key("GROQ_API_KEY", "")
GROQ_MODEL = get_key("GROQ_MODEL", "openai/gpt-oss-20b")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

STREMIO_HDRS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/126.0.0.0 Mobile Safari/537.36",
    "Origin": "https://web.stremio.com",
    "Referer": "https://web.stremio.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}

# ---------------------------------------------------------------------------
# Pooled HTTP session + Cloudscraper (Termux-optimized concurrency)
# ---------------------------------------------------------------------------
SESSION = requests.Session()
_adapter = HTTPAdapter(
    pool_connections=16,
    pool_maxsize=20,
    max_retries=Retry(total=1, backoff_factor=0.1),
)
SESSION.mount("https://", _adapter)
SESSION.mount("http://", _adapter)

scraper = cloudscraper.create_scraper(
    browser={"browser": "chrome", "platform": "android", "desktop": False},
    delay=1,
)
try:
    scraper.mount("https://", _adapter)
    scraper.mount("http://", _adapter)
except Exception:
    pass

# Tuned for Android Termux (avoids excessive thread context switching / RAM)
GLOBAL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=12)
DMCA_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2)

# ---------------------------------------------------------------------------
# DNS-over-HTTPS fallback with pooled session & 5-minute negative cache
# ---------------------------------------------------------------------------
_orig_getaddrinfo = socket.getaddrinfo
_DOH_CACHE = {}
_DOH_NEG_CACHE = {}
_DOH_LOCK = threading.Lock()
_DOH_SESSION = requests.Session()
_DOH_SESSION.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4))


def _kop_doh_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return _orig_getaddrinfo(host, port, family, type, proto, flags)
    except socket.gaierror:
        h = str(host or "").strip()
        if not h or h in ("1.1.1.1", "8.8.8.8", "dns.google", "cloudflare-dns.com", "localhost", "127.0.0.1"):
            raise
        now = time.time()
        with _DOH_LOCK:
            cached = _DOH_CACHE.get(h)
            if cached and (now - cached[1]) < 1800:
                return _orig_getaddrinfo(cached[0], port, family, type, proto, flags)
            neg_ts = _DOH_NEG_CACHE.get(h)
            if neg_ts and (now - neg_ts) < 300:
                raise socket.gaierror(f"DoH negative cache hit for {h}")

        for ep in (
            f"https://1.1.1.1/dns-query?name={h}&type=A",
            f"https://8.8.8.8/resolve?name={h}&type=A",
        ):
            try:
                r = _DOH_SESSION.get(
                    ep,
                    headers={"Accept": "application/dns-json"},
                    timeout=1.8,
                    verify=False,
                )
                for ans in r.json().get("Answer", []):
                    if ans.get("type") == 1 and ans.get("data"):
                        ip = ans["data"]
                        with _DOH_LOCK:
                            _DOH_CACHE[h] = (ip, time.time())
                            _DOH_NEG_CACHE.pop(h, None)
                        return _orig_getaddrinfo(ip, port, family, type, proto, flags)
            except Exception:
                pass

        with _DOH_LOCK:
            _DOH_NEG_CACHE[h] = time.time()
        raise


socket.getaddrinfo = _kop_doh_getaddrinfo

# ---------------------------------------------------------------------------
# Persistent SQLite Disk Cache (survives Termux restarts) + Memory Layer
# ---------------------------------------------------------------------------
DISK_CACHE_DB = os.path.join(BASE_DIR, "kop_cache.db")
_DISK_CACHE_LOCK = threading.Lock()
_DISK_CACHE_CONN = None
_DISK_KV_WRITES = {}
_DISK_BLOB_WRITES = 0


def _get_disk_conn():
    global _DISK_CACHE_CONN
    if _DISK_CACHE_CONN is None:
        conn = sqlite3.connect(DISK_CACHE_DB, timeout=5, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        _DISK_CACHE_CONN = conn
    return _DISK_CACHE_CONN


def _reset_disk_conn():
    global _DISK_CACHE_CONN
    if _DISK_CACHE_CONN is not None:
        try:
            _DISK_CACHE_CONN.close()
        except Exception:
            pass
        _DISK_CACHE_CONN = None


def _init_disk_cache():
    try:
        with _DISK_CACHE_LOCK:
            conn = _get_disk_conn()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_cache (
                    ns TEXT NOT NULL,
                    k TEXT NOT NULL,
                    val TEXT NOT NULL,
                    ts REAL NOT NULL,
                    PRIMARY KEY (ns, k)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS blob_cache (
                    k TEXT PRIMARY KEY,
                    val BLOB NOT NULL,
                    ts REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kv_cache_ns_ts ON kv_cache(ns, ts DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_blob_cache_ts ON blob_cache(ts DESC)")
            conn.commit()
    except Exception:
        _reset_disk_conn()


_init_disk_cache()


def disk_cache_get(ns, key, max_age=600):
    now = time.time()
    try:
        with _DISK_CACHE_LOCK:
            conn = _get_disk_conn()
            row = conn.execute(
                "SELECT val, ts FROM kv_cache WHERE ns=? AND k=?", (ns, key)
            ).fetchone()
        if row and (now - row[1]) < max_age:
            return json.loads(row[0])
    except Exception:
        with _DISK_CACHE_LOCK:
            _reset_disk_conn()
    return None


def disk_cache_set(ns, key, value, max_entries=300):
    now = time.time()
    try:
        payload = json.dumps(value, ensure_ascii=False)
        with _DISK_CACHE_LOCK:
            conn = _get_disk_conn()
            conn.execute(
                "INSERT OR REPLACE INTO kv_cache (ns, k, val, ts) VALUES (?, ?, ?, ?)",
                (ns, key, payload, now),
            )
            cnt = _DISK_KV_WRITES.get(ns, 0) + 1
            if cnt >= 20:
                _DISK_KV_WRITES[ns] = 0
                conn.execute(
                    """
                    DELETE FROM kv_cache WHERE ns=? AND k NOT IN (
                        SELECT k FROM kv_cache WHERE ns=? ORDER BY ts DESC LIMIT ?
                    )
                    """,
                    (ns, ns, max_entries),
                )
            else:
                _DISK_KV_WRITES[ns] = cnt
            conn.commit()
    except Exception:
        with _DISK_CACHE_LOCK:
            _reset_disk_conn()


def blob_cache_get(key, max_age=86400):
    now = time.time()
    try:
        with _DISK_CACHE_LOCK:
            conn = _get_disk_conn()
            row = conn.execute(
                "SELECT val, ts FROM blob_cache WHERE k=?", (key,)
            ).fetchone()
        if row and (now - row[1]) < max_age:
            return row[0]
    except Exception:
        with _DISK_CACHE_LOCK:
            _reset_disk_conn()
    return None


def blob_cache_set(key, raw_bytes, max_entries=80):
    global _DISK_BLOB_WRITES
    now = time.time()
    try:
        with _DISK_CACHE_LOCK:
            conn = _get_disk_conn()
            conn.execute(
                "INSERT OR REPLACE INTO blob_cache (k, val, ts) VALUES (?, ?, ?)",
                (key, sqlite3.Binary(raw_bytes), now),
            )
            _DISK_BLOB_WRITES += 1
            if _DISK_BLOB_WRITES >= 20:
                _DISK_BLOB_WRITES = 0
                conn.execute(
                    """
                    DELETE FROM blob_cache WHERE k NOT IN (
                        SELECT k FROM blob_cache ORDER BY ts DESC LIMIT ?
                    )
                    """,
                    (max_entries,),
                )
            conn.commit()
    except Exception:
        with _DISK_CACHE_LOCK:
            _reset_disk_conn()


# Thread-safe in-memory + SQLite hybrid caches
SEARCH_CACHE = {}
SEARCH_CACHE_LOCK = threading.Lock()
PENDING_SEARCHES = {}
pending_searches_lock = threading.Lock()

KOP_CACHE = {}
KOP_CACHE_LOCK = threading.Lock()


def kop_cache_get(key, max_age_seconds=600):
    now = time.time()
    with KOP_CACHE_LOCK:
        entry = KOP_CACHE.get(key)
        if entry and (now - entry.get("time", 0)) < max_age_seconds:
            return entry.get("data")
    disk_val = disk_cache_get("kop", key, max_age=max_age_seconds)
    if disk_val is not None:
        with KOP_CACHE_LOCK:
            KOP_CACHE[key] = {"time": now, "data": disk_val}
    return disk_val


def kop_cache_set(key, data):
    now = time.time()
    with KOP_CACHE_LOCK:
        if len(KOP_CACHE) > 150:
            oldest = min(KOP_CACHE.items(), key=lambda kv: kv[1].get("time", 0))[0]
            KOP_CACHE.pop(oldest, None)
        KOP_CACHE[key] = {"time": now, "data": data}
    disk_cache_set("kop", key, data, max_entries=200)


# ---------------------------------------------------------------------------
# Auto-Ranking Mirror Benchmark (fastest-first + 10-min cooldown on failures)
# ---------------------------------------------------------------------------
class MirrorBench:
    def __init__(self, cooldown_sec=600):
        self._lock = threading.Lock()
        self._stats = {}  # domain -> {ema_ms, fails, cooldown_until, ok_count}
        self._cooldown_sec = cooldown_sec

    def rank(self, mirrors):
        now = time.time()
        active = []
        cooled = []
        with self._lock:
            for idx, m in enumerate(mirrors):
                st = self._stats.get(m)
                if not st:
                    active.append((500.0 + idx * 5, m))
                elif st.get("cooldown_until", 0) > now:
                    cooled.append((st.get("cooldown_until", now), m))
                else:
                    active.append((st.get("ema_ms", 600.0), m))
        active.sort(key=lambda x: x[0])
        cooled.sort(key=lambda x: x[0])
        return [m for _, m in active] + [m for _, m in cooled]

    def record_ok(self, mirror, elapsed_ms):
        with self._lock:
            st = self._stats.get(mirror, {"ema_ms": elapsed_ms, "fails": 0, "cooldown_until": 0, "ok_count": 0})
            st["ema_ms"] = round(st["ema_ms"] * 0.65 + elapsed_ms * 0.35, 1)
            st["fails"] = 0
            st["cooldown_until"] = 0
            st["ok_count"] = st.get("ok_count", 0) + 1
            st["last_ok"] = time.time()
            self._stats[mirror] = st

    def record_fail(self, mirror):
        now = time.time()
        with self._lock:
            st = self._stats.get(mirror, {"ema_ms": 2500.0, "fails": 0, "cooldown_until": 0, "ok_count": 0})
            st["fails"] = st.get("fails", 0) + 1
            st["ema_ms"] = min(9000.0, st.get("ema_ms", 1200.0) + 900.0)
            if st["fails"] >= 2:
                st["cooldown_until"] = now + self._cooldown_sec
            self._stats[mirror] = st

    def snapshot(self):
        now = time.time()
        with self._lock:
            out = {}
            for m, st in self._stats.items():
                out[m] = {
                    "ema_ms": st.get("ema_ms", 0),
                    "fails": st.get("fails", 0),
                    "ok_count": st.get("ok_count", 0),
                    "cooling_down": st.get("cooldown_until", 0) > now,
                    "cooldown_left_s": max(0, int(st.get("cooldown_until", 0) - now)),
                }
            return out


MIRROR_BENCH = MirrorBench(cooldown_sec=600)

# ---------------------------------------------------------------------------
# Magnet & Tracker Helpers (preserved intact)
# ---------------------------------------------------------------------------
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


def extract_infohash(mag_or_hash):
    if not mag_or_hash:
        return ""
    s = str(mag_or_hash).strip()
    if "urn%3A" in s or "urn%3a" in s:
        s = urllib.parse.unquote(s)
    m40 = re.search(r"(?:urn:btih:|^)([a-fA-F0-9]{40})(?:[^a-fA-F0-9]|$)", s)
    if m40:
        return m40.group(1).lower()
    m32 = re.search(r"(?:urn:btih:|^)([a-zA-Z2-7]{32})(?:[^a-zA-Z2-7]|$)", s)
    if m32:
        try:
            return base64.b32decode(m32.group(1).upper()).hex().lower()
        except Exception:
            return m32.group(1).lower()
    return ""


def normalize_p2p_magnet(raw_mag):
    if not raw_mag:
        return ""
    s = str(raw_mag).strip().replace("&amp;", "&")
    if "urn%3A" in s or "urn%3a" in s:
        s = urllib.parse.unquote(s)
    h_hex = extract_infohash(s)
    if not h_hex:
        return s + EXTRA_FAST_TRACKERS
    dn_m = re.search(r"[?&]dn=([^&]+)", s)
    dn_part = f"&dn={dn_m.group(1)}" if dn_m else ""
    existing_trs = re.findall(r"[?&]tr=([^&]+)", s)
    tr_keep = "".join(f"&tr={t}" for t in existing_trs[:6])
    return f"magnet:?xt=urn:btih:{h_hex}{dn_part}{EXTRA_FAST_TRACKERS}{tr_keep}"


def sanitize_magnet(mag_or_hash, title=""):
    if not mag_or_hash:
        return ""
    text = str(mag_or_hash).strip()
    if text.startswith("magnet:?"):
        if "tracker.opentrackr.org" not in text:
            text += TRACKERS
        return text
    m = re.search(r"([a-fA-F0-9]{40}|[a-zA-Z2-7]{32})", text)
    if m:
        h = m.group(1).lower()
        dn_param = f"&dn={urllib.parse.quote(title)}" if title else ""
        return f"magnet:?xt=urn:btih:{h}{dn_param}{TRACKERS}"
    return text


# ---------------------------------------------------------------------------
# Lightweight Source Diagnostics Tracker (/api/status)
# ---------------------------------------------------------------------------
class SourceDiagnostics:
    def __init__(self):
        self._lock = threading.Lock()
        self._sources = {}

    def record(self, name, ok=True, elapsed_ms=0.0, count=0, error="", latency_ms=None):
        ms_val = latency_ms if latency_ms is not None else elapsed_ms
        with self._lock:
            st = self._sources.get(name, {"ok_calls": 0, "fail_calls": 0, "last_ms": 0.0, "last_count": 0, "status": "idle", "last_error": "", "updated_at": 0.0})
            if ok:
                st["ok_calls"] = st.get("ok_calls", 0) + 1
                st["status"] = "ok"
                st["last_error"] = ""
            else:
                st["fail_calls"] = st.get("fail_calls", 0) + 1
                st["status"] = "error"
                st["last_error"] = str(error or "timeout/error")[:140]
            st["last_ms"] = round(float(ms_val or 0.0), 1)
            st["last_count"] = int(count or 0)
            st["updated_at"] = round(time.time(), 1)
            self._sources[name] = st

    def snapshot(self):
        now = time.time()
        with self._lock:
            out = {}
            for name, st in self._sources.items():
                age_s = int(now - st.get("updated_at", now)) if st.get("updated_at") else -1
                ms = st.get("last_ms", 0.0)
                is_ok = st.get("status") == "ok"
                out[name] = {
                    "status": st.get("status", "idle"),
                    "last_ok": is_ok,
                    "last_ms": ms,
                    "last_latency_ms": ms,
                    "last_count": st.get("last_count", 0),
                    "ok_calls": st.get("ok_calls", 0),
                    "fail_calls": st.get("fail_calls", 0),
                    "last_error": st.get("last_error", ""),
                    "age_s": age_s,
                }
            return out


SOURCE_DIAG = SourceDiagnostics()


# ---------------------------------------------------------------------------
# Ordered bounded hash set (evicts oldest entries instead of random set pop)
# ---------------------------------------------------------------------------
class OrderedHashSet:
    def __init__(self, max_size=2000):
        self._max_size = max_size
        self._data = {}

    def add(self, item):
        if not item:
            return
        if item in self._data:
            self._data.pop(item, None)
        self._data[item] = None
        while len(self._data) > self._max_size:
            self._data.pop(next(iter(self._data)), None)

    def update(self, iterable):
        for item in iterable or ():
            self.add(item)

    def discard(self, item):
        self._data.pop(item, None)

    def __contains__(self, item):
        return item in self._data

    def __len__(self):
        return len(self._data)

    def __iter__(self):
        return iter(self._data.keys())

    def to_list(self, limit=None):
        keys = list(self._data.keys())
        return keys[-limit:] if limit else keys


# ---------------------------------------------------------------------------
# DMCA / Stream Shared State (Thread-safe locks + ordered eviction)
# ---------------------------------------------------------------------------
CACHE_FILE = os.path.join(BASE_DIR, "rd_cache.json")
BLOCKED_HASHES = OrderedHashSet(max_size=1000)
SAFE_HASHES = OrderedHashSet(max_size=2000)
cache_lock = threading.Lock()
rd_call_lock = threading.Lock()
last_rd_call_time = 0
STREAM_SESSIONS = {}
RD_STREAMS = {}
RD_STREAMS_LOCK = threading.Lock()
LATAM_ADDONS_CACHE_LOCK = threading.Lock()
STREAM_LOCK = threading.Lock()


def get_node_script_path():
    candidates = [
        os.path.join(BASE_DIR, "server.js"),
        os.path.expanduser("~/kopstream/server.js"),
        os.path.join(os.getcwd(), "server.js"),
        os.path.expanduser("~/.kopstream/server.js"),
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
    try:
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            with cache_lock:
                BLOCKED_HASHES._data.clear()
                SAFE_HASHES._data.clear()
                BLOCKED_HASHES.update(data.get("blocked", []))
                SAFE_HASHES.update(data.get("safe", []))
    except Exception as e:
        print(f"[Cache Load Error] {e}")


def save_cache():
    try:
        with cache_lock:
            payload = {
                "blocked": BLOCKED_HASHES.to_list(1000),
                "safe": SAFE_HASHES.to_list(2000),
            }
            tmp_file = CACHE_FILE + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_file, CACHE_FILE)
    except Exception:
        pass


load_cache()

