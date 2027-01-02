import json
import os
import re
import sqlite3
import threading
import time

from config import BASE_DIR

USER_DB_PATH = os.path.join(BASE_DIR, "kop_user_data.db")
_STORE_LOCK = threading.Lock()


def normalize_profile_id(profile_id=None):
    raw = str(profile_id or "").strip()
    if not raw:
        return "owner"
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "", raw)[:48]
    return clean or "owner"


def _scoped_key(raw_key, profile_id="owner"):
    k = str(raw_key or "").strip()
    pid = normalize_profile_id(profile_id)
    if not k or pid == "owner":
        return k
    prefix = f"p:{pid}:"
    return k if k.startswith(prefix) else (prefix + k)


def _unscoped_key(stored_key, profile_id="owner"):
    k = str(stored_key or "").strip()
    pid = normalize_profile_id(profile_id)
    if pid != "owner":
        prefix = f"p:{pid}:"
        if k.startswith(prefix):
            return k[len(prefix):]
    return k


def _clean_row_key(row_dict, profile_id="owner"):
    if not row_dict:
        return row_dict
    d = dict(row_dict)
    pid = normalize_profile_id(d.get("profile_id") or profile_id)
    d["profile_id"] = pid
    if "item_key" in d:
        d["item_key"] = _unscoped_key(d["item_key"], pid)
    return d


_STORE_CONN = None
_PB_WRITE_COUNT = {}


class _PooledConn:
    """Thin proxy over a persistent SQLite connection held under _STORE_LOCK."""

    __slots__ = ("_raw",)

    def __init__(self, raw):
        self._raw = raw

    def execute(self, *args, **kwargs):
        try:
            return self._raw.execute(*args, **kwargs)
        except sqlite3.Error:
            _reset_store_conn()
            raise

    def commit(self):
        try:
            return self._raw.commit()
        except sqlite3.Error:
            _reset_store_conn()
            raise

    def close(self):
        # Kept open for reuse across calls under _STORE_LOCK
        pass


def _reset_store_conn():
    global _STORE_CONN
    if _STORE_CONN is not None:
        try:
            _STORE_CONN.close()
        except Exception:
            pass
        _STORE_CONN = None


def _conn():
    global _STORE_CONN
    if _STORE_CONN is None:
        raw = sqlite3.connect(USER_DB_PATH, timeout=5, check_same_thread=False)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA journal_mode=WAL;")
        raw.execute("PRAGMA synchronous=NORMAL;")
        raw.execute("PRAGMA temp_store=MEMORY;")
        _STORE_CONN = raw
    return _PooledConn(_STORE_CONN)


def init_user_store():
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute("PRAGMA journal_mode=WAL;")
            c.execute("PRAGMA synchronous=NORMAL;")
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS history (
                    item_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    query TEXT NOT NULL,
                    poster TEXT DEFAULT '',
                    media_type TEXT DEFAULT 'movie',
                    tmdb_id TEXT DEFAULT '',
                    season INTEGER DEFAULT 0,
                    episode INTEGER DEFAULT 0,
                    position_sec REAL DEFAULT 0,
                    duration_sec REAL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    profile_id TEXT DEFAULT 'owner'
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS watchlist (
                    item_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    orig TEXT DEFAULT '',
                    query TEXT NOT NULL,
                    poster TEXT DEFAULT '',
                    media_type TEXT DEFAULT 'movie',
                    cat TEXT DEFAULT 'peliculas',
                    sub TEXT DEFAULT '',
                    overview TEXT DEFAULT '',
                    tmdb_id TEXT DEFAULT '',
                    year TEXT DEFAULT '',
                    rating TEXT DEFAULT '',
                    added_at REAL NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS watched_episodes (
                    ep_key TEXT PRIMARY KEY,
                    series_title TEXT DEFAULT '',
                    season INTEGER DEFAULT 0,
                    episode INTEGER DEFAULT 0,
                    watched_at REAL NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS playback_sessions (
                    item_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    query TEXT DEFAULT '',
                    stream_magnet TEXT NOT NULL,
                    stream_title TEXT DEFAULT '',
                    use_rd INTEGER DEFAULT 1,
                    file_idx INTEGER DEFAULT -1,
                    position_sec REAL DEFAULT 0,
                    duration_sec REAL DEFAULT 0,
                    remux_mode INTEGER DEFAULT 1,
                    audio_idx INTEGER DEFAULT 0,
                    sub_mode TEXT DEFAULT 'none',
                    sub_mkv_idx INTEGER DEFAULT -1,
                    sub_ext_url TEXT DEFAULT '',
                    sub_delay REAL DEFAULT 0,
                    sub_style_idx INTEGER DEFAULT 0,
                    playback_rate REAL DEFAULT 1.0,
                    updated_at REAL NOT NULL,
                    profile_id TEXT DEFAULT 'owner',
                    poster TEXT DEFAULT '',
                    media_type TEXT DEFAULT 'movie',
                    tmdb_id TEXT DEFAULT '',
                    year TEXT DEFAULT '',
                    season INTEGER DEFAULT 0,
                    episode INTEGER DEFAULT 0
                )
                """
            )
            # Safe schema migrations for existing SQLite databases
            wl_cols = {row[1] for row in c.execute("PRAGMA table_info(watchlist)").fetchall()}
            for col_name, col_def in (
                ("orig", "TEXT DEFAULT ''"),
                ("cat", "TEXT DEFAULT 'peliculas'"),
                ("sub", "TEXT DEFAULT ''"),
                ("overview", "TEXT DEFAULT ''"),
            ):
                if col_name not in wl_cols:
                    c.execute(f"ALTER TABLE watchlist ADD COLUMN {col_name} {col_def}")

            hist_cols = {row[1] for row in c.execute("PRAGMA table_info(history)").fetchall()}
            if "profile_id" not in hist_cols:
                c.execute("ALTER TABLE history ADD COLUMN profile_id TEXT DEFAULT 'owner'")

            pb_cols = {row[1] for row in c.execute("PRAGMA table_info(playback_sessions)").fetchall()}
            for col_name, col_def in (
                ("profile_id", "TEXT DEFAULT 'owner'"),
                ("poster", "TEXT DEFAULT ''"),
                ("media_type", "TEXT DEFAULT 'movie'"),
                ("tmdb_id", "TEXT DEFAULT ''"),
                ("year", "TEXT DEFAULT ''"),
                ("season", "INTEGER DEFAULT 0"),
                ("episode", "INTEGER DEFAULT 0"),
            ):
                if col_name not in pb_cols:
                    c.execute(f"ALTER TABLE playback_sessions ADD COLUMN {col_name} {col_def}")

            c.execute("CREATE INDEX IF NOT EXISTS idx_history_profile ON history(profile_id, updated_at DESC)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_playback_profile ON playback_sessions(profile_id, updated_at DESC)")
            c.commit()
        finally:
            c.close()


init_user_store()


def _infer_cat(media_type, raw_cat=""):
    rc = str(raw_cat or "").strip().lower()
    if rc in ("peliculas", "series", "novelas", "anime"):
        return rc
    mt = str(media_type or "movie").strip().lower()
    if mt == "anime":
        return "anime"
    if mt == "tv":
        return "series"
    return "peliculas"


def get_history(limit=60, profile_id="owner"):
    pid = normalize_profile_id(profile_id)
    with _STORE_LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM history WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? ORDER BY updated_at DESC LIMIT ?",
                (pid, limit),
            ).fetchall()
            return [_clean_row_key(dict(r), pid) for r in rows]
        finally:
            c.close()


def upsert_history(payload, profile_id=None):
    if not isinstance(payload, dict):
        return None
    pid = normalize_profile_id(profile_id if profile_id is not None else payload.get("profile_id"))
    title = str(payload.get("title") or payload.get("query") or "").strip()
    query = str(payload.get("query") or payload.get("q") or title).strip()
    if not title:
        return None
    media_type = str(payload.get("media_type") or payload.get("type") or "movie").strip().lower()
    if media_type not in ("movie", "tv", "anime"):
        media_type = "movie"
    tmdb_id = str(payload.get("tmdb_id") or payload.get("id") or "").strip()
    season = int(payload.get("season") or 0)
    episode = int(payload.get("episode") or 0)
    poster = str(payload.get("poster") or "").strip()
    position_sec = float(payload.get("position_sec") or payload.get("pos") or payload.get("position") or 0)
    duration_sec = float(payload.get("duration_sec") or payload.get("dur") or payload.get("duration") or 0)
    raw_key = str(payload.get("item_key") or payload.get("key") or "").strip()
    if not raw_key:
        ep_suf = f":s{season}e{episode}" if (season > 0 and episode > 0) else ""
        raw_key = f"{media_type}:{tmdb_id}{ep_suf}" if (tmdb_id and tmdb_id != "0") else f"{media_type}:{title.lower()}{ep_suf}"
    item_key = _scoped_key(_unscoped_key(raw_key, pid), pid)
    now = float(payload.get("updated_at") or time.time())
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                """
                INSERT INTO history (
                    item_key, title, query, poster, media_type, tmdb_id,
                    season, episode, position_sec, duration_sec, updated_at, profile_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    title=excluded.title,
                    query=excluded.query,
                    poster=CASE WHEN excluded.poster != '' THEN excluded.poster ELSE history.poster END,
                    media_type=excluded.media_type,
                    tmdb_id=CASE WHEN excluded.tmdb_id != '' THEN excluded.tmdb_id ELSE history.tmdb_id END,
                    season=CASE WHEN excluded.season > 0 THEN excluded.season ELSE history.season END,
                    episode=CASE WHEN excluded.episode > 0 THEN excluded.episode ELSE history.episode END,
                    position_sec=CASE WHEN excluded.position_sec > 0 THEN excluded.position_sec ELSE history.position_sec END,
                    duration_sec=CASE WHEN excluded.duration_sec > 0 THEN excluded.duration_sec ELSE history.duration_sec END,
                    updated_at=excluded.updated_at,
                    profile_id=excluded.profile_id
                """,
                (
                    item_key,
                    title,
                    query,
                    poster,
                    media_type,
                    tmdb_id,
                    season,
                    episode,
                    position_sec,
                    duration_sec,
                    now,
                    pid,
                ),
            )
            c.commit()
            row = c.execute("SELECT * FROM history WHERE item_key=?", (item_key,)).fetchone()
            return _clean_row_key(dict(row), pid) if row else None
        finally:
            c.close()


def delete_history(item_key, profile_id="owner"):
    pid = normalize_profile_id(profile_id)
    raw = str(item_key or "").strip()
    sk = _scoped_key(_unscoped_key(raw, pid), pid)
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                "DELETE FROM history WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? AND (item_key=? OR item_key=? OR LOWER(title)=LOWER(?))",
                (pid, sk, raw, raw),
            )
            c.commit()
        finally:
            c.close()


def get_watchlist(limit=500):
    with _STORE_LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM watchlist ORDER BY added_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()


def upsert_watchlist(payload):
    if not isinstance(payload, dict):
        return None
    title = str(payload.get("title") or payload.get("orig") or "").strip()
    orig = str(payload.get("orig") or payload.get("original_title") or title).strip()
    query = str(payload.get("query") or payload.get("q") or orig or title).strip()
    if not title:
        return None
    media_type = str(payload.get("media_type") or payload.get("type") or "movie").strip().lower()
    if media_type not in ("movie", "tv", "anime"):
        media_type = "movie"
    cat = _infer_cat(media_type, payload.get("cat", ""))
    sub = str(payload.get("sub") or ("📺 Serie" if media_type == "tv" else ("🎌 Anime" if media_type == "anime" else "🎬 Película"))).strip()
    overview = str(payload.get("overview") or "").strip()
    tmdb_id = str(payload.get("tmdb_id") or payload.get("id") or "").strip()
    poster = str(payload.get("poster") or "").strip()
    year = str(payload.get("year") or "").strip()
    rating = str(payload.get("rating") or "").strip()
    item_key = str(payload.get("item_key") or "").strip()
    if not item_key:
        item_key = f"{media_type}:{tmdb_id}" if (tmdb_id and tmdb_id != "0") else f"{media_type}:{title.lower()}"
    now = float(payload.get("added_at") or time.time())
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                """
                INSERT INTO watchlist (
                    item_key, title, orig, query, poster, media_type, cat, sub, overview, tmdb_id, year, rating, added_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    title=excluded.title,
                    orig=CASE WHEN excluded.orig != '' THEN excluded.orig ELSE watchlist.orig END,
                    query=excluded.query,
                    poster=CASE WHEN excluded.poster != '' THEN excluded.poster ELSE watchlist.poster END,
                    cat=CASE WHEN excluded.cat != '' THEN excluded.cat ELSE watchlist.cat END,
                    sub=CASE WHEN excluded.sub != '' THEN excluded.sub ELSE watchlist.sub END,
                    overview=CASE WHEN excluded.overview != '' THEN excluded.overview ELSE watchlist.overview END,
                    year=CASE WHEN excluded.year != '' THEN excluded.year ELSE watchlist.year END,
                    rating=CASE WHEN excluded.rating != '' THEN excluded.rating ELSE watchlist.rating END,
                    added_at=excluded.added_at
                """,
                (item_key, title, orig, query, poster, media_type, cat, sub, overview, tmdb_id, year, rating, now),
            )
            c.commit()
            row = c.execute("SELECT * FROM watchlist WHERE item_key=?", (item_key,)).fetchone()
            return dict(row) if row else None
        finally:
            c.close()


def delete_watchlist(item_key="", title="", orig=""):
    k = str(item_key or "").strip()
    t = str(title or "").strip().lower()
    o = str(orig or "").strip().lower()
    with _STORE_LOCK:
        c = _conn()
        try:
            if k:
                c.execute("DELETE FROM watchlist WHERE item_key=?", (k,))
            if t:
                c.execute("DELETE FROM watchlist WHERE LOWER(title)=? OR LOWER(orig)=?", (t, t))
            if o:
                c.execute("DELETE FROM watchlist WHERE LOWER(orig)=? OR LOWER(title)=?", (o, o))
            c.commit()
        finally:
            c.close()


def get_watched_episodes(limit=600):
    with _STORE_LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT ep_key, series_title, season, episode, watched_at FROM watched_episodes ORDER BY watched_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()


def set_watched_episode(ep_key, watched=True, series_title="", season=0, episode=0):
    key = str(ep_key or "").strip().lower()
    if not key:
        return False
    with _STORE_LOCK:
        c = _conn()
        try:
            if watched:
                c.execute(
                    """
                    INSERT OR REPLACE INTO watched_episodes (ep_key, series_title, season, episode, watched_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (key, str(series_title or "").strip(), int(season or 0), int(episode or 0), time.time()),
                )
            else:
                c.execute("DELETE FROM watched_episodes WHERE ep_key=?", (key,))
            c.commit()
            return bool(watched)
        finally:
            c.close()


def get_playback_session(item_key="", query="", title="", profile_id="owner"):
    pid = normalize_profile_id(profile_id)
    k = str(item_key or "").strip()
    sk = _scoped_key(_unscoped_key(k, pid), pid) if k else ""
    q = str(query or "").strip().lower()
    t = str(title or "").strip().lower()
    with _STORE_LOCK:
        c = _conn()
        try:
            row = None
            if sk:
                row = c.execute(
                    "SELECT * FROM playback_sessions WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? AND item_key=?",
                    (pid, sk),
                ).fetchone()
            if not row and q:
                row = c.execute(
                    "SELECT * FROM playback_sessions WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? AND LOWER(query)=? ORDER BY updated_at DESC LIMIT 1",
                    (pid, q),
                ).fetchone()
            if not row and t:
                row = c.execute(
                    "SELECT * FROM playback_sessions WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? AND LOWER(title)=? ORDER BY updated_at DESC LIMIT 1",
                    (pid, t),
                ).fetchone()
            return _clean_row_key(dict(row), pid) if row else None
        finally:
            c.close()


def upsert_playback_session(payload, profile_id=None):
    if not isinstance(payload, dict):
        return None
    pid = normalize_profile_id(profile_id if profile_id is not None else payload.get("profile_id"))
    raw_key = str(payload.get("item_key") or payload.get("key") or "").strip()
    stream_magnet = str(payload.get("stream_magnet") or payload.get("url") or "").strip()
    title = str(payload.get("title") or payload.get("query") or "").strip()
    if not raw_key or not stream_magnet or not title:
        return None
    item_key = _scoped_key(_unscoped_key(raw_key, pid), pid)
    query = str(payload.get("query") or title).strip()
    stream_title = str(payload.get("stream_title") or title).strip()
    use_rd = 1 if payload.get("use_rd", True) else 0
    try:
        file_idx = int(payload.get("file_idx", -1))
    except Exception:
        file_idx = -1
    try:
        position_sec = max(0.0, float(payload.get("position_sec") or payload.get("pos") or payload.get("position") or 0))
    except Exception:
        position_sec = 0.0
    try:
        duration_sec = max(0.0, float(payload.get("duration_sec") or payload.get("dur") or payload.get("duration") or 0))
    except Exception:
        duration_sec = 0.0
    remux_mode = 1 if payload.get("remux_mode", True) else 0
    try:
        audio_idx = max(0, int(payload.get("audio_idx") or 0))
    except Exception:
        audio_idx = 0
    sub_mode = str(payload.get("sub_mode") or "none").strip().lower()
    if sub_mode not in ("none", "mkv", "ext"):
        sub_mode = "none"
    try:
        sub_mkv_idx = int(payload.get("sub_mkv_idx", -1))
    except Exception:
        sub_mkv_idx = -1
    sub_ext_url = str(payload.get("sub_ext_url") or "").strip()
    try:
        sub_delay = round(float(payload.get("sub_delay") or 0.0), 2)
    except Exception:
        sub_delay = 0.0
    try:
        sub_style_idx = max(0, int(payload.get("sub_style_idx") or 0))
    except Exception:
        sub_style_idx = 0
    try:
        playback_rate = max(0.5, min(2.5, float(payload.get("playback_rate") or 1.0)))
    except Exception:
        playback_rate = 1.0
    poster = str(payload.get("poster") or "").strip()
    media_type = str(payload.get("media_type") or payload.get("type") or "movie").strip().lower()
    if media_type not in ("movie", "tv", "anime"):
        media_type = "movie"
    tmdb_id = str(payload.get("tmdb_id") or payload.get("id") or "").strip()
    year = str(payload.get("year") or "").strip()
    try:
        season = max(0, int(payload.get("season") or 0))
    except Exception:
        season = 0
    try:
        episode = max(0, int(payload.get("episode") or 0))
    except Exception:
        episode = 0
    now = float(payload.get("updated_at") or time.time())
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                """
                INSERT INTO playback_sessions (
                    item_key, title, query, stream_magnet, stream_title, use_rd, file_idx,
                    position_sec, duration_sec, remux_mode, audio_idx, sub_mode, sub_mkv_idx,
                    sub_ext_url, sub_delay, sub_style_idx, playback_rate, updated_at,
                    profile_id, poster, media_type, tmdb_id, year, season, episode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    title=excluded.title,
                    query=excluded.query,
                    stream_magnet=excluded.stream_magnet,
                    stream_title=excluded.stream_title,
                    use_rd=excluded.use_rd,
                    file_idx=excluded.file_idx,
                    position_sec=excluded.position_sec,
                    duration_sec=CASE WHEN excluded.duration_sec > 0 THEN excluded.duration_sec ELSE playback_sessions.duration_sec END,
                    remux_mode=excluded.remux_mode,
                    audio_idx=excluded.audio_idx,
                    sub_mode=excluded.sub_mode,
                    sub_mkv_idx=excluded.sub_mkv_idx,
                    sub_ext_url=excluded.sub_ext_url,
                    sub_delay=excluded.sub_delay,
                    sub_style_idx=excluded.sub_style_idx,
                    playback_rate=excluded.playback_rate,
                    updated_at=excluded.updated_at,
                    profile_id=excluded.profile_id,
                    poster=CASE WHEN excluded.poster != '' THEN excluded.poster ELSE playback_sessions.poster END,
                    media_type=CASE WHEN excluded.media_type != '' THEN excluded.media_type ELSE playback_sessions.media_type END,
                    tmdb_id=CASE WHEN excluded.tmdb_id != '' THEN excluded.tmdb_id ELSE playback_sessions.tmdb_id END,
                    year=CASE WHEN excluded.year != '' THEN excluded.year ELSE playback_sessions.year END,
                    season=CASE WHEN excluded.season > 0 THEN excluded.season ELSE playback_sessions.season END,
                    episode=CASE WHEN excluded.episode > 0 THEN excluded.episode ELSE playback_sessions.episode END
                """,
                (
                    item_key, title, query, stream_magnet, stream_title, use_rd, file_idx,
                    position_sec, duration_sec, remux_mode, audio_idx, sub_mode, sub_mkv_idx,
                    sub_ext_url, sub_delay, sub_style_idx, playback_rate, now,
                    pid, poster, media_type, tmdb_id, year, season, episode,
                ),
            )
            pb_cnt = _PB_WRITE_COUNT.get(pid, 0) + 1
            if pb_cnt >= 20:
                _PB_WRITE_COUNT[pid] = 0
                c.execute(
                    """
                    DELETE FROM playback_sessions
                    WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ?
                      AND item_key NOT IN (
                        SELECT item_key FROM playback_sessions
                        WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ?
                        ORDER BY updated_at DESC LIMIT 120
                    )
                    """,
                    (pid, pid),
                )
            else:
                _PB_WRITE_COUNT[pid] = pb_cnt
            c.commit()
            row = c.execute("SELECT * FROM playback_sessions WHERE item_key=?", (item_key,)).fetchone()
            return _clean_row_key(dict(row), pid) if row else None
        finally:
            c.close()


def _canon_continue_group(rec):
    mt = str(rec.get("media_type") or "movie").strip().lower()
    tid = str(rec.get("tmdb_id") or "").strip()
    s = int(rec.get("season") or 0)
    e = int(rec.get("episode") or 0)
    if tid and tid != "0":
        return f"{mt}:{tid}:s{s}e{e}" if (s > 0 and e > 0) else f"{mt}:{tid}"
    t = re.sub(r"\s*\[?s\d+e\d+\]?\s*", " ", str(rec.get("title") or "").lower()).strip()
    t = re.sub(r"\s+", " ", t)
    return f"{mt}:t:{t}:s{s}e{e}" if (s > 0 and e > 0) else f"{mt}:t:{t}"


def get_continue_watching(profile_id="owner", limit=30):
    pid = normalize_profile_id(profile_id)
    with _STORE_LOCK:
        c = _conn()
        try:
            pb_rows = c.execute(
                "SELECT * FROM playback_sessions WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? ORDER BY updated_at DESC LIMIT 80",
                (pid,),
            ).fetchall()
            h_rows = c.execute(
                "SELECT * FROM history WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? ORDER BY updated_at DESC LIMIT 80",
                (pid,),
            ).fetchall()
        finally:
            c.close()

    merged = {}
    # Index history metadata by title/tmdb so playback_sessions without poster can inherit poster/tmdb_id
    hist_by_title = {}
    hist_by_tmdb = {}
    hist_clean = []
    for hr in h_rows:
        hd = _clean_row_key(dict(hr), pid)
        hist_clean.append(hd)
        tk = re.sub(r"\s+", " ", str(hd.get("title") or "").strip().lower())
        if tk and tk not in hist_by_title:
            hist_by_title[tk] = hd
        tid = str(hd.get("tmdb_id") or "").strip()
        if tid and tid != "0" and tid not in hist_by_tmdb:
            hist_by_tmdb[tid] = hd

    for pr in pb_rows:
        pd = _clean_row_key(dict(pr), pid)
        pos = float(pd.get("position_sec") or 0)
        dur = float(pd.get("duration_sec") or 0)
        if pos < 5 and dur <= 0:
            continue
        # Inherit missing poster/tmdb/season/episode from matching history entry
        tid = str(pd.get("tmdb_id") or "").strip()
        tk = re.sub(r"\s+", " ", str(pd.get("title") or "").strip().lower())
        hmatch = hist_by_tmdb.get(tid) if tid else hist_by_title.get(tk)
        if hmatch:
            if not pd.get("poster") and hmatch.get("poster"):
                pd["poster"] = hmatch["poster"]
            if not pd.get("tmdb_id") and hmatch.get("tmdb_id"):
                pd["tmdb_id"] = hmatch["tmdb_id"]
            if not pd.get("season") and hmatch.get("season"):
                pd["season"] = hmatch["season"]
            if not pd.get("episode") and hmatch.get("episode"):
                pd["episode"] = hmatch["episode"]
            if (not pd.get("media_type") or pd.get("media_type") == "movie") and hmatch.get("media_type") in ("tv", "anime"):
                pd["media_type"] = hmatch["media_type"]
        # Infer season/episode from item_key or query if still 0
        if not pd.get("season"):
            m_ep = re.search(r"s(\d+)e(\d+)", str(pd.get("item_key") or "") + " " + str(pd.get("query") or "") + " " + str(pd.get("title") or ""), re.I)
            if m_ep:
                pd["season"] = int(m_ep.group(1))
                pd["episode"] = int(m_ep.group(2))
                if pd.get("media_type") == "movie":
                    pd["media_type"] = "tv"
        # Skip completed movies (>=96% and <90s left)
        if dur > 120 and pos / dur >= 0.96 and (dur - pos) < 90:
            continue
        pd["has_session"] = bool(pd.get("stream_magnet"))
        pd["progress_pct"] = int(min(100, round((pos / dur) * 100))) if dur > 0 else 0
        gk = _canon_continue_group(pd)
        if gk not in merged or float(pd.get("updated_at") or 0) > float(merged[gk].get("updated_at") or 0):
            merged[gk] = pd

    for hd in hist_clean:
        pos = float(hd.get("position_sec") or 0)
        dur = float(hd.get("duration_sec") or 0)
        if pos < 10:
            continue
        if dur > 120 and pos / dur >= 0.96 and (dur - pos) < 90:
            continue
        gk = _canon_continue_group(hd)
        if gk in merged:
            # Fill missing poster/duration into existing session entry
            if not merged[gk].get("poster") and hd.get("poster"):
                merged[gk]["poster"] = hd["poster"]
            if float(merged[gk].get("duration_sec") or 0) <= 0 and dur > 0:
                merged[gk]["duration_sec"] = dur
                merged[gk]["progress_pct"] = int(min(100, round((float(merged[gk].get("position_sec") or 0) / dur) * 100)))
            continue
        item = {
            "item_key": hd.get("item_key") or "",
            "title": hd.get("title") or "",
            "query": hd.get("query") or hd.get("title") or "",
            "poster": hd.get("poster") or "",
            "media_type": hd.get("media_type") or "movie",
            "tmdb_id": hd.get("tmdb_id") or "",
            "year": "",
            "season": int(hd.get("season") or 0),
            "episode": int(hd.get("episode") or 0),
            "stream_magnet": "",
            "stream_title": "",
            "use_rd": 1,
            "file_idx": -1,
            "position_sec": pos,
            "duration_sec": dur,
            "remux_mode": 1,
            "audio_idx": 0,
            "sub_mode": "none",
            "sub_mkv_idx": -1,
            "sub_ext_url": "",
            "sub_delay": 0.0,
            "sub_style_idx": 0,
            "playback_rate": 1.0,
            "updated_at": float(hd.get("updated_at") or 0),
            "profile_id": pid,
            "has_session": False,
            "progress_pct": int(min(100, round((pos / dur) * 100))) if dur > 0 else 0,
        }
        merged[gk] = item

    out = sorted(merged.values(), key=lambda x: float(x.get("updated_at") or 0), reverse=True)
    return out[: max(1, int(limit or 30))]


def delete_continue_watching(item_key="", title="", profile_id="owner"):
    pid = normalize_profile_id(profile_id)
    raw = str(item_key or "").strip()
    sk = _scoped_key(_unscoped_key(raw, pid), pid) if raw else ""
    t = str(title or "").strip()
    with _STORE_LOCK:
        c = _conn()
        try:
            for tbl in ("playback_sessions", "history"):
                if raw:
                    c.execute(
                        f"DELETE FROM {tbl} WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? AND (item_key=? OR item_key=?)",
                        (pid, sk, raw),
                    )
                if t:
                    c.execute(
                        f"DELETE FROM {tbl} WHERE COALESCE(NULLIF(profile_id, ''), 'owner') = ? AND LOWER(title)=LOWER(?)",
                        (pid, t),
                    )
            c.commit()
        finally:
            c.close()


def export_user_data():
    return {
        "version": "kopstream-v21",
        "exported_at": int(time.time()),
        "history": get_history(limit=200, profile_id="owner"),
        "watchlist": get_watchlist(limit=500),
        "watched_episodes": get_watched_episodes(limit=800),
    }


def import_user_data(payload):
    if not isinstance(payload, dict):
        return {"ok": False, "imported": 0, "imported_history": 0, "imported_watchlist": 0, "imported_episodes": 0}
    ih = iw = ie = 0
    for it in payload.get("history") or []:
        if upsert_history(it, profile_id=it.get("profile_id") if isinstance(it, dict) else "owner"):
            ih += 1
    for it in payload.get("watchlist") or []:
        if upsert_watchlist(it):
            iw += 1
    for ep in payload.get("watched_episodes") or []:
        if isinstance(ep, str):
            set_watched_episode(ep, True)
            ie += 1
        elif isinstance(ep, dict) and ep.get("ep_key"):
            set_watched_episode(
                ep.get("ep_key"),
                True,
                ep.get("series_title", ""),
                ep.get("season", 0),
                ep.get("episode", 0),
            )
            ie += 1
    return {"ok": True, "imported": ih + iw + ie, "imported_history": ih, "imported_watchlist": iw, "imported_episodes": ie}

