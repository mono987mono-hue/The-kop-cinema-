import json
import os
import sqlite3
import threading
import time

from config import BASE_DIR

USER_DB_PATH = os.path.join(BASE_DIR, "kop_user_data.db")
_STORE_LOCK = threading.Lock()


def _conn():
    c = sqlite3.connect(USER_DB_PATH, timeout=5)
    c.row_factory = sqlite3.Row
    return c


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
                    updated_at REAL NOT NULL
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
                    updated_at REAL NOT NULL
                )
                """
            )
            # Safe schema migration for existing v20 SQLite databases
            existing_cols = {row[1] for row in c.execute("PRAGMA table_info(watchlist)").fetchall()}
            for col_name, col_def in (
                ("orig", "TEXT DEFAULT ''"),
                ("cat", "TEXT DEFAULT 'peliculas'"),
                ("sub", "TEXT DEFAULT ''"),
                ("overview", "TEXT DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    c.execute(f"ALTER TABLE watchlist ADD COLUMN {col_name} {col_def}")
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


def get_history(limit=60):
    with _STORE_LOCK:
        c = _conn()
        try:
            rows = c.execute(
                "SELECT * FROM history ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()


def upsert_history(payload):
    if not isinstance(payload, dict):
        return None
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
    position_sec = float(payload.get("position_sec") or payload.get("pos") or 0)
    duration_sec = float(payload.get("duration_sec") or payload.get("dur") or 0)
    item_key = str(payload.get("item_key") or "").strip()
    if not item_key:
        item_key = f"{media_type}:{tmdb_id}" if tmdb_id else f"{media_type}:{title.lower()}"
    now = float(payload.get("updated_at") or time.time())
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                """
                INSERT INTO history (
                    item_key, title, query, poster, media_type, tmdb_id,
                    season, episode, position_sec, duration_sec, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    updated_at=excluded.updated_at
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
                ),
            )
            c.commit()
            row = c.execute("SELECT * FROM history WHERE item_key=?", (item_key,)).fetchone()
            return dict(row) if row else None
        finally:
            c.close()


def delete_history(item_key):
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                "DELETE FROM history WHERE item_key=? OR LOWER(title)=LOWER(?)",
                (str(item_key), str(item_key)),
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


def get_playback_session(item_key="", query="", title=""):
    k = str(item_key or "").strip()
    q = str(query or "").strip().lower()
    t = str(title or "").strip().lower()
    with _STORE_LOCK:
        c = _conn()
        try:
            row = None
            if k:
                row = c.execute(
                    "SELECT * FROM playback_sessions WHERE item_key=?", (k,)
                ).fetchone()
            if not row and q:
                row = c.execute(
                    "SELECT * FROM playback_sessions WHERE LOWER(query)=? ORDER BY updated_at DESC LIMIT 1",
                    (q,),
                ).fetchone()
            if not row and t:
                row = c.execute(
                    "SELECT * FROM playback_sessions WHERE LOWER(title)=? ORDER BY updated_at DESC LIMIT 1",
                    (t,),
                ).fetchone()
            return dict(row) if row else None
        finally:
            c.close()


def upsert_playback_session(payload):
    if not isinstance(payload, dict):
        return None
    item_key = str(payload.get("item_key") or "").strip()
    stream_magnet = str(payload.get("stream_magnet") or "").strip()
    title = str(payload.get("title") or payload.get("query") or "").strip()
    if not item_key or not stream_magnet or not title:
        return None
    query = str(payload.get("query") or title).strip()
    stream_title = str(payload.get("stream_title") or title).strip()
    use_rd = 1 if payload.get("use_rd", True) else 0
    try:
        file_idx = int(payload.get("file_idx", -1))
    except Exception:
        file_idx = -1
    try:
        position_sec = max(0.0, float(payload.get("position_sec") or 0))
    except Exception:
        position_sec = 0.0
    try:
        duration_sec = max(0.0, float(payload.get("duration_sec") or 0))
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
    now = float(payload.get("updated_at") or time.time())
    with _STORE_LOCK:
        c = _conn()
        try:
            c.execute(
                """
                INSERT INTO playback_sessions (
                    item_key, title, query, stream_magnet, stream_title, use_rd, file_idx,
                    position_sec, duration_sec, remux_mode, audio_idx, sub_mode, sub_mkv_idx,
                    sub_ext_url, sub_delay, sub_style_idx, playback_rate, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    updated_at=excluded.updated_at
                """,
                (
                    item_key, title, query, stream_magnet, stream_title, use_rd, file_idx,
                    position_sec, duration_sec, remux_mode, audio_idx, sub_mode, sub_mkv_idx,
                    sub_ext_url, sub_delay, sub_style_idx, playback_rate, now,
                ),
            )
            c.execute(
                """
                DELETE FROM playback_sessions WHERE item_key NOT IN (
                    SELECT item_key FROM playback_sessions ORDER BY updated_at DESC LIMIT 120
                )
                """
            )
            c.commit()
            row = c.execute("SELECT * FROM playback_sessions WHERE item_key=?", (item_key,)).fetchone()
            return dict(row) if row else None
        finally:
            c.close()


def export_user_data():
    return {
        "version": "kopstream-v21",
        "exported_at": int(time.time()),
        "history": get_history(limit=200),
        "watchlist": get_watchlist(limit=500),
        "watched_episodes": get_watched_episodes(limit=800),
    }


def import_user_data(payload):
    if not isinstance(payload, dict):
        return {"ok": False, "imported": 0, "imported_history": 0, "imported_watchlist": 0, "imported_episodes": 0}
    ih = iw = ie = 0
    for it in payload.get("history") or []:
        if upsert_history(it):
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
