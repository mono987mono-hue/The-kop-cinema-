import concurrent.futures
import datetime
import gzip
import json
import logging
import os
import re
import socket
import threading
import time
import unicodedata
import urllib.parse
import uuid

from flask import Flask, Response, jsonify, redirect, render_template, render_template_string, request, send_from_directory

import config as cfg
from config import (
    BASE_DIR,
    GLOBAL_EXECUTOR,
    GROQ_API_KEY,
    GROQ_MODEL,
    HEADERS,
    LATAM_ADDONS_CACHE_LOCK,
    MIRROR_BENCH,
    PENDING_SEARCHES,
    REAL_DEBRID_API_KEY,
    SEARCH_CACHE,
    SEARCH_CACHE_LOCK,
    SESSION,
    SOURCE_DIAG,
    TMDB_API_KEY,
    disk_cache_get,
    disk_cache_set,
    get_node_script_path,
    kop_cache_get,
    kop_cache_set,
    pending_searches_lock,
    sanitize_magnet,
)
from rd_stream import (
    rd_download as _rd_download_handler,
    rd_proxy as _rd_proxy_handler,
    rd_stream as _rd_stream_handler,
    stream_start as _stream_start_handler,
    tv_audio as _tv_audio_handler,
    tv_direct as _tv_direct_handler,
    tv_direct_sub as _tv_direct_sub_handler,
    tv_hls_cleanup as _tv_hls_cleanup,
    tv_hls_file as _tv_hls_file_handler,
    tv_hls_start as _tv_hls_start_handler,
    tv_live_state as _tv_live_state_handler,
    tv_probe as _tv_probe_handler,
    tv_remux as _tv_remux_handler,
)
import scrapers
from scrapers import (
    ADDON_LATAM_BASE,
    KOP_ADDONS_FILE,
    LAT_ADD_BASE,
    LATAM_ADDONS_CACHE,
    VAULT_CACHE_FILE,
    VAULT_MEM_LIST,
    VAULT_SEEDS_FILE,
    _extract_tmdb_extra,
    _fetch_actor_data_cached,
    _fetch_tmdb_suggest_cached,
    _init_vault_mem,
    add_custom_addons_bulk,
    apply_unified_ranks,
    deduplicate_by_infohash,
    delete_custom_addon,
    extract_magnet_from_detail,
    fetch_cached_subtitle_bytes,
    fetch_yts_subtitles,
    filter_clean_results,
    get_active_dontorrent,
    get_all_addons,
    get_custom_addons,
    get_enabled_custom_addons,
    get_movie_metadata,
    import_custom_addons,
    is_builtin_addon_enabled,
    is_hash_or_magnet_infringing,
    probe_stremio_addon,
    rename_custom_addon,
    reorder_all_addons,
    reorder_custom_addons,
    reset_addon_order,
    search_addon_latam,
    search_cinecalidad,
    search_custom_stremio_addon,
    search_debrid_media_manager,
    search_lat_add,
    search_nyaa,
    search_thepiratebay,
    search_torrentio,
    search_yts,
    toggle_any_addon,
    toggle_custom_addon,
)
from user_store import (
    delete_continue_watching,
    delete_history,
    delete_watchlist,
    export_user_data,
    get_continue_watching,
    get_history,
    get_playback_session,
    get_watched_episodes,
    get_watchlist,
    import_user_data,
    normalize_profile_id,
    set_watched_episode,
    upsert_history,
    upsert_playback_session,
    upsert_watchlist,
)

logging.getLogger("werkzeug").setLevel(logging.ERROR)

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)

# Backward compatibility alias (fixes old rERROR_BLOCKED_HTML NameError)
with open(os.path.join(BASE_DIR, "templates", "blocked.html"), "r", encoding="utf-8") as _bf:
    ERROR_BLOCKED_HTML = _bf.read()


@app.after_request
def compress_response(response):
    # Cache static CSS/JS/MP3 aggressively on mobile Chrome
    if request.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=86400")
    accept_encoding = request.headers.get("Accept-Encoding", "")
    if (
        "gzip" in accept_encoding
        and response.status_code == 200
        and not response.direct_passthrough
        and "Content-Encoding" not in response.headers
    ):
        ctype = response.headers.get("Content-Type", "").lower()
        if any(t in ctype for t in ("text/", "json", "javascript", "xml", "css")) or not ctype:
            data = response.get_data()
            if len(data) > 512:
                # Level 1 is 3-5x faster on ARM mobile Termux CPUs with ~90% of level 6 ratio
                response.set_data(gzip.compress(data, compresslevel=1))
                response.headers["Content-Encoding"] = "gzip"
                response.headers["Vary"] = "Accept-Encoding"
                response.headers["Content-Length"] = len(response.data)
    return response


@app.template_filter("clean_title")
def _clean_card_title_filter(title, source=""):
    from markupsafe import Markup, escape as _esc
    raw = str(title or "").strip()
    if not raw:
        return ""
    t = raw
    # Strip redundant leading [⚡ Directo], [[...] ...], or stray "LatinoBox 1080p]" prefixes
    t = re.sub(r"^\s*\[\s*\[[^\]]*\]\s*", "", t)
    t = re.sub(r"^\s*\[(?:⚡\s*Directo|Directo|Stream Directo|TorBox|TB\+?)\]\s*", "", t, flags=re.I)
    # Strip stray unmatched closing-bracket prefix like "LatinoBox 1080p] "
    t = re.sub(r"^\s*[^\[\]\n]{1,42}\]\s*", "", t)
    if source:
        src_clean = re.sub(r"[⚡✨🔥⭐·•|]+", " ", str(source)).strip()
        src_base = src_clean.split()[0] if src_clean else ""
        for cand in (src_clean, src_base):
            if cand and len(cand) >= 3:
                t = re.sub(r"^\s*\[\s*" + re.escape(cand) + r"[^\]]*\]\s*", "", t, flags=re.I)
                t = re.sub(r"^\s*" + re.escape(cand) + r"\s*(?:1080p|2160p|720p|4K)?\s*(?:\]|\||-|·|:)+\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*[\]\|\-·:]+\s*", "", t).strip()
    if not t:
        t = raw

    # Split into main filename + structured metadata lines (Stremio-style readability)
    parts = [p.strip() for p in re.split(r"\s*\|\s*|\n+", t) if p.strip()]
    if not parts:
        return _esc(t)

    main_line = parts[0]
    meta_lines = []
    for seg in parts[1:]:
        # Remove redundant "⚙️ AddonName" token inside metadata since addon is shown bottom-right
        seg_clean = re.sub(r"(?:\s*[•·]\s*)?⚙️\s*[^•·|]+", "", seg).strip(" •·-")
        if not seg_clean:
            continue
        seg_clean = re.sub(r"\s*•\s*", " · ", seg_clean)
        # Merge very short adjacent audio/codec segments onto previous tech line for clean density
        if meta_lines and len(seg_clean) <= 18 and len(meta_lines[-1]) <= 36 and not seg_clean.startswith("🌐"):
            meta_lines[-1] = meta_lines[-1] + " · " + seg_clean
        else:
            meta_lines.append(seg_clean)

    out = f'<span class="kop-tt-main">{_esc(main_line)}</span>'
    if meta_lines:
        out += '<div class="kop-tt-meta-wrap">' + "".join(
            f'<div class="kop-tt-meta">{_esc(ml)}</div>' for ml in meta_lines[:3]
        ) + "</div>"
    return Markup(out)


DIRECT_CARD_TEMPLATE = """
{% for r in items %}
{% set src_lbl = r.source or 'Directo' %}
<div class="torrent-card kop-stremio-card {% if r.is_multi %}highlight-multi{% endif %}" data-source="{{ src_lbl }}" data-addon-rank="{{ r.addon_rank if r.addon_rank is defined else 950 }}" data-direct="{{ 'true' if r.is_direct_http else 'false' }}" data-multi="{{ 'true' if r.is_multi else 'false' }}" data-latino="{{ 'true' if r.is_latino else 'false' }}" data-quality="{{ r.quality }}" data-instant="{{ 'true' if r.instant_rd else 'false' }}" data-is4k="{{ 'true' if r.is_4k_hdr else 'false' }}" data-hdr="{{ r.hdr_tag or '' }}" data-sizemb="{{ r.size_mb or 0 }}" data-seeds="{{ r.seeds_int or 0 }}" data-codec="{{ r.codec or '' }}">
  <div class="torrent-title">{{ r.title | clean_title(src_lbl) }}</div>
  <div class="kop-sc-specs">
    <div class="kop-sc-specs-left">
      {% if r.quality %}<span class="kop-spec-qual">{{ r.quality }}</span>{% endif %}
      {% if r.hdr_tag %}<span class="kop-spec-hdr">{{ r.hdr_tag }}</span>{% endif %}
      {% if r.source_tag %}<span class="kop-spec-src{% if r.source_tag == 'Remux' %} is-remux{% endif %}">{{ r.source_tag }}</span>{% endif %}
      {% if r.codec %}<span>{{ r.codec|upper }}</span>{% endif %}
      {% if r.bit_tag and not r.hdr_tag %}<span class="kop-spec-bit">{{ r.bit_tag }}</span>{% endif %}
      {% if r.audio %}<span class="{% if r.is_latino %}kop-spec-lat{% elif r.is_multi %}kop-spec-multi{% endif %}">{{ r.audio }}</span>{% endif %}
      {% if r.size and r.size not in ('N/A', 'Directo', 'Stream Directo') %}<span class="kop-num">{{ r.size }}</span>{% endif %}
      {% if not r.is_direct_http and r.seeds and 'Directo' not in (r.seeds|string) and 'Línea' not in (r.seeds|string) %}<span class="kop-num">{{ r.seeds }} seeds</span>{% endif %}
    </div>
    <span class="kop-sc-source">{{ src_lbl }}</span>
  </div>
  <div class="actions-row">
    {% if r.detail_url.startswith('magnet:') %}
      {% if r.instant_rd %}
      <a class="btn-open kop-act-rd" href="/rd_download?hash={{ r.hash }}&magnet={{ r.detail_url | urlencode }}" target="_blank">⚡ RD</a>
      <a class="btn-open kop-act-sec" href="{{ r.detail_url }}">🧲 Magnet</a>
      {% else %}
      <a class="btn-open kop-act-sec" href="{{ r.detail_url }}">🧲 Abrir</a>
      {% endif %}
    {% elif r.is_direct_http %}
      <a class="btn-open kop-act-sec" href="{{ r.detail_url }}" target="_blank">🔗 Enlace</a>
    {% else %}
      <a class="btn-open kop-act-sec" href="/play?url={{ r.detail_url | urlencode }}&source={{ r.source }}">🔗 Abrir</a>
    {% endif %}
    {% if subtitles %}
    <button type="button" class="btn-sub-toggle kop-act-sec" onclick="toggleSubs('{{ section_prefix }}-{{ start_idx + loop.index0 }}')">🌩️ Yify ({{ subtitles|length }})</button>
    {% endif %}
    <button type="button" class="btn-subdivx kop-act-sec" onclick="openSubdivxWithCopy('{{ sub_query }}')">🔍 SubDivX</button>
  </div>
  {% if subtitles %}
  <div id="subs-{{ section_prefix }}-{{ start_idx + loop.index0 }}" class="sub-vertical-menu">
    <div style="font-size:0.75rem; color:#fde68a; margin-bottom:8px; font-weight:bold;">
      Subtítulos en Español disponibles para esta película:
    </div>
    {% for s in subtitles %}
    <div class="sub-item-card">
      <div class="sub-item-header">
        <span class="sub-item-uploader">Uploader: {{ s.uploader }}</span>
        <div style="display:flex;gap:5px;"><button type="button" class="sub-dl-btn" style="border:none;cursor:pointer;background:#e5b828;color:#0a0907;" onclick="kopSelectSub('/sub_dl?url={{ s.link | urlencode }}', this)">🎯 Usar en Video</button><a class="sub-dl-btn" href="/sub_dl?url={{ s.link | urlencode }}" title="Descarga directa de subtítulo .SRT">Descargar .SRT</a></div>
      </div>
      <div class="sub-item-version">{{ s.version }}</div>
    </div>
    {% endfor %}
  </div>
  {% endif %}
</div>
{% endfor %}
"""

def render_direct_cards_html(items, sub_query, subtitles, start_idx=1, section_prefix="direct"):
    return render_template_string(DIRECT_CARD_TEMPLATE, items=items, sub_query=sub_query, subtitles=subtitles, start_idx=start_idx, section_prefix=section_prefix)


def _compute_next_episode(q, req_type, req_id):
    ep_m = re.search(r"(.*?)\b[sS](\d+)[eE](\d+)\b", q or "")
    if not ep_m:
        return 0, 0, "", "", "", ""
    base_title = ep_m.group(1).strip()
    s_num = int(ep_m.group(2))
    e_num = int(ep_m.group(3))
    next_tag = f"S{s_num:02d}E{e_num + 1:02d}"
    next_q = f"{base_title} {next_tag}".strip()
    params = {"q": next_q, "type": req_type or "tv", "picked": "1"}
    if req_id:
        params["tmdb_id"] = req_id
    next_url = "/?" + urllib.parse.urlencode(params)

    prev_url = ""
    prev_tag = ""
    if e_num > 1:
        prev_tag = f"S{s_num:02d}E{e_num - 1:02d}"
        prev_params = {"q": f"{base_title} {prev_tag}".strip(), "type": req_type or "tv", "picked": "1"}
        if req_id:
            prev_params["tmdb_id"] = req_id
        prev_url = "/?" + urllib.parse.urlencode(prev_params)

    return s_num, e_num, next_url, next_tag, prev_url, prev_tag


def _quality_tiebreak(item):
    t = f" {item.get('title', '')} {item.get('name', '')} {item.get('codec', '')} ".lower()
    is_dv = bool(re.search(r"(?:^|[\s.\-_\[\(])(dv|dovi)(?:$|[\s.\-_\]\)])|dolby[\s.\-_]*vision", t))
    has_hdr10 = bool(re.search(r"(?:^|[\s.\-_\[\(])(hdr10\+?|hdr|hlg)(?:$|[\s.\-_\]\)])", t))
    if is_dv and not has_hdr10:
        return 1  # DV-only (Profile 5) renders purple/green in Chrome web player
    is_10bit = bool(re.search(r"(?:10[\s.\-_]?bit|hevc|x265|h\.?265|hdr10)", t))
    return -1 if is_10bit else 0


def _sort_direct_items(items):
    def _k(item):
        try:
            rank = int(item.get("addon_rank", 950))
        except Exception:
            rank = 950
        prio = item.get("priority", 4)
        q_tb = _quality_tiebreak(item)
        try:
            seeds = -int(str(item.get("seeds", 0)).replace(",", "").strip())
        except Exception:
            seeds = 0
        return (rank, prio, q_tb, seeds)
    items.sort(key=_k)
    return items


def _sort_dmm_items(items):
    def _k(x):
        try:
            rank = int(x.get("addon_rank", 950))
        except Exception:
            rank = 950
        return (rank, 0 if x.get("instant_rd") else 1, x.get("priority", 4), _quality_tiebreak(x))
    items.sort(key=_k)
    return items


def _sort_nyaa_items(items):
    def _k(item):
        try:
            sd = int(str(item.get("seeds", 0)).replace(",", "").strip())
        except Exception:
            sd = 0
        return (0 if sd > 0 else 1, item.get("match_tier", 1), item.get("priority", 3), -sd)
    items.sort(key=_k)
    return items


@app.route("/actor/<int:person_id>")
def actor_page(person_id):
    data = _fetch_actor_data_cached(person_id)
    if not data or not data.get("person"):
        return redirect("/")
    items = list(data.get("items") or [])
    return render_template(
        "actor.html",
        person=data["person"],
        items=items,
        movies_count=sum(1 for x in items if x.get("media_type") == "movie"),
        series_count=sum(1 for x in items if x.get("media_type") == "tv"),
    )


@app.route("/api/kop/vault")
def api_kop_vault():
    if not scrapers.VAULT_MEM_LIST:
        _init_vault_mem()
    # Unify SQLite watchlist with legacy vault seeds (SQLite entries appear first, deduplicated)
    unified = []
    seen = set()
    for w in get_watchlist(limit=500):
        t_low = (w.get("title") or "").strip().lower()
        o_low = (w.get("orig") or t_low).strip().lower()
        if not t_low:
            continue
        seen.add(t_low)
        seen.add(o_low)
        unified.append({
            "id": w.get("tmdb_id") or 0,
            "item_key": w.get("item_key") or "",
            "title": w.get("title") or "",
            "orig": w.get("orig") or w.get("query") or w.get("title") or "",
            "poster": w.get("poster") or "",
            "year": w.get("year") or "",
            "rating": w.get("rating") or "8.0",
            "overview": w.get("overview") or "",
            "type": w.get("media_type") or "movie",
            "cat": w.get("cat") or ("series" if w.get("media_type") == "tv" else "peliculas"),
            "sub": w.get("sub") or ("📺 Serie" if w.get("media_type") == "tv" else "🎬 Mi Lista"),
            "from_sqlite": True,
        })
    for x in scrapers.VAULT_MEM_LIST:
        t_low = (x.get("title") or "").strip().lower()
        o_low = (x.get("orig") or t_low).strip().lower()
        if t_low in seen or o_low in seen:
            continue
        seen.add(t_low)
        unified.append(x)
    return jsonify({"items": unified, "count": len(unified)})


@app.route("/api/kop/vault/add", methods=["POST"])
def api_kop_vault_add():
    d = request.get_json(silent=True) or {}
    saved = upsert_watchlist(d)
    if not saved:
        return jsonify({"ok": False, "error": "Título requerido"}), 400
    return jsonify({"ok": True, "item": saved})


@app.route("/api/kop/vault/remove", methods=["POST"])
def api_kop_vault_remove():
    d = request.get_json(silent=True) or {}
    t = (d.get("title") or "").strip().lower()
    orig = (d.get("orig") or "").strip().lower()
    item_key = (d.get("item_key") or "").strip()
    if not t and not orig and not item_key:
        return jsonify({"ok": False})
    delete_watchlist(item_key=item_key, title=t, orig=orig)
    scrapers.VAULT_MEM_LIST = [
        x
        for x in scrapers.VAULT_MEM_LIST
        if (x.get("title") or "").strip().lower() != t
        and (x.get("orig") or "").strip().lower() != orig
    ]
    try:
        with open(VAULT_CACHE_FILE, "w", encoding="utf-8") as vf:
            json.dump(scrapers.VAULT_MEM_LIST, vf, ensure_ascii=False)
    except Exception:
        pass
    try:
        if os.path.exists(VAULT_SEEDS_FILE):
            with open(VAULT_SEEDS_FILE, "r", encoding="utf-8") as sf:
                seeds = json.load(sf)
            seeds = [s for s in seeds if s.get("q", "").strip().lower() not in (t, orig)]
            with open(VAULT_SEEDS_FILE, "w", encoding="utf-8") as sf:
                json.dump(seeds, sf, ensure_ascii=False)
    except Exception:
        pass
    return jsonify({"ok": True, "count": len(scrapers.VAULT_MEM_LIST)})


def _req_profile_id(payload=None):
    raw = (
        request.headers.get("X-Kop-Profile")
        or request.args.get("profile")
        or (payload.get("profile_id") if isinstance(payload, dict) else "")
        or "owner"
    )
    return normalize_profile_id(raw)


@app.route("/api/kop/history", methods=["GET", "POST", "DELETE"])
def api_kop_history():
    if request.method == "GET":
        pid = _req_profile_id()
        return jsonify({"ok": True, "profile": pid, "items": get_history(profile_id=pid)})
    if request.method == "DELETE":
        pid = _req_profile_id()
        key = request.args.get("key", "").strip()
        if key:
            delete_history(key, profile_id=pid)
        return jsonify({"ok": True})
    payload = request.get_json(silent=True) or {}
    pid = _req_profile_id(payload)
    saved = upsert_history(payload, profile_id=pid)
    return jsonify({"ok": bool(saved), "profile": pid, "item": saved})


@app.route("/api/kop/playback", methods=["GET", "POST"])
def api_kop_playback():
    if request.method == "GET":
        pid = _req_profile_id()
        key = request.args.get("key", "").strip()
        q = request.args.get("q", "").strip()
        t = request.args.get("title", "").strip()
        item = get_playback_session(item_key=key, query=q, title=t, profile_id=pid)
        return jsonify({"ok": True, "profile": pid, "item": item})
    payload = request.get_json(silent=True) or {}
    pid = _req_profile_id(payload)
    saved = upsert_playback_session(payload, profile_id=pid)
    return jsonify({"ok": bool(saved), "profile": pid, "item": saved})


@app.route("/api/kop/continue", methods=["GET", "DELETE"])
def api_kop_continue():
    pid = _req_profile_id()
    if request.method == "DELETE":
        key = request.args.get("key", "").strip()
        title = request.args.get("title", "").strip()
        if key or title:
            delete_continue_watching(item_key=key, title=title, profile_id=pid)
        return jsonify({"ok": True, "profile": pid})
    try:
        lim = max(1, min(60, int(request.args.get("limit", "30"))))
    except Exception:
        lim = 30
    items = get_continue_watching(profile_id=pid, limit=lim)
    return jsonify({"ok": True, "profile": pid, "items": items})


@app.route("/api/kop/watchlist", methods=["GET", "POST", "DELETE"])
def api_kop_watchlist():
    if request.method == "GET":
        return jsonify({"ok": True, "items": get_watchlist()})
    if request.method == "DELETE":
        key = request.args.get("key", "").strip()
        title = request.args.get("title", "").strip()
        if key or title:
            delete_watchlist(item_key=key, title=title)
        return jsonify({"ok": True})
    payload = request.get_json(silent=True) or {}
    saved = upsert_watchlist(payload)
    return jsonify({"ok": bool(saved), "item": saved})


@app.route("/api/kop/watched_episodes", methods=["GET", "POST"])
def api_kop_watched_episodes():
    if request.method == "GET":
        items = get_watched_episodes()
        return jsonify({"ok": True, "items": items, "keys": [x["ep_key"] for x in items]})
    d = request.get_json(silent=True) or {}
    ep_key = (d.get("ep_key") or "").strip().lower()
    if not ep_key:
        return jsonify({"ok": False}), 400
    watched = bool(d.get("watched", True))
    state = set_watched_episode(
        ep_key,
        watched=watched,
        series_title=d.get("series_title", ""),
        season=d.get("season", 0),
        episode=d.get("episode", 0),
    )
    return jsonify({"ok": True, "ep_key": ep_key, "watched": state})


@app.route("/api/kop/user/export")
def api_kop_user_export():
    data = export_user_data()
    data["version"] = "kopstream-v23"
    data["custom_addons"] = get_custom_addons(include_urls=True)
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        mimetype="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="kopstream_backup.json"'},
    )


@app.route("/api/kop/user/import", methods=["POST"])
def api_kop_user_import():
    payload = request.get_json(silent=True) or {}
    res = import_user_data(payload)
    added_addons = import_custom_addons(payload.get("custom_addons") or [])
    if added_addons:
        res["imported"] = int(res.get("imported", 0)) + added_addons
        res["custom_addons"] = added_addons
        with SEARCH_CACHE_LOCK:
            SEARCH_CACHE.clear()
    return jsonify(res)


@app.route("/api/kop/mirrors")
def api_kop_mirrors():
    return jsonify({"ok": True, "mirrors": MIRROR_BENCH.snapshot()})


@app.route("/api/status")
def api_status():
    from rd_stream import PROBE_LRU_CACHE, TV_SESSIONS
    import config as _cfg

    engines = {
        "tmdb": bool(TMDB_API_KEY),
        "real_debrid": bool(REAL_DEBRID_API_KEY),
        "groq": bool(GROQ_API_KEY),
        "groq_model": GROQ_MODEL,
    }
    webstreamr_local = False
    try:
        wr = SESSION.get("http://127.0.0.1:51546/manifest.json", timeout=0.45)
        webstreamr_local = (wr.status_code == 200)
    except Exception:
        webstreamr_local = False
    mirrors = MIRROR_BENCH.snapshot()
    mirrors["dontorrent"] = get_active_dontorrent() or "-"
    lan_ip = _get_lan_ip()
    with TV_CAST_LOCK:
        tv_seen = float(TV_CAST_STATE.get("tv_last_seen") or 0)
        tv_connected = (time.time() - tv_seen) < 12.0
        tv_now = dict(TV_CAST_STATE.get("report") or {})
    return jsonify({
        "ok": True,
        "version": "v50.27",
        "sources": SOURCE_DIAG.snapshot(),
        "mirrors": mirrors,
        "keys": engines,
        "engines": engines,
        "webstreamr_local": webstreamr_local,
        "lan_ip": lan_ip,
        "tv_url": f"http://{lan_ip}:5000/tv",
        "tv_connected": tv_connected,
        "tv_report": tv_now,
        "custom_addons_count": len(get_enabled_custom_addons()),
        "caches": {
            "ffmpeg_sessions": len(TV_SESSIONS),
            "probe_cache": len(PROBE_LRU_CACHE),
        },
    })


@app.route("/api/kop/intro")
def api_kop_intro():
    tmdb_id = re.sub(r"[^0-9]", "", request.args.get("tmdb_id", "").strip())
    imdb_id = request.args.get("imdb_id", "").strip()
    media_type = (request.args.get("type", "movie") or "movie").strip().lower()
    season = request.args.get("season", "").strip()
    episode = request.args.get("episode", "").strip()
    ck = f"{media_type}:{tmdb_id}:{imdb_id}:s{season}:e{episode}"
    cached = disk_cache_get("intro", ck, max_age=86400)
    if cached is not None:
        return jsonify(cached)

    intro = None
    outro = None

    def _query_theintrodb():
        if not tmdb_id:
            return None, None
        try:
            url = f"https://api.theintrodb.org/v1/media?tmdb_id={tmdb_id}"
            if media_type == "tv" and season and episode:
                url += f"&season={int(season)}&episode={int(episode)}"
            r = SESSION.get(url, headers=HEADERS, timeout=2.8)
            if r.status_code != 200:
                return None, None
            jd = r.json() or {}
            in_obj, out_obj = None, None
            in_list = jd.get("intro") or []
            if isinstance(in_list, list) and in_list:
                seg = in_list[0]
                st = (seg.get("start_ms") or 0) / 1000.0
                en = (seg.get("end_ms") or 0) / 1000.0
                if en - st >= 10:
                    in_obj = {"start": round(st, 1), "end": round(en, 1), "source": "theintrodb"}
            out_list = jd.get("outro") or jd.get("credits") or []
            if isinstance(out_list, list) and out_list:
                seg = out_list[0]
                st = (seg.get("start_ms") or 0) / 1000.0
                en = (seg.get("end_ms") or 0) / 1000.0
                if en - st >= 10:
                    out_obj = {"start": round(st, 1), "end": round(en, 1), "source": "theintrodb"}
            return in_obj, out_obj
        except Exception:
            return None, None

    def _query_aniskip():
        if media_type != "tv" or not episode:
            return None, None
        try:
            ep_n = int(episode)
            if ep_n <= 0:
                return None, None
        except Exception:
            return None, None
        mal_id = None
        try:
            if imdb_id and imdb_id.startswith("tt"):
                ar = SESSION.get(f"https://arm.haglund.dev/api/v2/imdb?id={urllib.parse.quote(imdb_id)}", headers=HEADERS, timeout=2.2)
                if ar.status_code == 200:
                    arr = ar.json()
                    if isinstance(arr, list) and arr and arr[0].get("myanimelist"):
                        mal_id = arr[0]["myanimelist"]
            elif tmdb_id:
                ar = SESSION.get(f"https://arm.haglund.dev/api/v2/themoviedb?id={tmdb_id}", headers=HEADERS, timeout=2.2)
                if ar.status_code == 200:
                    arr = ar.json()
                    if isinstance(arr, list) and arr and arr[0].get("myanimelist"):
                        mal_id = arr[0]["myanimelist"]
            if not mal_id:
                return None, None
            sr = SESSION.get(f"https://api.aniskip.com/v2/skip-times/{mal_id}/{ep_n}?types=op&types=ed&episodeLength=0", headers=HEADERS, timeout=2.5)
            if sr.status_code != 200:
                return None, None
            sd = sr.json() or {}
            in_obj, out_obj = None, None
            for item in (sd.get("results") or []):
                iv = item.get("interval") or {}
                st = float(iv.get("startTime") or 0)
                en = float(iv.get("endTime") or 0)
                st_type = str(item.get("skipType") or "").lower()
                if en - st < 10:
                    continue
                if st_type == "op" and not in_obj:
                    in_obj = {"start": round(st, 1), "end": round(en, 1), "source": "aniskip"}
                elif st_type == "ed" and not out_obj:
                    out_obj = {"start": round(st, 1), "end": round(en, 1), "source": "aniskip"}
            return in_obj, out_obj
        except Exception:
            return None, None

    f_tidb = GLOBAL_EXECUTOR.submit(_query_theintrodb)
    f_ani = GLOBAL_EXECUTOR.submit(_query_aniskip)
    try:
        i1, o1 = f_tidb.result(timeout=3.2)
        if i1:
            intro = i1
        if o1:
            outro = o1
    except Exception:
        pass
    try:
        i2, o2 = f_ani.result(timeout=3.2)
        if i2 and not intro:
            intro = i2
        if o2 and not outro:
            outro = o2
    except Exception:
        pass

    res = {"ok": True, "intro": intro, "outro": outro}
    disk_cache_set("intro", ck, res, max_entries=240)
    return jsonify(res)


VALID_TV_GENRES = {
    '10759', '16', '35', '80', '99', '18', '10751', '10762',
    '9648', '10763', '10764', '10765', '10766', '10767', '10768', '37',
}
VALID_MOVIE_GENRES = {
    '28', '12', '16', '35', '80', '99', '18', '10751', '14', '36',
    '27', '10402', '9648', '10749', '878', '10770', '53', '10752', '37',
}
TV_GENRE_MAP_PRIMARY = {
    '28': '10759',        # Acción -> Action & Adventure
    '12': '10759',        # Aventura -> Action & Adventure
    '878': '10765',       # Sci-Fi -> Sci-Fi & Fantasy
    '14': '10765',        # Fantasía -> Sci-Fi & Fantasy
    '10752': '10768',     # Bélica -> War & Politics
    '53': '9648',         # Suspenso/Thriller -> Mystery (TMDB TV has no genre 53)
    '27': '9648,10765',   # Terror/Horror -> Mystery + Sci-Fi & Fantasy (TMDB TV has no genre 27)
    '10749': '18',        # Romance -> Drama
    '36': '10768',        # Historia -> War & Politics
    '10402': '99',        # Música -> Documentary
    '10770': '18',        # Película de TV -> Drama
}
TV_GENRE_MAP_RELAXED = {
    '53': '9648|80',      # Suspenso relajado -> Mystery OR Crime
    '27': '9648|10765',   # Terror relajado -> Mystery OR Sci-Fi & Fantasy
    '10749': '18|10766',  # Romance relajado -> Drama OR Soap
    '36': '10768|99|18',  # Historia relajado -> War & Politics OR Documentary OR Drama
    '10402': '10764|99',  # Música relajado -> Reality OR Documentary
}
MOVIE_GENRE_MAP = {
    '10759': '28|12',
    '10765': '878|14',
    '10768': '10752',
    '10762': '10751',
    '10766': '18',
    '10764': '99',
    '10763': '99',
    '10767': '35',
}


def _normalize_discover_genres(raw_genre, tmdb_type, relaxed=False):
    raw = str(raw_genre or '').strip()
    if not raw or raw == 'all':
        return ''
    valid_set = VALID_TV_GENRES if tmdb_type == 'tv' else VALID_MOVIE_GENRES
    g_map = dict(TV_GENRE_MAP_PRIMARY) if tmdb_type == 'tv' else dict(MOVIE_GENRE_MAP)
    if tmdb_type == 'tv' and relaxed:
        g_map.update(TV_GENRE_MAP_RELAXED)

    sep = '|' if ('|' in raw and ',' not in raw) else ','
    parts = [p.strip() for p in re.split(r'[,|]', raw) if p.strip()]
    mapped = []
    for tok in parts:
        rep = g_map.get(tok, tok)
        if rep not in mapped:
            mapped.append(rep)
    if not mapped:
        return ''
    joined = sep.join(mapped)
    # Filter individual numeric tokens to ensure every ID is valid for target TMDB endpoint
    out_and = []
    for and_part in joined.split(','):
        or_clean = []
        for or_tok in and_part.split('|'):
            t = or_tok.strip()
            if t in valid_set and t not in or_clean:
                or_clean.append(t)
        if or_clean:
            clause = '|'.join(or_clean)
            if clause not in out_and:
                out_and.append(clause)
    return ','.join(out_and)


def _merge_genre_clauses(clauses):
    merged = []
    for cl in clauses:
        if not cl:
            continue
        for part in str(cl).split(','):
            p = part.strip()
            if p and p not in merged:
                merged.append(p)
    return ','.join(merged)


def _build_discover_tmdb_params(args_dict, relaxed_level=0, today=None):
    if today is None:
        today = datetime.date.today()
    today_iso = today.isoformat()
    recent_90d = (today - datetime.timedelta(days=90)).isoformat()

    content_type = str(args_dict.get('type', 'movie') or 'movie').strip().lower()
    media_type_hint = str(args_dict.get('media_type', '') or '').strip().lower()
    catalog = str(args_dict.get('catalog', 'popular') or 'popular').strip().lower()
    genre_id = str(args_dict.get('genre', '') or '').strip()
    provider_id = str(args_dict.get('provider', '') or '').strip()
    year_from = str(args_dict.get('year_from', '') or '').strip()
    year_to = str(args_dict.get('year_to', '') or '').strip()
    min_rating = str(args_dict.get('min_rating', '') or '').strip()
    sort_override = str(args_dict.get('sort', '') or '').strip().lower()
    person_id = str(args_dict.get('person_id', '') or '').strip()

    # Priority rule: if Series/TV (or anime/kdrama) is active, ALWAYS lock tmdb_type='tv'
    tmdb_type = 'tv' if (
        content_type in ('tv', 'series', 'anime', 'kdrama') or media_type_hint in ('tv', 'series')
    ) else 'movie'

    params = {}
    genre_clauses = []
    is_relaxed = relaxed_level >= 1

    if content_type == 'anime':
        genre_clauses.append('16')
        params['with_original_language'] = 'ja'
    elif content_type == 'kdrama':
        params['with_original_language'] = 'ko'
    elif content_type == 'docu':
        genre_clauses.append('99')
    elif content_type == 'animation':
        genre_clauses.append('16')
    elif content_type == 'spanish':
        params['with_original_language'] = 'es'
    elif content_type == 'scifi':
        genre_clauses.append(_normalize_discover_genres('878|14', tmdb_type, relaxed=is_relaxed))
    elif content_type == 'horror':
        genre_clauses.append(_normalize_discover_genres('27|53', tmdb_type, relaxed=is_relaxed))
    elif content_type == 'classic_cinema':
        df_cc = 'primary_release_date' if tmdb_type == 'movie' else 'first_air_date'
        params[f'{df_cc}.lte'] = '1999-12-31' if tmdb_type == 'movie' else '2005-12-31'
        params['vote_count.gte'] = '100'
    elif content_type == 'action':
        genre_clauses.append(_normalize_discover_genres('28|12', tmdb_type, relaxed=is_relaxed))
    elif content_type == 'comedy':
        genre_clauses.append('35')

    norm_user_genre = _normalize_discover_genres(genre_id, tmdb_type, relaxed=is_relaxed)
    if norm_user_genre:
        genre_clauses.append(norm_user_genre)

    if catalog == 'family_favorites':
        genre_clauses.append('10751')

    merged_genres = _merge_genre_clauses(genre_clauses)
    if merged_genres:
        params['with_genres'] = merged_genres

    # For TV Suspense/Horror/Crime/Mystery/Romance, keep Kids/News/Talk out unless relaxed>=2
    if (
        tmdb_type == 'tv'
        and relaxed_level < 2
        and content_type != 'anime'
        and genre_id in ('53', '27', '80', '9648', '10749')
        and '16' not in merged_genres.split(',')
        and '10751' not in merged_genres.split(',')
    ):
        params['without_genres'] = '10762,10763,10767'

    # Watch provider & region (fallback to US on relaxed_level >= 2 for richer TV catalogs)
    watch_region = 'MX'
    if provider_id in ('15', '386'):
        watch_region = 'US'
    elif provider_id in ('149', '63'):
        watch_region = 'ES'
    if provider_id and provider_id != 'all':
        if relaxed_level >= 2 and watch_region == 'MX':
            watch_region = 'US'
        params['with_watch_providers'] = provider_id
        params['watch_region'] = watch_region

    # Only pass with_people to /discover/movie (TMDB /discover/tv ignores it; handled via tv_credits)
    if person_id and tmdb_type == 'movie':
        params['with_people'] = person_id

    date_field = 'primary_release_date' if tmdb_type == 'movie' else 'first_air_date'

    # 1) Apply catalog filters first (separate from sort_override so sort never erases catalog!)
    if catalog == 'top_rated':
        params['sort_by'] = 'vote_average.desc'
        params['vote_count.gte'] = '30' if relaxed_level >= 1 else ('120' if tmdb_type == 'tv' else '300')
    elif catalog == 'now_playing':
        if relaxed_level < 2:
            if tmdb_type == 'movie':
                params['with_release_type'] = '2|3'
                params['primary_release_date.gte'] = recent_90d
                params['primary_release_date.lte'] = today_iso
            else:
                params['air_date.gte'] = recent_90d
                params['air_date.lte'] = today_iso
        params['sort_by'] = 'popularity.desc'
    elif catalog == 'new':
        params[f'{date_field}.lte'] = today_iso
        params['sort_by'] = f'{date_field}.desc'
        params['vote_count.gte'] = '3' if relaxed_level >= 1 else '15'
    elif catalog == 'classics':
        params[f'{date_field}.lte'] = '1999-12-31' if tmdb_type == 'movie' else '2005-12-31'
        params['vote_average.gte'] = '7.0' if relaxed_level >= 1 else '7.5'
        params['vote_count.gte'] = '30' if relaxed_level >= 1 else ('150' if tmdb_type == 'tv' else '400')
        params['sort_by'] = 'vote_average.desc'
    elif catalog == 'hidden_gems':
        params['vote_average.gte'] = '7.2' if relaxed_level >= 1 else '7.6'
        params['vote_count.gte'] = '20' if relaxed_level >= 1 else '80'
        if relaxed_level < 2:
            params['vote_count.lte'] = '900'
        params['sort_by'] = 'vote_average.desc'
    elif catalog == 'most_voted':
        params['sort_by'] = 'vote_count.desc'
    elif catalog == 'blockbusters':
        params['sort_by'] = 'revenue.desc' if tmdb_type == 'movie' else 'vote_count.desc'
    elif catalog == 'family_favorites':
        params['sort_by'] = 'popularity.desc'
    elif catalog == 'upcoming':
        if tmdb_type == 'movie':
            params['primary_release_date.gte'] = today_iso
        else:
            params['air_date.gte'] = today_iso
        params['sort_by'] = 'popularity.desc'
    else:
        params['sort_by'] = 'popularity.desc'

    # 2) Explicit user year range cleanly replaces conflicting catalog date bounds
    has_explicit_year = False
    if year_from.isdigit() and len(year_from) == 4:
        has_explicit_year = True
        params.pop('air_date.gte', None)
        params.pop('air_date.lte', None)
        params.pop('with_release_type', None)
        params[f'{date_field}.gte'] = f'{year_from}-01-01'
        if f'{date_field}.lte' in params and params[f'{date_field}.lte'] < params[f'{date_field}.gte']:
            params.pop(f'{date_field}.lte', None)
    if year_to.isdigit() and len(year_to) == 4:
        has_explicit_year = True
        params.pop('air_date.gte', None)
        params.pop('air_date.lte', None)
        params.pop('with_release_type', None)
        params[f'{date_field}.lte'] = f'{year_to}-12-31'
        if f'{date_field}.gte' in params and params[f'{date_field}.gte'] > params[f'{date_field}.lte']:
            params.pop(f'{date_field}.gte', None)

    # 3) Explicit user minimum rating
    if min_rating:
        try:
            mr = float(min_rating)
            if 0 < mr <= 10:
                params['vote_average.gte'] = f'{mr:.1f}'
                params['vote_count.gte'] = '10' if relaxed_level >= 1 else '30'
        except Exception:
            pass

    # 4) Explicit user sort override ONLY changes sort_by (preserves active catalog & filters!)
    if sort_override == 'year_desc':
        params['sort_by'] = f'{date_field}.desc'
        if relaxed_level < 2:
            params.setdefault('vote_count.gte', '10')
    elif sort_override == 'year_asc':
        params['sort_by'] = f'{date_field}.asc'
        if relaxed_level < 2:
            params.setdefault('vote_count.gte', '15')
    elif sort_override == 'rating_desc':
        params['sort_by'] = 'vote_average.desc'
        if relaxed_level < 2:
            params['vote_count.gte'] = '25' if relaxed_level >= 1 else ('60' if tmdb_type == 'tv' else '120')

    # On relaxed_level >= 2, drop vote_count floors if not explicitly needed so niche combos load
    if relaxed_level >= 2 and not has_explicit_year:
        params.pop('vote_count.gte', None)
        params.pop('vote_count.lte', None)
    elif relaxed_level >= 2:
        params.pop('vote_count.gte', None)

    return tmdb_type, params


def _discover_tv_by_person(person_id, args_dict, page_num=1):
    """TMDB /discover/tv ignores with_people; use /person/{id}/tv_credits and apply all active filters."""
    try:
        r = SESSION.get(
            f"https://api.themoviedb.org/3/person/{urllib.parse.quote(person_id)}/tv_credits?api_key={TMDB_API_KEY}&language=es-MX",
            headers=HEADERS,
            timeout=6.0,
        )
        if r.status_code != 200:
            return [], 1
        raw = (r.json().get('cast') or []) + (r.json().get('crew') or [])
    except Exception:
        return [], 1

    genre_id = str(args_dict.get('genre', '') or '').strip()
    content_type = str(args_dict.get('type', 'tv') or 'tv').strip().lower()
    year_from = str(args_dict.get('year_from', '') or '').strip()
    year_to = str(args_dict.get('year_to', '') or '').strip()
    min_rating = str(args_dict.get('min_rating', '') or '').strip()
    sort_override = str(args_dict.get('sort', '') or '').strip().lower()

    req_genre_str = _normalize_discover_genres(genre_id, 'tv', relaxed=True)
    req_genre_sets = []
    if content_type == 'anime':
        req_genre_sets.append({'16'})
    if req_genre_str:
        for and_cl in req_genre_str.split(','):
            req_genre_sets.append({t.strip() for t in and_cl.split('|') if t.strip()})
    req_lang = 'ja' if content_type == 'anime' else ('ko' if content_type == 'kdrama' else '')

    try:
        min_r = float(min_rating) if min_rating else 0.0
    except Exception:
        min_r = 0.0

    seen = set()
    rows = []
    for row in raw:
        tid = row.get('id')
        if not tid or tid in seen:
            continue
        seen.add(tid)
        title = row.get('name') or row.get('title') or ''
        if not title:
            continue
        if req_lang and row.get('original_language') != req_lang:
            continue
        g_ids = {str(g) for g in (row.get('genre_ids') or [])}
        if req_genre_sets and not all((g_ids & gs) for gs in req_genre_sets):
            continue
        rel = row.get('first_air_date') or ''
        yr = rel[:4] if len(rel) >= 4 else ''
        if year_from.isdigit() and len(year_from) == 4 and (not yr or yr < year_from):
            continue
        if year_to.isdigit() and len(year_to) == 4 and (not yr or yr > year_to):
            continue
        vote = float(row.get('vote_average') or 0)
        if min_r > 0 and vote < min_r:
            continue
        rows.append(row)

    if sort_override == 'year_desc':
        rows.sort(key=lambda x: (x.get('first_air_date') or ''), reverse=True)
    elif sort_override == 'year_asc':
        rows.sort(key=lambda x: (x.get('first_air_date') or '9999'))
    elif sort_override == 'rating_desc':
        rows.sort(key=lambda x: (float(x.get('vote_average') or 0), float(x.get('vote_count') or 0)), reverse=True)
    else:
        rows.sort(key=lambda x: (float(x.get('popularity') or 0), float(x.get('vote_count') or 0)), reverse=True)

    per_page = 20
    total_pages = max(1, (len(rows) + per_page - 1) // per_page)
    chunk = rows[(page_num - 1) * per_page : page_num * per_page]
    items = []
    for row in chunk:
        p_path = row.get('poster_path')
        rel = row.get('first_air_date') or ''
        items.append({
            'id': row.get('id'),
            'title': row.get('name') or row.get('title') or '',
            'original_title': row.get('original_name') or row.get('name') or '',
            'poster': f"https://image.tmdb.org/t/p/w500{p_path}" if p_path else '',
            'year': rel[:4] if rel else '',
            'rating': round(float(row.get('vote_average') or 0), 1),
            'overview': row.get('overview') or 'Sin sinopsis disponible.',
            'type': 'tv',
        })
    return items, total_pages


@app.route('/api/kop/discover')
def api_kop_discover():
    content_type = request.args.get('type', 'movie').strip()
    media_type_hint = request.args.get('media_type', '').strip()
    catalog = request.args.get('catalog', 'popular').strip()
    genre_id = request.args.get('genre', '').strip()
    provider_id = request.args.get('provider', '').strip()
    year_from = request.args.get('year_from', '').strip()
    year_to = request.args.get('year_to', '').strip()
    min_rating = request.args.get('min_rating', '').strip()
    sort_override = request.args.get('sort', '').strip()
    person_q = request.args.get('person', '').strip()

    # Optional actor / director filter
    person_id = ""
    if person_q:
        pk = f"person_id_{person_q.lower()}"
        person_id = kop_cache_get(pk, 3600) or ""
        if not person_id:
            try:
                pr = SESSION.get(
                    f"https://api.themoviedb.org/3/search/person?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(person_q)}",
                    headers=HEADERS,
                    timeout=4.0,
                )
                if pr.status_code == 200:
                    p_res = pr.json().get("results") or []
                    if p_res and p_res[0].get("id"):
                        person_id = str(p_res[0]["id"])
                        kop_cache_set(pk, person_id)
            except Exception:
                pass

    page_str = request.args.get('page', '1').strip()
    try:
        page_num = max(1, min(100, int(page_str)))
    except Exception:
        page_num = 1

    args_dict = {
        'type': content_type,
        'media_type': media_type_hint,
        'catalog': catalog,
        'genre': genre_id,
        'provider': provider_id,
        'year_from': year_from,
        'year_to': year_to,
        'min_rating': min_rating,
        'sort': sort_override,
        'person_id': person_id,
    }
    tmdb_type, _ = _build_discover_tmdb_params(args_dict, relaxed_level=0)

    cache_key = (
        f"kop_disc_v2_{tmdb_type}_{catalog}_{genre_id}_{provider_id}_{content_type}_"
        f"{year_from}_{year_to}_{min_rating}_{sort_override}_{person_id}_p{page_num}"
    )
    cached = kop_cache_get(cache_key)
    if cached and cached.get('results') and not cached.get('is_backup'):
        return jsonify(cached)

    items = []
    total_pages = 1
    tmdb_ok = False
    t0 = time.time()

    if tmdb_type == 'tv' and person_id:
        items, total_pages = _discover_tv_by_person(person_id, args_dict, page_num=page_num)
        tmdb_ok = bool(items)
        SOURCE_DIAG.record("TMDB TV Person", tmdb_ok, (time.time() - t0) * 1000, len(items))
    else:
        tried_urls = set()
        max_relax = 2 if page_num == 1 else 1
        for relax_lvl in range(0, max_relax + 1):
            _, params_dict = _build_discover_tmdb_params(args_dict, relaxed_level=relax_lvl)
            q_parts = [f"{k}={urllib.parse.quote(str(v), safe='|,.-')}" for k, v in params_dict.items() if str(v) != '']
            url = f"https://api.themoviedb.org/3/discover/{tmdb_type}?api_key={TMDB_API_KEY}&language=es-MX&page={page_num}&include_adult=false"
            if q_parts:
                url += "&" + "&".join(q_parts)
            if url in tried_urls:
                continue
            tried_urls.add(url)
            try:
                r = SESSION.get(url, headers=HEADERS, timeout=8.0)
                if r.status_code == 200:
                    data = r.json()
                    total_pages = data.get('total_pages', 1)
                    parsed = []
                    for row in data.get('results', []):
                        p_path = row.get('poster_path')
                        title = row.get('title') or row.get('name') or ''
                        rel_date = row.get('release_date') or row.get('first_air_date') or ''
                        year = rel_date[:4] if rel_date else ''
                        vote = row.get('vote_average') or 0
                        if title:
                            parsed.append({
                                'id': row.get('id'),
                                'title': title,
                                'original_title': row.get('original_title') or row.get('original_name') or title,
                                'poster': f"https://image.tmdb.org/t/p/w500{p_path}" if p_path else '',
                                'year': year,
                                'rating': round(vote, 1),
                                'overview': row.get('overview') or 'Sin sinopsis disponible.',
                                'type': tmdb_type,
                            })
                    if parsed:
                        items = parsed
                        tmdb_ok = True
                        SOURCE_DIAG.record("TMDB Discover", True, (time.time() - t0) * 1000, len(items))
                        break
                    else:
                        SOURCE_DIAG.record("TMDB Discover", False, (time.time() - t0) * 1000, 0, f"Empty lvl {relax_lvl}")
                else:
                    SOURCE_DIAG.record("TMDB Discover", False, (time.time() - t0) * 1000, 0, f"HTTP {r.status_code}")
                    break
            except Exception as e:
                SOURCE_DIAG.record("TMDB Discover", False, (time.time() - t0) * 1000, 0, str(e))
                print(f"[Kop Discover Error] {e}")
                break

    used_backup = False
    if not items and page_num == 1 and not person_q and not year_from and not year_to and not min_rating:
        used_backup = True
        backup_list = [
            {'id': 533535, 'title': 'Deadpool & Wolverine', 'original_title': 'Deadpool & Wolverine', 'poster': 'https://image.tmdb.org/t/p/w500/8cdWjvZQUExUUTzyp4t6EDMubfO.jpg', 'year': '2024', 'rating': 7.7, 'overview': 'Un apático Wade Wilson se afana en la vida civil tras dejar atrás sus días como Deadpool.', 'type': 'movie'},
            {'id': 558449, 'title': 'Gladiator II', 'original_title': 'Gladiator II', 'poster': 'https://image.tmdb.org/t/p/w500/2cxhvwyEwRlysAmRH4iodkvo0z5.jpg', 'year': '2024', 'rating': 6.8, 'overview': 'Años después de presenciar la muerte del admirado héroe Máximo, Lucio debe entrar en el Coliseo.', 'type': 'movie'},
            {'id': 693134, 'title': 'Dune: Parte Dos', 'original_title': 'Dune: Part Two', 'poster': 'https://image.tmdb.org/t/p/w500/8b8R8l88Qje9dn9OE8PY05Nxl1X.jpg', 'year': '2024', 'rating': 8.2, 'overview': 'Paul Atreides se une a Chani y a los Fremen mientras busca venganza.', 'type': 'movie'},
            {'id': 1022789, 'title': 'Del revés 2 (Inside Out 2)', 'original_title': 'Inside Out 2', 'poster': 'https://image.tmdb.org/t/p/w500/vpnVM9B6NMmQpWeZvzLvDESb2QY.jpg', 'year': '2024', 'rating': 7.6, 'overview': 'La sede central en la mente de Riley sufre una repentina demolición para nuevas emociones.', 'type': 'movie'},
            {'id': 945961, 'title': 'Alien: Romulus', 'original_title': 'Alien: Romulus', 'poster': 'https://image.tmdb.org/t/p/w500/b33nnKl1GSFbao8l3urDDgr4YxF.jpg', 'year': '2024', 'rating': 7.2, 'overview': 'Jóvenes colonizadores espaciales se enfrentan a la forma de vida más aterradora del universo.', 'type': 'movie'},
            {'id': 872585, 'title': 'Oppenheimer', 'original_title': 'Oppenheimer', 'poster': 'https://image.tmdb.org/t/p/w500/ncKCQVJelvfnR2q9hV5k0tq8b1p.jpg', 'year': '2023', 'rating': 8.1, 'overview': 'La historia del físico J. Robert Oppenheimer y el Proyecto Manhattan.', 'type': 'movie'},
            {'id': 569094, 'title': 'Spider-Man: Cruzando el Multiverso', 'original_title': 'Spider-Man: Across the Spider-Verse', 'poster': 'https://image.tmdb.org/t/p/w500/8j58iPlW987114v97P6E4J9p9d5.jpg', 'year': '2023', 'rating': 8.4, 'overview': 'Miles Morales emprende una aventura épica a través del Multiverso.', 'type': 'movie'},
            {'id': 1034541, 'title': 'Terrifier 3', 'original_title': 'Terrifier 3', 'poster': 'https://image.tmdb.org/t/p/w500/ju10W5ga264n82rC3L5fQ5h4G4U.jpg', 'year': '2024', 'rating': 6.8, 'overview': 'Art the Clown regresa para sembrar el terror en víspera navideña.', 'type': 'movie'},
            {'id': 124364, 'title': 'FROM', 'original_title': 'From', 'poster': 'https://image.tmdb.org/t/p/w500/uV85s8Q0vC2g4X6cK8uH7f6V1yS.jpg', 'year': '2022', 'rating': 8.2, 'overview': 'Un pueblo de pesadilla atrapa a todos los que entran en él mientras criaturas nocturnas acechan en el bosque.', 'type': 'tv'},
            {'id': 95396, 'title': 'Severance', 'original_title': 'Severance', 'poster': 'https://image.tmdb.org/t/p/w500/pPHpeI2X1qEd1CS1SeyrdhZ4qnT.jpg', 'year': '2022', 'rating': 8.4, 'overview': 'Mark lidera un equipo de oficina cuyos recuerdos laborales y personales han sido separados quirúrgicamente.', 'type': 'tv'},
            {'id': 70523, 'title': 'Dark', 'original_title': 'Dark', 'poster': 'https://image.tmdb.org/t/p/w500/apbrbWs8M9lyOpJYU5WXrpFbk1Z.jpg', 'year': '2017', 'rating': 8.4, 'overview': 'La desaparición de dos niños en un pueblo alemán destapa un oscuro secreto que abarca cuatro generaciones.', 'type': 'tv'},
            {'id': 194764, 'title': 'El Pingüino (The Penguin)', 'original_title': 'The Penguin', 'poster': 'https://image.tmdb.org/t/p/w500/smGv2E7c191a7AilzM1w7a45Xh5.jpg', 'year': '2024', 'rating': 8.5, 'overview': 'Tras la caída del imperio de Falcone, Oz Cobb busca dominar el submundo criminal de Gotham City.', 'type': 'tv'},
            {'id': 94605, 'title': 'Arcane', 'original_title': 'Arcane', 'poster': 'https://image.tmdb.org/t/p/w500/fqldf2t8ztc9aiwn397rDit3QgL.jpg', 'year': '2024', 'rating': 8.7, 'overview': 'Dos hermanas luchan en bandos opuestos de una guerra tecnológica y mágica entre Piltóver y Zaun.', 'type': 'tv'},
            {'id': 126308, 'title': 'Shōgun', 'original_title': 'Shōgun', 'poster': 'https://image.tmdb.org/t/p/w500/7O4iVfOMQmdCSxhOg1WnzG1AgYT.jpg', 'year': '2024', 'rating': 8.5, 'overview': 'En el Japón feudal de 1600, Lord Yoshii Toranaga lucha por su supervivencia frente a sus enemigos.', 'type': 'tv'},
            {'id': 1396, 'title': 'Breaking Bad', 'original_title': 'Breaking Bad', 'poster': 'https://image.tmdb.org/t/p/w500/ztkUQFLlC19CCMYHW9o1zWhJRNq.jpg', 'year': '2008', 'rating': 8.9, 'overview': 'Un profesor de química diagnosticado con cáncer comienza a fabricar metanfetamina para asegurar el futuro de su familia.', 'type': 'tv'},
            {'id': 66732, 'title': 'Stranger Things', 'original_title': 'Stranger Things', 'poster': 'https://image.tmdb.org/t/p/w500/49WJfeN0moxb9IPfGn8AIqMGskD.jpg', 'year': '2016', 'rating': 8.6, 'overview': 'Tras la desaparición de un niño, un pueblo destapa un misterio que involucra experimentos secretos y fuerzas sobrenaturales.', 'type': 'tv'},
        ]
        # STRICT isolation: Series backup ONLY returns TV series; Movie backup ONLY returns movies!
        items = [x for x in backup_list if x.get('type') == tmdb_type]

    payload = {
        'results': items,
        'page': page_num,
        'has_more': len(items) >= 12 and page_num < total_pages,
        'total_pages': total_pages,
        'is_backup': used_backup,
        'media_type': tmdb_type,
    }
    # Never poison cache with temporary TMDB errors or fallback backup_list
    if tmdb_ok and items and not used_backup:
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
    if not tid and q:
        try:
            q_base = re.sub(r'\bs\d+e\d+\b', '', q, flags=re.I).strip()
            if q_base:
                sr = SESSION.get(f"https://api.themoviedb.org/3/search/tv?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(q_base)}", headers=HEADERS, timeout=4)
                if sr.status_code == 200 and sr.json().get('results'):
                    tid = str(sr.json()['results'][0].get('id', ''))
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

    # Only cache valid TMDB details (never cache empty {} on temporary errors)
    if data_out and data_out.get('id'):
        kop_cache_set(cache_key, data_out)
    return jsonify(data_out)

@app.route('/api/suggest')
def api_suggest():
    q = request.args.get('q', '').strip()
    if not q or len(q) < 2:
        return jsonify({'suggestions': []})
    res = _fetch_tmdb_suggest_cached(q.lower())
    return jsonify({'suggestions': list(res)})

def _jarvis_tmdb_context(q_str, tmdb_id="", media_type=""):
    q_clean = re.sub(r"\bs\d+e\d+\b", "", q_str or "", flags=re.I).strip() or (q_str or "Película")
    tid_in = re.sub(r"[^0-9]", "", str(tmdb_id or "").strip())
    mt_in = str(media_type or "").strip().lower()
    if mt_in not in ("movie", "tv"):
        mt_in = ""
    ck = f"jarvis_dna_v2_{mt_in}_{tid_in or q_clean.lower()}"
    cached_ctx = kop_cache_get(ck, max_age_seconds=1800)
    if cached_ctx and isinstance(cached_ctx, dict) and cached_ctx.get("_from_tmdb"):
        return cached_ctx

    ctx = {
        "tmdb_id": tid_in, "media_type": mt_in or "movie",
        "title": q_str, "orig": q_str, "year": str(datetime.date.today().year),
        "poster": "", "duration": "Por confirmar", "director": "No disponible",
        "cast": "Reparto en actualización", "cast_items": [], "overview": "",
        "genres": "", "genre_list": [], "keywords": [], "rating": "8.0",
        "budget": "", "revenue": "", "tagline": "", "curiosity": "",
        "similar": [], "saga": [], "saga_items": [], "_from_tmdb": False
    }
    try:
        mtype, tid = mt_in, tid_in
        if not tid:
            r = SESSION.get(
                f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(q_clean)}",
                headers=HEADERS, timeout=4.0
            )
            items = [x for x in (r.json().get("results", []) if r.status_code == 200 else []) if x.get("media_type") in ("movie", "tv")]
            if not items:
                return ctx
            it = items[0]
            mtype = it.get("media_type", "movie")
            tid = str(it.get("id") or "")
        if not tid:
            return ctx
        if not mtype:
            mtype = "movie"

        dr = SESSION.get(
            f"https://api.themoviedb.org/3/{mtype}/{tid}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=credits,keywords,recommendations,similar",
            headers=HEADERS, timeout=4.5
        )
        if dr.status_code != 200:
            return ctx
        d = dr.json()
        ctx["tmdb_id"] = str(tid)
        ctx["media_type"] = mtype
        ctx["title"] = d.get("title") or d.get("name") or q_str
        ctx["orig"] = d.get("original_title") or d.get("original_name") or ctx["title"]
        rel = d.get("release_date") or d.get("first_air_date") or ""
        ctx["year"] = rel[:4] if rel else ""
        src_year = int(ctx["year"]) if ctx["year"].isdigit() else 2020
        ctx["poster"] = f"https://image.tmdb.org/t/p/w185{d['poster_path']}" if d.get("poster_path") else ""
        ctx["overview"] = d.get("overview") or "Sin sinopsis oficial registrada aún."
        ctx["rating"] = f"{d.get('vote_average', 0):.1f}"
        genre_objs = [g for g in (d.get("genres") or []) if g.get("id") and g.get("name")]
        src_genre_ids = {int(g["id"]) for g in genre_objs}
        ctx["genre_list"] = [g["name"] for g in genre_objs]
        ctx["genres"] = ", ".join(ctx["genre_list"])

        kw_raw = d.get("keywords") or {}
        kw_list = kw_raw.get("keywords") or kw_raw.get("results") or []
        kw_objs = [k for k in kw_list if k.get("id") and k.get("name")][:10]
        ctx["keywords"] = [k["name"] for k in kw_objs[:8]]
        top_kw_ids = [str(k["id"]) for k in kw_objs[:5]]

        if mtype == "movie":
            rt = d.get("runtime") or 0
            ctx["duration"] = f"{rt // 60}h {rt % 60}m ({rt} min)" if rt > 0 else "Por confirmar"
        else:
            ns, ne = d.get("number_of_seasons", 1), d.get("number_of_episodes", 1)
            ert = (d.get("episode_run_time") or [45])[0]
            ctx["duration"] = f"{ns} Temp · {ne} Eps (~{ert} min/ep)"

        cr = d.get("credits", {})
        dir_objs = [c for c in cr.get("crew", []) if c.get("job") == "Director" and c.get("id")]
        if not dir_objs and d.get("created_by"):
            dir_objs = [c for c in d.get("created_by", []) if c.get("id")]
        ctx["director"] = ", ".join([c.get("name", "") for c in dir_objs[:2] if c.get("name")]) or "Dirección confirmada"
        primary_dir_id = dir_objs[0]["id"] if dir_objs else None

        cast_arr = []
        cast_items = []
        for c in cr.get("cast", [])[:8]:
            nm, ch, cid = c.get("name", ""), c.get("character", ""), c.get("id")
            if not nm:
                continue
            cast_arr.append(f"{nm} ({ch})" if ch else nm)
            cast_items.append({
                "id": cid,
                "name": nm,
                "role": ch[:34] if ch else "",
                "photo": f"https://image.tmdb.org/t/p/w185{c['profile_path']}" if c.get("profile_path") else ""
            })
        if cast_arr:
            ctx["cast"] = ", ".join(cast_arr[:6])
            ctx["cast_items"] = cast_items

        bud, rev = d.get("budget") or 0, d.get("revenue") or 0
        tag = (d.get("tagline") or "").strip()
        ctx["tagline"] = tag
        if bud > 0:
            ctx["budget"] = f"${bud/1e6:.0f}M USD"
        if rev > 0:
            ctx["revenue"] = f"${rev/1e6:.0f}M USD"
        parts_cur = [f"Título original: '{ctx['orig']}' ({ctx['year']})."]
        if tag:
            parts_cur.append(f"Lema: «{tag}».")
        if ctx["budget"]:
            parts_cur.append(f"Presupuesto: {ctx['budget']}.")
        if ctx["revenue"]:
            parts_cur.append(f"Taquilla: {ctx['revenue']}.")
        ctx["curiosity"] = " ".join(parts_cur)

        # Parallel extra pools: Saga Collection + Same-Keyword DNA Discover + Same-Director Filmography
        saga_ids = set()
        col = d.get("belongs_to_collection")

        def _fetch_col():
            if not (col and col.get("id")):
                return []
            try:
                cr_col = SESSION.get(f"https://api.themoviedb.org/3/collection/{col['id']}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=3.0)
                if cr_col.status_code == 200:
                    pts = cr_col.json().get("parts", [])
                    pts.sort(key=lambda x: x.get("release_date") or "9999")
                    return pts
            except Exception:
                pass
            return []

        def _fetch_dna_discover():
            if not top_kw_ids and not src_genre_ids:
                return []
            try:
                params = f"api_key={TMDB_API_KEY}&language=es-MX&sort_by=vote_average.desc&vote_count.gte=120"
                if top_kw_ids:
                    params += "&with_keywords=" + urllib.parse.quote("|".join(top_kw_ids))
                if src_genre_ids:
                    params += "&with_genres=" + urllib.parse.quote(",".join(str(g) for g in list(src_genre_ids)[:2]))
                rd = SESSION.get(f"https://api.themoviedb.org/3/discover/{mtype}?{params}", headers=HEADERS, timeout=3.2)
                if rd.status_code == 200:
                    return rd.json().get("results") or []
            except Exception:
                pass
            return []

        def _fetch_dir_works():
            if not primary_dir_id:
                return []
            try:
                rw = SESSION.get(f"https://api.themoviedb.org/3/person/{primary_dir_id}/combined_credits?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=3.0)
                if rw.status_code == 200:
                    crew = rw.json().get("crew") or []
                    return [x for x in crew if x.get("job") in ("Director", "Creator") and x.get("media_type") in ("movie", "tv") and (x.get("vote_count") or 0) >= 40]
            except Exception:
                pass
            return []

        f_col = GLOBAL_EXECUTOR.submit(_fetch_col)
        f_dna = GLOBAL_EXECUTOR.submit(_fetch_dna_discover)
        f_dir = GLOBAL_EXECUTOR.submit(_fetch_dir_works)

        try:
            pts = f_col.result(timeout=3.2) or []
            for p in pts:
                if p.get("id"):
                    saga_ids.add(str(p["id"]))
                if p.get("title"):
                    py = (p.get("release_date") or "")[:4]
                    ctx["saga"].append(f"{p['title']} ({py})" if py else p["title"])
                    ctx["saga_items"].append({
                        "tmdb_id": str(p.get("id") or ""),
                        "media_type": "movie",
                        "title": p["title"],
                        "year": py,
                        "poster": f"https://image.tmdb.org/t/p/w185{p['poster_path']}" if p.get("poster_path") else "",
                        "is_current": str(p.get("id") or "") == str(tid),
                    })
        except Exception:
            pass

        dna_pool = []
        dir_pool = []
        try:
            dna_pool = f_dna.result(timeout=3.4) or []
        except Exception:
            pass
        try:
            dir_pool = f_dir.result(timeout=3.4) or []
        except Exception:
            pass

        # Build multi-signal candidate table
        cands = {}

        def _ingest(lst, signal_key, default_mt=mtype):
            for rank_i, rc in enumerate(lst[:24]):
                cid = str(rc.get("id") or "")
                rt_title = (rc.get("title") or rc.get("name") or "").strip()
                if not cid or not rt_title or cid == str(tid):
                    continue
                if cid in saga_ids:
                    continue
                c = cands.get(cid)
                if not c:
                    ry = (rc.get("release_date") or rc.get("first_air_date") or "")[:4]
                    c = {
                        "tmdb_id": cid,
                        "media_type": rc.get("media_type") or default_mt,
                        "title": rt_title,
                        "year": ry or "",
                        "rating": round(float(rc.get("vote_average") or 0), 1),
                        "votes": int(rc.get("vote_count") or 0),
                        "popularity": float(rc.get("popularity") or 0),
                        "poster": f"https://image.tmdb.org/t/p/w185{rc['poster_path']}" if rc.get("poster_path") else "",
                        "genre_ids": set(int(g) for g in (rc.get("genre_ids") or []) if str(g).isdigit()),
                        "overview": (rc.get("overview") or "").strip(),
                        "signals": {},
                    }
                    cands[cid] = c
                if signal_key not in c["signals"]:
                    c["signals"][signal_key] = rank_i

        _ingest(d.get("recommendations", {}).get("results") or [], "rec")
        _ingest(d.get("similar", {}).get("results") or [], "sim")
        _ingest(dna_pool, "dna")
        _ingest(dir_pool, "dir")

        scored = []
        for c in cands.values():
            sigs = c["signals"]
            score = 48.0
            tags = []
            if "rec" in sigs:
                score += max(18.0, 28.0 - sigs["rec"] * 0.6)
            if "sim" in sigs:
                score += max(10.0, 16.0 - sigs["sim"] * 0.4)
            if "dir" in sigs:
                score += 22.0
                tags.append("🎬 Mismo director")
            if "dna" in sigs:
                score += 18.0
                tags.append("🧬 Mismo ADN")

            if src_genre_ids and c["genre_ids"]:
                inter = len(src_genre_ids & c["genre_ids"])
                union = len(src_genre_ids | c["genre_ids"]) or 1
                jacc = inter / union
                score += jacc * 16.0
                if inter >= 2 and "🧬 Mismo ADN" not in tags:
                    tags.append("🎯 Géneros afines")

            if c["rating"] >= 7.6 and c["votes"] >= 150:
                score += 8.0
            elif c["rating"] >= 6.8:
                score += 4.0
            elif c["rating"] > 0 and c["rating"] < 5.8:
                score -= 12.0

            if c["year"].isdigit() and abs(int(c["year"]) - src_year) <= 12:
                score += 4.0

            is_hidden_gem = (c["rating"] >= 7.2 and c["votes"] >= 80 and c["popularity"] < 55)
            if is_hidden_gem:
                tags.append("💎 Joya oculta")

            match_pct = int(max(72, min(99, round(score))))
            ov = c["overview"] or "Comparte atmósfera, ADN temático y tono narrativo con la obra analizada."
            if len(ov) > 138:
                ov = ov[:135].rsplit(" ", 1)[0] + "..."

            scored.append({
                "tmdb_id": c["tmdb_id"],
                "media_type": c["media_type"],
                "title": c["title"],
                "year": c["year"] or "Cine",
                "rating": c["rating"],
                "poster": c["poster"],
                "match": match_pct,
                "reason": ov,
                "tags": tags[:3],
                "is_dir": "dir" in sigs,
                "is_dna": ("dna" in sigs) or ("rec" in sigs and "sim" in sigs),
                "is_gem": is_hidden_gem,
            })

        scored.sort(key=lambda x: (x["match"], x["rating"]), reverse=True)
        ctx["similar"] = scored[:16]
        ctx["_from_tmdb"] = True
        kop_cache_set(ck, ctx)
    except Exception as e:
        print("[Jarvis TMDB Context Warn]", e)
    return ctx


def _ask_jarvis_free_ai(sys_msg, usr_msg, history=None):
    messages = [{"role": "system", "content": sys_msg}]
    if isinstance(history, list):
        for turn in history[-8:]:
            if isinstance(turn, dict):
                role = turn.get("role")
                content = str(turn.get("content") or "").strip()
                if role in ("user", "assistant") and content:
                    messages.append({"role": role, "content": content[:600]})
    messages.append({"role": "user", "content": usr_msg})

    # 1. Primary ultra-fast engine: Groq API (~0.5-1s using GROQ_API_KEY from kop_keys.json)
    if GROQ_API_KEY:
        t0 = time.time()
        try:
            rg = SESSION.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": GROQ_MODEL or "llama-3.1-8b-instant",
                    "messages": messages,
                    "temperature": 0.6,
                    "max_tokens": 360,
                },
                timeout=6.0,
            )
            if rg.status_code == 200:
                jg = rg.json()
                txt = ((jg.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
                if txt and len(txt) > 5:
                    SOURCE_DIAG.record("Groq J.A.R.V.I.S.", True, (time.time() - t0) * 1000, 1)
                    return txt
            SOURCE_DIAG.record("Groq J.A.R.V.I.S.", False, (time.time() - t0) * 1000, 0, f"HTTP {rg.status_code}")
        except Exception as ge:
            SOURCE_DIAG.record("Groq J.A.R.V.I.S.", False, (time.time() - t0) * 1000, 0, str(ge))

    # 2. Fallback engine: Pollinations OpenAI Endpoint
    try:
        r = SESSION.post(
            "https://text.pollinations.ai/openai",
            headers={"Content-Type": "application/json"},
            json={"model": "openai", "messages": messages},
            timeout=9,
        )
        if r.status_code == 200:
            j = r.json()
            txt = ((j.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            if txt and len(txt) > 5:
                return txt
    except Exception:
        pass

    # 3. Last-resort GET fallback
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
        req_tid = d.get('tmdb_id') or ''
        req_mt = d.get('media_type') or ''
        msg = d.get('question') or d.get('message') or d.get('prompt') or d.get('text') or q
        if isinstance(msg, list):
            msg = str(msg[-1])
        history = d.get('history') if isinstance(d.get('history'), list) else []

        ctx = _jarvis_tmdb_context(q, tmdb_id=req_tid, media_type=req_mt)

        if act == 'overview':
            return jsonify({
                "ok": True,
                "similar": ctx["similar"],
                "hero": {
                    "tmdb_id": ctx.get("tmdb_id", ""),
                    "media_type": ctx.get("media_type", "movie"),
                    "title": ctx["title"],
                    "orig": ctx["orig"],
                    "year": ctx["year"],
                    "rating": ctx["rating"],
                    "poster": ctx.get("poster", ""),
                    "genres": ctx.get("genre_list") or [],
                    "keywords": ctx.get("keywords") or [],
                    "tagline": ctx.get("tagline", ""),
                },
                "details": {
                    "duration": ctx["duration"],
                    "director": ctx["director"],
                    "cast": ctx["cast"],
                    "cast_items": ctx.get("cast_items") or [],
                    "budget": ctx.get("budget", ""),
                    "revenue": ctx.get("revenue", ""),
                    "rating": ctx["rating"],
                    "genres": ctx["genres"],
                    "keywords": ctx.get("keywords") or [],
                    "overview": ctx.get("overview", ""),
                    "curiosity": ctx["curiosity"] or ctx["overview"],
                    "saga_items": ctx.get("saga_items") or [],
                }
            })

        if act == 'curate':
            mood = str(d.get('mood') or '').strip()
            ck_ai = f"jarvis_ai_cur_{ctx.get('tmdb_id') or q.lower()}_{mood.lower()}"
            cached_ai = kop_cache_get(ck_ai, max_age_seconds=3600)
            if cached_ai and isinstance(cached_ai, list):
                return jsonify({"ok": True, "similar": cached_ai, "from_ai": True})

            kw_txt = ", ".join(ctx.get("keywords") or []) or ctx.get("genres") or "Cine"
            extra_mood = f" Enfoque especial pedido por el usuario: {mood}." if mood else ""
            sys_cur = (
                "Eres un curador cinematográfico experto con memoria enciclopédica. "
                "Devuelve EXCLUSIVAMENTE un array JSON válido (sin markdown, sin texto fuera del JSON) con 5 recomendaciones "
                "de películas o series MUY similares en atmósfera, ritmo, psicología y temática (NO incluyas secuelas de la misma saga). "
                "Cada elemento debe tener exactamente: "
                '{"title": "Título oficial", "year": "YYYY", "match": 94, "tag": "2-3 palabras clave", "reason": "Por qué se siente igual (máx 115 chars en español)"}'
            )
            usr_cur = (
                f"Obra base: {ctx['title']} ({ctx['year']}), Dir: {ctx['director']}, "
                f"Géneros: {ctx['genres']}, Temas: {kw_txt}. Sinopsis: {ctx['overview'][:260]}.{extra_mood}"
            )
            raw_ai = _ask_jarvis_free_ai(sys_cur, usr_cur, history=[])
            picks = []
            if raw_ai:
                m_json = re.search(r"\[[\s\S]*\]", raw_ai)
                if m_json:
                    try:
                        arr = json.loads(m_json.group(0))
                        if isinstance(arr, list):
                            picks = arr[:5]
                    except Exception:
                        picks = []

            def _resolve_pick(p):
                if not isinstance(p, dict) or not p.get("title"):
                    return None
                pt = str(p.get("title")).strip()
                py = str(p.get("year") or "").strip()[:4]
                pm = int(max(84, min(99, int(p.get("match") or 92))))
                pr = str(p.get("reason") or "Recomendada por afinidad de atmósfera y guion.").strip()[:150]
                ptag = str(p.get("tag") or "🤖 Selección IA").strip()[:26]
                out = {
                    "tmdb_id": "", "media_type": ctx.get("media_type", "movie"),
                    "title": pt, "year": py or "Cine", "rating": 0, "poster": "",
                    "match": pm, "reason": pr, "tags": [f"🤖 {ptag}"], "is_ai": True
                }
                try:
                    sr = SESSION.get(
                        f"https://api.themoviedb.org/3/search/multi?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(pt)}",
                        headers=HEADERS, timeout=2.8
                    )
                    if sr.status_code == 200:
                        res_l = [x for x in (sr.json().get("results") or []) if x.get("media_type") in ("movie", "tv")]
                        if res_l:
                            hit = res_l[0]
                            out["tmdb_id"] = str(hit.get("id") or "")
                            out["media_type"] = hit.get("media_type") or out["media_type"]
                            out["title"] = hit.get("title") or hit.get("name") or pt
                            hy = (hit.get("release_date") or hit.get("first_air_date") or "")[:4]
                            if hy:
                                out["year"] = hy
                            out["rating"] = round(float(hit.get("vote_average") or 0), 1)
                            if hit.get("poster_path"):
                                out["poster"] = f"https://image.tmdb.org/t/p/w185{hit['poster_path']}"
                except Exception:
                    pass
                return out

            resolved = []
            if picks:
                futs = [GLOBAL_EXECUTOR.submit(_resolve_pick, p) for p in picks]
                for f in futs:
                    try:
                        item = f.result(timeout=3.5)
                        if item and item["tmdb_id"] != ctx.get("tmdb_id"):
                            resolved.append(item)
                    except Exception:
                        pass

            if resolved:
                kop_cache_set(ck_ai, resolved)
                return jsonify({"ok": True, "similar": resolved, "from_ai": True})
            return jsonify({"ok": True, "similar": ctx["similar"][:6], "from_ai": False})

        saga_txt = (" -> ".join(ctx["saga"])) if ctx["saga"] else "Película independiente o saga en curso."
        sys_prompt = (
            "Eres J.A.R.V.I.S., el asistente experto en cine y series de The Kop Cinema. "
            "Responde siempre en español de forma clara, atractiva, directa y en máximo 4-5 líneas. "
            f"Datos oficiales de la obra analizada: Título: {ctx['title']} ({ctx['year']}), "
            f"Título original: {ctx['orig']}, Duración: {ctx['duration']}, Dirección: {ctx['director']}, "
            f"Reparto principal: {ctx['cast']}, Géneros: {ctx['genres']}, Nota: {ctx['rating']}/10, "
            f"Orden de la saga: {saga_txt}. Sinopsis: {ctx['overview']}"
        )
        ans = _ask_jarvis_free_ai(sys_prompt, str(msg), history=history)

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



_TITLE_STOPWORDS = {
    'the', 'a', 'an', 'of', 'in', 'on', 'at', 'to', 'for', 'and', 'or', 'by', 'with',
    'el', 'la', 'los', 'las', 'un', 'una', 'unos', 'unas', 'de', 'del', 'al', 'en', 'y', 'o', 'por', 'para', 'con',
}
_ROMAN_NUM_MAP = {'ii': '2', 'iii': '3', 'iv': '4', 'v': '5', 'vi': '6', 'vii': '7', 'viii': '8'}
_TORRENT_BOUNDARY_RE = re.compile(
    r'^(?:'
    r'(?:19|20)\d{2}\b|'
    r'(?:us|uk)\s+(?:s\d{1,2}|season|(?:19|20)\d{2})\b|'
    r's\d{1,2}(?:e\d{1,3})?\b|'
    r'\d{1,2}x\d{1,3}\b|'
    r'(?:season|temporada|temp|complete|completa|ep|episode|episodio|cap|capitulo)\b|'
    r'(?:2160p|1080p|720p|480p|4k|uhd|hdr|dv|web|webrip|webdl|bluray|bdrip|brrip|hdrip|dvdrip|hdtv|remux|x264|x265|h264|h265|hevc|av1|aac|ddp|ac3|latino|dual|spanish|espanol|castellano|multi|sub|subtitulado|vose)\b'
    r')',
    re.I,
)


def _norm_title_text(text):
    raw = str(text or '').strip()
    if not raw:
        return ''
    raw = unicodedata.normalize('NFKD', raw)
    raw = ''.join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.lower()
    raw = re.sub(r"['’`]", '', raw)
    raw = re.sub(r'[^a-z0-9]+', ' ', raw).strip()
    toks = [_ROMAN_NUM_MAP.get(t, t) for t in raw.split()]
    return ' '.join(toks)


def _strip_torrent_leading_tags(raw_title):
    s = str(raw_title or '').strip()
    # Keep first line / segment before pipe metadata
    s = re.split(r'\s*\|\s*|\n+', s)[0].strip()
    # Strip leading [Group] or (Group) prefixes repeatedly
    for _ in range(4):
        ns = re.sub(r'^\s*(?:\[[^\]]{1,48}\]|\([^\)]{1,32}\))\s*', '', s).strip()
        if ns == s:
            break
        s = ns
    # Strip stray closing bracket prefix like "Addon 1080p] Title..."
    s = re.sub(r'^\s*[^\[\]\n]{1,42}\]\s*', '', s).strip()
    return s


def _extract_torrent_years(text):
    years = []
    for m in re.finditer(r'(?<!\d)((?:19|20)\d{2})(?!\d)', str(text or '')):
        yr = int(m.group(1))
        if 1920 <= yr <= 2035 and yr not in (2160, 1920):
            # Ignore 1920x1080 resolution pattern
            after = text[m.end():m.end() + 2].lower() if m.end() < len(text) else ''
            if yr == 1920 and after.startswith('x'):
                continue
            years.append(yr)
    return years


def _extract_sequel_nums(norm_text):
    nums = set()
    for tok in norm_text.split():
        if tok.isdigit() and 2 <= int(tok) <= 12:
            nums.add(tok)
    return nums


def _build_target_match_ctx(q, media_type, meta, target_es, target_en, s_num, e_num):
    q_clean = re.sub(r'\bs\d+e\d+\b', '', str(q or ''), flags=re.I).strip()
    cands = []
    for v in (
        target_en,
        target_es,
        meta.get('title_en') if isinstance(meta, dict) else '',
        meta.get('title_orig') if isinstance(meta, dict) else '',
        meta.get('title_latino') if isinstance(meta, dict) else '',
        q_clean,
    ):
        nv = _norm_title_text(v)
        if nv and nv not in cands:
            cands.append(nv)
        # Also handle "Title (English Title)" parenthetical variants
        if v and '(' in str(v) and ')' in str(v):
            base_part = _norm_title_text(re.sub(r'\([^)]*\)', ' ', str(v)))
            if base_part and base_part not in cands:
                cands.append(base_part)
            for pm in re.findall(r'\(([^)]+)\)', str(v)):
                np = _norm_title_text(pm)
                if np and not np.isdigit() and np not in cands:
                    cands.append(np)

    yr_raw = str((meta.get('year') if isinstance(meta, dict) else '') or '')
    yr_m = re.search(r'(19\d{2}|20\d{2})', yr_raw)
    target_year = int(yr_m.group(1)) if yr_m else 0

    return {
        'media_type': 'tv' if str(media_type or '').lower() in ('tv', 'series') else 'movie',
        'imdb_id': str((meta.get('imdb_id') if isinstance(meta, dict) else '') or '').strip(),
        'tmdb_id': str((meta.get('tmdb_id') if isinstance(meta, dict) else '') or '').strip(),
        'candidates': cands,
        'target_year': target_year,
        's_num': s_num,
        'e_num': e_num,
    }


def _result_matches_target(item, ctx, id_verified=False):
    if not isinstance(item, dict) or not ctx:
        return True
    raw_title = str(item.get('title') or '').strip()
    source_low = str(item.get('source') or '').lower()
    mtype = ctx.get('media_type', 'movie')
    s_num = ctx.get('s_num')
    e_num = ctx.get('e_num')
    target_year = ctx.get('target_year') or 0

    # If queried via exact IMDb ID on Stremio/RD/YTS, trust the ID match!
    # Only guard against explicit single-episode cross-leaks for TV.
    if id_verified and ctx.get('imdb_id'):
        if mtype == 'tv' and s_num and e_num:
            ep_tags = re.findall(r'\bs(\d{1,2})e(\d{1,3})\b', raw_title, re.I)
            if ep_tags:
                has_match = any(int(s) == s_num and int(e) == e_num for s, e in ep_tags)
                is_range = bool(re.search(r's\d{1,2}e\d{1,3}\s*[-~]\s*(?:e|s\d{1,2}e)\d{1,3}', raw_title, re.I))
                if not has_match and not is_range:
                    return False
        return True

    # Text-scraped results (ThePirateBay, Cinecalidad, Nyaa, or missing imdb_id):
    # 1. Cinecalidad is movies-only -> never pollute TV series!
    if mtype == 'tv' and 'cinecalidad' in source_low:
        return False

    clean_line = _strip_torrent_leading_tags(raw_title)
    norm_line = _norm_title_text(clean_line)
    if not norm_line:
        return False

    # 2. Strict media_type guard (TV markers vs Movie)
    tv_ep_matches = re.findall(r'\bs(\d{1,2})e(\d{1,3})\b', clean_line, re.I)
    has_tv_marker = bool(
        tv_ep_matches
        or re.search(r'\b(?:season|temporada|complete\s+series|s\d{1,2}\s*[-–]\s*s?\d{1,2}|s\d{2}\b|\d{1,2}x\d{2})\b', clean_line, re.I)
    )
    if mtype == 'movie' and has_tv_marker:
        return False

    if mtype == 'tv':
        # Check explicit season/episode mismatch when an episode is requested
        if s_num and e_num:
            if tv_ep_matches:
                is_range = bool(re.search(r's\d{1,2}e\d{1,3}\s*[-~]\s*(?:e|s\d{1,2}e)\d{1,3}', clean_line, re.I))
                if not is_range and not any(int(s) == s_num and int(e) == e_num for s, e in tv_ep_matches):
                    return False
            else:
                s_only = re.findall(r'\b(?:s|season\s*|temporada\s*)0?(\d{1,2})\b', clean_line, re.I)
                if s_only and not re.search(r'complete|completa|s0?1\s*[-–]\s*s?\d', clean_line, re.I):
                    if not any(int(s) == s_num for s in s_only):
                        return False

    # 3. Year guard (stops remakes / same-name movies from different decades!)
    if target_year:
        found_years = _extract_torrent_years(clean_line)
        if found_years:
            if mtype == 'movie':
                if not any(abs(y - target_year) <= 1 for y in found_years):
                    return False
            else:
                # TV seasons air on or after premiere year (allow target_year - 1)
                if all(y < target_year - 1 for y in found_years):
                    return False

    # 4. Title token & boundary matching against all target title variants
    candidates = ctx.get('candidates') or []
    if not candidates:
        return True

    # Strip technical suffix after resolution/episode/year to isolate the torrent's own title prefix
    prefix_cut = re.split(
        r'\b(?:(?:19|20)\d{2}|s\d{1,2}e\d{1,3}|s\d{2}|season\s*\d|temporada\s*\d|2160p|1080p|720p|480p|4k|uhd|web[\s.-]?dl|webrip|bluray|bdrip|brrip|hdrip|dvdrip|hdtv|remux|latino|dual|spanish|espanol)\b',
        clean_line,
        maxsplit=1,
        flags=re.I,
    )[0]
    norm_prefix = _norm_title_text(prefix_cut) or norm_line
    prefix_tokens = norm_prefix.split()
    full_tokens = norm_line.split()

    for cand in candidates:
        c_toks = cand.split()
        if not c_toks:
            continue

        # Single-word or very short titles ("From", "Dark", "You", "Trap", "Silo", "Lost", "Smile")
        # Require strict prefix match followed by release boundary (year, SxxExx, quality, lang, or end)
        if len(c_toks) == 1:
            w = c_toks[0]
            if norm_line == w or norm_prefix == w:
                return True
            if norm_line.startswith(w + ' '):
                rest = norm_line[len(w) + 1:].strip()
                if not rest or _TORRENT_BOUNDARY_RE.match(rest):
                    return True
            continue

        # Multi-word titles: check sequel numbers first
        cand_nums = _extract_sequel_nums(cand)
        pref_nums = _extract_sequel_nums(norm_prefix)
        if cand_nums and not cand_nums.issubset(pref_nums):
            continue
        if not cand_nums and pref_nums and mtype == 'movie':
            # Prevent "Smile 2" matching "Smile" when target has no sequel number
            if not any(n in full_tokens and n in c_toks for n in pref_nums):
                continue

        # Direct substring match at start of torrent title
        if norm_prefix == cand or norm_prefix.startswith(cand + ' ') or norm_line.startswith(cand + ' '):
            # Guard against extra non-metadata words extending a short 2-word title into another title
            if len(norm_prefix) <= len(cand) + 18:
                return True

        # Significant-word coverage check
        sig_c = [t for t in c_toks if t not in _TITLE_STOPWORDS] or c_toks
        sig_p = [t for t in prefix_tokens if t not in _TITLE_STOPWORDS] or prefix_tokens
        if not sig_c or not sig_p:
            continue
        matched = sum(1 for t in sig_c if t in sig_p)
        cov = matched / float(len(sig_c))
        req_cov = 1.0 if len(sig_c) <= 2 else 0.75
        if cov >= req_cov:
            # Also ensure torrent's own title prefix isn't mostly unrelated extra words
            extra = sum(1 for t in sig_p if t not in sig_c)
            if extra <= max(2, len(sig_c)):
                return True

    return False


def _filter_matching_results(items, ctx, id_verified=False):
    if not items or not ctx:
        return items or []
    return [it for it in items if _result_matches_target(it, ctx, id_verified=id_verified)]


def _resolve_exact_tmdb_metadata(q, req_type, req_id, fallback_meta):
    """
    Guarantees that when a user clicks a card (with tmdb_id and/or type=tv|movie),
    we resolve the EXACT TMDB entry, media_type, external IMDb ID, and English title
    so torrents NEVER load a different movie or series.
    """
    meta = dict(fallback_meta or {})
    q_clean = re.sub(r'\bs\d+e\d+\b', '', str(q or ''), flags=re.I).strip()
    norm_req_type = str(req_type or '').strip().lower()
    if norm_req_type in ('series', 'anime', 'kdrama'):
        norm_req_type = 'tv'
    elif norm_req_type not in ('movie', 'tv'):
        norm_req_type = ''
    if re.search(r'\bs\d+e\d+\b', str(q or ''), re.I):
        norm_req_type = 'tv'

    tid_clean = re.sub(r'[^0-9]', '', str(req_id or '').strip())

    def _fetch_tmdb_exact(mtype, tid):
        ck = f"exact_meta_v1_{mtype}_{tid}"
        c = kop_cache_get(ck, 1800)
        if c:
            return c
        try:
            r = SESSION.get(
                f"https://api.themoviedb.org/3/{mtype}/{tid}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=external_ids",
                headers=HEADERS,
                timeout=4.5,
            )
            if r.status_code != 200:
                return None
            d = r.json()
            title_es = d.get('title') or d.get('name') or ''
            title_orig = d.get('original_title') or d.get('original_name') or title_es
            title_en = title_orig
            # If original title is non-Latin (e.g. Korean/Japanese), fetch English release title!
            if not re.search(r'[a-zA-Z]', title_orig):
                try:
                    ren = SESSION.get(
                        f"https://api.themoviedb.org/3/{mtype}/{tid}?api_key={TMDB_API_KEY}&language=en-US",
                        headers=HEADERS,
                        timeout=3.5,
                    )
                    if ren.status_code == 200:
                        den = ren.json()
                        en_cand = den.get('title') or den.get('name') or ''
                        if re.search(r'[a-zA-Z]', en_cand):
                            title_en = en_cand
                except Exception:
                    pass
            imdb_id = (d.get('external_ids') or {}).get('imdb_id') or d.get('imdb_id') or ''
            rel = d.get('release_date') or d.get('first_air_date') or ''
            p_path = d.get('poster_path')
            out = {
                'found': True,
                'tmdb_id': str(d.get('id') or tid),
                'media_type': mtype,
                'imdb_id': str(imdb_id or '').strip(),
                'title_latino': title_es,
                'title_orig': title_orig,
                'title_en': title_en or title_es,
                'year': rel[:4] if rel else '',
                'rating': round(float(d.get('vote_average') or 0), 1),
                'overview': d.get('overview') or '',
                'poster_url': f"https://image.tmdb.org/t/p/w500{p_path}" if p_path else '',
                'genres': [g.get('name') for g in (d.get('genres') or []) if g.get('name')],
            }
            kop_cache_set(ck, out)
            return out
        except Exception:
            return None

    # Case 1: Exact numeric tmdb_id provided (clicked from Discover/Watchlist/History/Details)
    if tid_clean:
        target_type = norm_req_type or (meta.get('media_type') if meta.get('media_type') in ('movie', 'tv') else 'movie')
        need_verify = (
            not meta.get('found')
            or str(meta.get('tmdb_id') or '') != tid_clean
            or meta.get('media_type') != target_type
            or not meta.get('imdb_id')
            or not re.search(r'[a-zA-Z]', str(meta.get('title_orig') or ''))
        )
        if need_verify:
            exact = _fetch_tmdb_exact(target_type, tid_clean)
            # If req_type wasn't explicitly specified and /movie/{id} title doesn't resemble q, check /tv/{id}
            if exact and not norm_req_type and q_clean:
                nq = _norm_title_text(q_clean)
                ne = _norm_title_text(exact.get('title_latino')) + ' ' + _norm_title_text(exact.get('title_en'))
                q_toks = [t for t in nq.split() if t not in _TITLE_STOPWORDS] or nq.split()
                if q_toks and not any(t in ne.split() for t in q_toks):
                    alt_type = 'tv' if target_type == 'movie' else 'movie'
                    alt_exact = _fetch_tmdb_exact(alt_type, tid_clean)
                    if alt_exact:
                        na = _norm_title_text(alt_exact.get('title_latino')) + ' ' + _norm_title_text(alt_exact.get('title_en'))
                        if any(t in na.split() for t in q_toks):
                            exact = alt_exact
            if exact:
                # Overwrite identity fields authoritatively while keeping any extra cast/saga metadata if same ID
                same_item = (str(meta.get('tmdb_id') or '') == exact['tmdb_id'] and meta.get('media_type') == exact['media_type'])
                if not same_item:
                    meta = dict(exact)
                else:
                    for k in ('found', 'tmdb_id', 'media_type', 'imdb_id', 'title_latino', 'title_orig', 'title_en', 'year'):
                        if exact.get(k):
                            meta[k] = exact[k]
                    if not meta.get('poster_url') and exact.get('poster_url'):
                        meta['poster_url'] = exact['poster_url']
                    if not meta.get('overview') and exact.get('overview'):
                        meta['overview'] = exact['overview']
        return meta

    # Case 2: No tmdb_id, but explicit req_type ('tv' or 'movie') conflicts with fallback_meta
    if norm_req_type in ('tv', 'movie') and q_clean and (not meta.get('found') or meta.get('media_type') != norm_req_type or not meta.get('imdb_id')):
        try:
            sr = SESSION.get(
                f"https://api.themoviedb.org/3/search/{norm_req_type}?api_key={TMDB_API_KEY}&language=es-MX&query={urllib.parse.quote(q_clean)}",
                headers=HEADERS,
                timeout=4.0,
            )
            if sr.status_code == 200:
                res_list = sr.json().get('results') or []
                if res_list:
                    nq = _norm_title_text(q_clean)
                    best = res_list[0]
                    for cand in res_list[:6]:
                        c_es = _norm_title_text(cand.get('title') or cand.get('name') or '')
                        c_or = _norm_title_text(cand.get('original_title') or cand.get('original_name') or '')
                        if nq and (c_es == nq or c_or == nq):
                            best = cand
                            break
                    best_id = str(best.get('id') or '')
                    if best_id:
                        exact = _fetch_tmdb_exact(norm_req_type, best_id)
                        if exact:
                            return exact
        except Exception:
            pass

    return meta


@app.route("/api/delayed_results")
def delayed_results():
    s_id = request.args.get("id", "")
    with pending_searches_lock:
        entry = PENDING_SEARCHES.get(s_id)
    if not entry:
        return jsonify({"done": True, "results": [], "html": "", "dmm_html": "", "nyaa_html": "", "total_count": 0})

    new_direct = []
    new_dmm = []
    new_nyaa = []
    still_running = []
    subs_just_arrived = None
    match_ctx = entry.get("match_ctx")

    fut_subs = entry.get("fut_subs")
    if fut_subs is not None and fut_subs.done():
        try:
            s_res = fut_subs.result() or []
        except Exception:
            s_res = []
        entry["fut_subs"] = None
        if s_res and not entry.get("subtitles"):
            entry["subtitles"] = s_res
            subs_just_arrived = s_res

    for fut_item in entry.get("futures", []):
        if len(fut_item) == 3:
            kind, f, id_ver = fut_item
        else:
            kind, f = fut_item
            id_ver = kind in ("dmm", "latam_shared")
        if f.done():
            try:
                res = f.result() or []
            except Exception:
                res = []
            res = _filter_matching_results(res, match_ctx, id_verified=id_ver)
            if kind == "dmm":
                new_dmm.extend(res)
            elif kind == "latam_shared":
                # Shared once across both DMM (as instant_rd) and Directos!
                new_direct.extend(res)
                for it in res:
                    c_it = dict(it)
                    c_it["instant_rd"] = True
                    c_it["priority"] = 0
                    new_dmm.append(c_it)
            elif kind == "nyaa":
                new_nyaa.extend(res)
            else:
                new_direct.extend(res)
        else:
            still_running.append((kind, f, id_ver))

    entry["futures"] = still_running
    is_done = (len(still_running) == 0) and (entry.get("fut_subs") is None)

    def _dedup_against_seen(items, seen_set):
        cleaned = deduplicate_by_infohash(filter_clean_results(items))
        fresh = []
        for it in cleaned:
            key = (it.get("hash") or "").lower().strip() or (it.get("detail_url") or "").strip()
            if key:
                if key in seen_set:
                    continue
                seen_set.add(key)
            fresh.append(it)
        return fresh

    dmm_html = ""
    if new_dmm:
        fresh_dmm = _sort_dmm_items(apply_unified_ranks(_dedup_against_seen(new_dmm, entry["seen_dmm"])))
        if fresh_dmm:
            start_d = len(entry["dmm_results"]) + 1
            dmm_html = render_direct_cards_html(fresh_dmm, entry.get("sub_query", ""), entry.get("subtitles", []), start_d, section_prefix="dmm")
            entry["dmm_results"].extend(fresh_dmm)

    direct_html = ""
    if new_direct:
        fresh_dir = _sort_direct_items(apply_unified_ranks(_dedup_against_seen(new_direct, entry["seen_direct"])))
        if fresh_dir:
            start_idx = len(entry["direct_results"]) + 1
            direct_html = render_direct_cards_html(fresh_dir, entry.get("sub_query", ""), entry.get("subtitles", []), start_idx, section_prefix="direct")
            entry["direct_results"].extend(fresh_dir)

    nyaa_html = ""
    if new_nyaa:
        fresh_nyaa = _sort_nyaa_items(apply_unified_ranks(_dedup_against_seen(new_nyaa, entry["seen_nyaa"])))
        if fresh_nyaa:
            start_n = len(entry["nyaa_results"]) + 1
            nyaa_html = render_direct_cards_html(fresh_nyaa, entry.get("sub_query", ""), entry.get("subtitles", []), start_n, section_prefix="nyaa")
            entry["nyaa_results"].extend(fresh_nyaa)

    if is_done:
        ck = entry.get("cache_key")
        if ck:
            cached_payload = {
                "time": time.time(),
                "meta": entry["meta"],
                "target_es": entry["target_es"],
                "target_en": entry["target_en"],
                "sub_query": entry["sub_query"],
                "subtitles": entry["subtitles"],
                "dmm_results": entry["dmm_results"],
                "direct_results": entry["direct_results"],
                "nyaa_results": entry["nyaa_results"],
            }
            with SEARCH_CACHE_LOCK:
                SEARCH_CACHE[ck] = cached_payload
            disk_cache_set("search", ck, cached_payload, max_entries=120)
        with pending_searches_lock:
            PENDING_SEARCHES.pop(s_id, None)

    resp_payload = {
        "done": is_done,
        "html": direct_html,
        "dmm_html": dmm_html,
        "nyaa_html": nyaa_html,
        "total_count": len(entry["direct_results"]),
        "dmm_count": len(entry["dmm_results"]),
        "nyaa_count": len(entry["nyaa_results"]),
    }
    if subs_just_arrived:
        resp_payload["subtitles"] = subs_just_arrived
        resp_payload["sub_query"] = entry.get("sub_query", "")
    return jsonify(resp_payload)


def _timed_source(source_name, fn, *args, **kwargs):
    t0 = time.time()
    try:
        res = fn(*args, **kwargs)
        items = res if isinstance(res, list) else []
        SOURCE_DIAG.record(source_name, ok=True, latency_ms=(time.time() - t0) * 1000, count=len(items))
        return res
    except Exception as e:
        SOURCE_DIAG.record(source_name, ok=False, latency_ms=(time.time() - t0) * 1000, count=0, error=str(e))
        return []


def _execute_search(q, req_type="", req_id="", picked=""):
    dmm_results = []
    direct_results = []
    nyaa_results = []
    meta = {}
    subtitles = []
    target_es = q
    target_en = q
    sub_query = q
    pending_search_id = ""
    season_num, episode_num, next_ep_url, next_ep_label, prev_ep_url, prev_ep_label = _compute_next_episode(q, req_type, req_id)

    if not q:
        return {
            "redirect_url": None,
            "meta": meta,
            "target_es": target_es,
            "target_en": target_en,
            "sub_query": sub_query,
            "subtitles": subtitles,
            "dmm_results": dmm_results,
            "direct_results": direct_results,
            "nyaa_results": nyaa_results,
            "pending_search_id": pending_search_id,
            "season_num": season_num,
            "episode_num": episode_num,
            "next_ep_url": next_ep_url,
            "next_ep_label": next_ep_label,
            "prev_ep_url": prev_ep_url,
            "prev_ep_label": prev_ep_label,
        }

    # Normalize req_type aliases ('series'/'anime'/'kdrama' -> 'tv')
    norm_req_type = str(req_type or "").strip().lower()
    if norm_req_type in ("series", "anime", "kdrama"):
        norm_req_type = "tv"

    cache_key = f"v2|{q.lower().strip()}|{norm_req_type}|{req_id}|{picked}"
    now = time.time()

    with pending_searches_lock:
        expired_keys = [k for k, v in PENDING_SEARCHES.items() if now - v.get("start_time", now) > 90]
        for k in expired_keys:
            PENDING_SEARCHES.pop(k, None)

    cached = None
    with SEARCH_CACHE_LOCK:
        c_mem = SEARCH_CACHE.get(cache_key)
        if c_mem and (now - c_mem.get("time", 0) < 1200):
            cached = c_mem
    if cached is None:
        c_disk = disk_cache_get("search", cache_key, max_age=1200)
        if c_disk:
            cached = c_disk
            with SEARCH_CACHE_LOCK:
                SEARCH_CACHE[cache_key] = c_disk

    if cached:
        c_meta = cached.get("meta") or {}
        if not req_id and c_meta.get("tmdb_id"):
            season_num, episode_num, next_ep_url, next_ep_label, prev_ep_url, prev_ep_label = _compute_next_episode(
                q, c_meta.get("media_type", norm_req_type), str(c_meta.get("tmdb_id"))
            )
        c_dmm = _sort_dmm_items(apply_unified_ranks([dict(x) for x in cached.get("dmm_results", [])]))
        c_dir = _sort_direct_items(apply_unified_ranks([dict(x) for x in cached.get("direct_results", [])]))
        c_nyaa = _sort_nyaa_items(apply_unified_ranks([dict(x) for x in cached.get("nyaa_results", [])]))
        return {
            "redirect_url": None,
            "meta": c_meta,
            "target_es": cached.get("target_es", q),
            "target_en": cached.get("target_en", q),
            "sub_query": cached.get("sub_query", q),
            "subtitles": cached.get("subtitles", []),
            "dmm_results": c_dmm,
            "direct_results": c_dir,
            "nyaa_results": c_nyaa,
            "pending_search_id": "",
            "season_num": season_num,
            "episode_num": episode_num,
            "next_ep_url": next_ep_url,
            "next_ep_label": next_ep_label,
            "prev_ep_url": prev_ep_url,
            "prev_ep_label": prev_ep_label,
        }

    is_picked = bool(req_id or picked == "1")
    meta = get_movie_metadata(q, norm_req_type, req_id)
    if is_picked and meta.get("media_type") == "person" and meta.get("person_id"):
        return {"redirect_url": f"/actor/{meta['person_id']}"}

    # Authoritatively verify TMDB ID, media_type, external IMDb ID, and English title
    meta = _resolve_exact_tmdb_metadata(q, norm_req_type, req_id, meta)

    if meta.get("found"):
        target_es = meta.get("title_latino") or q
        en_best = meta.get("title_en") or meta.get("title_orig") or ""
        target_en = en_best if re.search(r"[a-zA-Z]", en_best) else target_es
        sub_query = target_en
        if not req_id and meta.get("tmdb_id"):
            season_num, episode_num, next_ep_url, next_ep_label, prev_ep_url, prev_ep_label = _compute_next_episode(
                q, meta.get("media_type", norm_req_type), str(meta.get("tmdb_id"))
            )

    imdb_id = str(meta.get("imdb_id") or "").strip()
    media_type = meta.get("media_type") or norm_req_type or "movie"
    if media_type in ("series", "anime", "kdrama"):
        media_type = "tv"
    ep_match = re.search(r"s(\d+)e(\d+)", q, re.I)
    s_num = int(ep_match.group(1)) if ep_match else None
    e_num = int(ep_match.group(2)) if ep_match else None
    if ep_match:
        media_type = "tv"

    # For TV series clicked from Discover without an episode yet, query S01E01 on Stremio/TPB
    # so ID-based sources return exact streams instead of empty + noisy unrelated text matches!
    eff_s = s_num if s_num else (1 if media_type == "tv" else None)
    eff_e = e_num if e_num else (1 if media_type == "tv" else None)
    has_imdb = bool(imdb_id)
    match_ctx = _build_target_match_ctx(q, media_type, meta, target_es, target_en, eff_s, eff_e)
    target_year = match_ctx.get("target_year") or 0

    # ZERO DUPLICATE SCRAPER CALLS: each enabled source runs ONCE with live diagnostics!
    # Tuple format: (kind, future, id_verified)
    enabled_custom = get_enabled_custom_addons()
    custom_norm_urls = {scrapers.normalize_stremio_addon_url(c.get("base_url", "")).lower() for c in enabled_custom}
    has_custom_latadd = any("latinobrid" in u or "lat-add" in u for u in custom_norm_urls)
    has_custom_latam = any("addonlatam" in u for u in custom_norm_urls)

    tagged_futures = []
    if is_builtin_addon_enabled("builtin:torrentio_rd"):
        tagged_futures.append(("dmm", GLOBAL_EXECUTOR.submit(
            _timed_source, "DMM / Debrid", search_debrid_media_manager, imdb_id, target_es, media_type, eff_s, eff_e, meta.get("tmdb_id", ""), False
        ), has_imdb))
    if is_builtin_addon_enabled("builtin:torrentio"):
        tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "Torrentio", search_torrentio, imdb_id, media_type, eff_s, eff_e), has_imdb))
    # Cinecalidad is movies-only: never run for TV series (avoids unrelated movies in TV!)
    if media_type != "tv" and is_builtin_addon_enabled("builtin:cinecalidad"):
        tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "Cinecalidad", search_cinecalidad, target_es), False))
    if is_builtin_addon_enabled("builtin:nyaa"):
        tagged_futures.append(("nyaa", GLOBAL_EXECUTOR.submit(_timed_source, "Nyaa.si", search_nyaa, q, target_en, "EXACT" if not is_picked else "", meta=meta), False))

    if media_type == "tv":
        fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, target_en, "tv", eff_s, eff_e)
        ep_q = f"{target_en} S{eff_s:02d}E{eff_e:02d}" if (eff_s and eff_e) else target_en
        if is_builtin_addon_enabled("builtin:tpb"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "ThePirateBay", search_thepiratebay, ep_q, "tv"), False))
    elif not is_picked:
        fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, q, media_type, s_num, e_num)
        tpb_q = f"{target_en} {target_year}" if (target_year and len(target_en.split()) <= 2) else q
        if is_builtin_addon_enabled("builtin:tpb"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "ThePirateBay", search_thepiratebay, tpb_q, "all"), False))
        if is_builtin_addon_enabled("builtin:yts"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "YTS", search_yts, target_en or q, imdb_id), has_imdb))
    else:
        fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, target_en)
        tpb_q = f"{target_en} {target_year}" if (target_year and len(target_en.split()) <= 2) else target_en
        if is_builtin_addon_enabled("builtin:tpb"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "ThePirateBay", search_thepiratebay, tpb_q, "movie"), False))
        if is_builtin_addon_enabled("builtin:yts"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "YTS", search_yts, target_en, imdb_id), has_imdb))

    if not has_custom_latadd and is_builtin_addon_enabled("builtin:latinobrid"):
        tagged_futures.append(("latam_shared", GLOBAL_EXECUTOR.submit(search_lat_add, imdb_id, target_es, media_type, eff_s, eff_e, meta.get("tmdb_id", "")), has_imdb))
    if not has_custom_latam and is_builtin_addon_enabled("builtin:addon_latam"):
        tagged_futures.append(("latam_shared", GLOBAL_EXECUTOR.submit(search_addon_latam, imdb_id, target_es, media_type, eff_s, eff_e, meta.get("tmdb_id", "")), has_imdb))

    for c_addon in enabled_custom:
        fut_ca = GLOBAL_EXECUTOR.submit(
            search_custom_stremio_addon,
            c_addon,
            imdb_id,
            target_es,
            media_type,
            eff_s,
            eff_e,
            meta.get("tmdb_id", ""),
        )
        c_u = (c_addon.get("base_url") or "").lower()
        kind_ca = "latam_shared" if any(k in c_u for k in ("addonlatam", "latinobrid", "lat-add")) else "direct"
        tagged_futures.append((kind_ca, fut_ca, has_imdb))

    all_futs = [f for _, f, _ in tagged_futures] + [fut_subs]
    concurrent.futures.wait(all_futs, timeout=1.2)

    try:
        subtitles = fut_subs.result(timeout=0.3) or [] if fut_subs.done() else []
    except Exception:
        subtitles = []

    still_pending = []
    for kind, f, id_ver in tagged_futures:
        if f.done():
            try:
                res = f.result() or []
            except Exception:
                res = []
            res = _filter_matching_results(res, match_ctx, id_verified=id_ver)
            if kind == "dmm":
                dmm_results.extend(res)
            elif kind == "latam_shared":
                direct_results.extend(res)
                for it in res:
                    c_it = dict(it)
                    c_it["instant_rd"] = True
                    c_it["priority"] = 0
                    dmm_results.append(c_it)
            elif kind == "nyaa":
                nyaa_results.extend(res)
            else:
                direct_results.extend(res)
        else:
            still_pending.append((kind, f, id_ver))

    dmm_results = _sort_dmm_items(apply_unified_ranks(deduplicate_by_infohash(filter_clean_results(dmm_results))))
    direct_results = _sort_direct_items(apply_unified_ranks(deduplicate_by_infohash(filter_clean_results(direct_results))))
    nyaa_results = _sort_nyaa_items(apply_unified_ranks(deduplicate_by_infohash(filter_clean_results(nyaa_results))))

    pending_subs_fut = None if fut_subs.done() else fut_subs
    if still_pending or pending_subs_fut is not None:
        pending_search_id = uuid.uuid4().hex[:10]
        with pending_searches_lock:
            PENDING_SEARCHES[pending_search_id] = {
                "start_time": now,
                "futures": still_pending,
                "fut_subs": pending_subs_fut,
                "cache_key": cache_key,
                "meta": meta,
                "match_ctx": match_ctx,
                "target_es": target_es,
                "target_en": target_en,
                "sub_query": sub_query,
                "subtitles": subtitles,
                "dmm_results": list(dmm_results),
                "direct_results": list(direct_results),
                "nyaa_results": list(nyaa_results),
                "seen_dmm": set((x.get("hash") or x.get("detail_url") or "") for x in dmm_results if (x.get("hash") or x.get("detail_url"))),
                "seen_direct": set((x.get("hash") or x.get("detail_url") or "") for x in direct_results if (x.get("hash") or x.get("detail_url"))),
                "seen_nyaa": set((x.get("hash") or x.get("detail_url") or "") for x in nyaa_results if (x.get("hash") or x.get("detail_url"))),
            }
    else:
        cached_payload = {
            "time": now,
            "meta": meta,
            "target_es": target_es,
            "target_en": target_en,
            "sub_query": sub_query,
            "subtitles": subtitles,
            "dmm_results": dmm_results,
            "direct_results": direct_results,
            "nyaa_results": nyaa_results,
        }
        with SEARCH_CACHE_LOCK:
            if len(SEARCH_CACHE) > 80:
                oldest = min(SEARCH_CACHE.items(), key=lambda kv: kv[1].get("time", 0))[0]
                SEARCH_CACHE.pop(oldest, None)
            SEARCH_CACHE[cache_key] = cached_payload
        disk_cache_set("search", cache_key, cached_payload, max_entries=120)

    return {
        "redirect_url": None,
        "meta": meta,
        "target_es": target_es,
        "target_en": target_en,
        "sub_query": sub_query,
        "subtitles": subtitles,
        "dmm_results": dmm_results,
        "direct_results": direct_results,
        "nyaa_results": nyaa_results,
        "pending_search_id": pending_search_id,
        "season_num": season_num,
        "episode_num": episode_num,
        "next_ep_url": next_ep_url,
        "next_ep_label": next_ep_label,
        "prev_ep_url": prev_ep_url,
        "prev_ep_label": prev_ep_label,
    }


@app.route("/api/search")
def api_search():
    """Lightweight JSON search endpoint (~15x smaller than full HTML) used by episode switching & prefetch."""
    q = request.args.get("q", "").strip()
    req_type = request.args.get("type", "").strip().lower()
    req_id = request.args.get("tmdb_id", "").strip()
    picked = request.args.get("picked", "")
    res = _execute_search(q, req_type, req_id, picked)
    if res.get("redirect_url"):
        return jsonify({"ok": True, "redirect": res["redirect_url"]})

    sub_q = res["sub_query"]
    subs = res["subtitles"]
    dmm_html = render_direct_cards_html(res["dmm_results"], sub_q, subs, 1, section_prefix="dmm") if res["dmm_results"] else ""
    direct_html = render_direct_cards_html(res["direct_results"], sub_q, subs, 1, section_prefix="direct") if res["direct_results"] else ""
    nyaa_html = render_direct_cards_html(res["nyaa_results"], sub_q, subs, 1, section_prefix="nyaa") if res["nyaa_results"] else ""

    return jsonify({
        "ok": True,
        "query": q,
        "meta_title": (res["meta"].get("title_latino") or res["target_es"] or q),
        "dmm_html": dmm_html,
        "direct_html": direct_html,
        "nyaa_html": nyaa_html,
        "dmm_count": len(res["dmm_results"]),
        "direct_count": len(res["direct_results"]),
        "nyaa_count": len(res["nyaa_results"]),
        "pending_search_id": res["pending_search_id"],
        "season_num": res["season_num"],
        "episode_num": res["episode_num"],
        "next_ep_url": res["next_ep_url"],
        "next_ep_label": res["next_ep_label"],
        "prev_ep_url": res["prev_ep_url"],
        "prev_ep_label": res["prev_ep_label"],
    })


@app.route("/")
def home():
    ua = (request.headers.get("User-Agent") or "").lower()
    if ("smart-tv" in ua or "tizen" in ua) and request.args.get("mobile") != "1":
        return kop_samsung_tv_page()
    q = request.args.get("q", "").strip()
    req_type = request.args.get("type", "").strip().lower()
    req_id = request.args.get("tmdb_id", "").strip()
    picked = request.args.get("picked", "")

    res = _execute_search(q, req_type, req_id, picked)
    if res.get("redirect_url"):
        return redirect(res["redirect_url"])

    return render_template(
        "index.html",
        query=q,
        meta=res["meta"],
        target_es=res["target_es"],
        target_en=res["target_en"],
        sub_query=res["sub_query"],
        subtitles=res["subtitles"],
        dmm_results=res["dmm_results"],
        direct_results=res["direct_results"],
        nyaa_results=res["nyaa_results"],
        results=res["direct_results"],
        pending_search_id=res["pending_search_id"],
        active_dontorrent=get_active_dontorrent(),
        season_num=res["season_num"],
        episode_num=res["episode_num"],
        next_ep_url=res["next_ep_url"],
        next_ep_label=res["next_ep_label"],
        prev_ep_url=res["prev_ep_url"],
        prev_ep_label=res["prev_ep_label"],
    )


@app.route('/portal/dontorrent')
def portal_dontorrent():
    q = request.args.get('q', '').strip()
    active = get_active_dontorrent()
    if not q:
        return redirect(active)
    safe_q = q.replace('"', "&quot;")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>DonTorrent</title></head>
<body onload="document.forms[0].submit()">
    <form action="{active}/buscar" method="POST">
      <input type="hidden" name="valor" value="{safe_q}">
      <input type="hidden" name="Buscar" value="Buscar">
    </form>
</body></html>"""


@app.route("/rd_download")
def rd_download():
    return _rd_download_handler()


@app.route('/api/kop/save_addon', methods=['POST'])
def api_kop_save_addon():
    global LAT_ADD_BASE, ADDON_LATAM_BASE
    raw = (request.get_json(silent=True) or {}).get("url", "").strip()
    raw = re.sub(r"^stremio://", "https://", raw, flags=re.I)
    raw = re.sub(r"/manifest\.json.*$", "", raw, flags=re.I).rstrip("/")
    if not raw.startswith("http"):
        return jsonify({"ok": False, "msg": "Enlace inválido"})
    d = {}
    if os.path.exists(KOP_ADDONS_FILE):
        try:
            with open(KOP_ADDONS_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            d = {}
    if any(k in raw.lower() for k in ("latinobrid", "stremx.net", "lat-add", "lzid.me", "panal.")):
        d["lat_add"] = raw
        LAT_ADD_BASE = raw
        scrapers.LAT_ADD_BASE = raw
        name = "LAT-ADD (Latino Debrid)"
    else:
        d["addon_latam"] = raw
        ADDON_LATAM_BASE = raw
        scrapers.ADDON_LATAM_BASE = raw
        name = "Addon Latam"
    with open(KOP_ADDONS_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    with LATAM_ADDONS_CACHE_LOCK:
        LATAM_ADDONS_CACHE.clear()
    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE.clear()
    return jsonify({"ok": True, "name": name, "base": raw})


@app.route('/api/kop/addons', methods=['GET', 'POST'])
def api_kop_addons():
    if request.method == 'GET':
        return jsonify({
            "ok": True,
            "addons": get_custom_addons(include_urls=False),
            "all_addons": get_all_addons(include_urls=False),
            "legacy": {
                "lat_add": scrapers.mask_addon_url(scrapers.LAT_ADD_BASE),
                "addon_latam": scrapers.mask_addon_url(scrapers.ADDON_LATAM_BASE),
            },
        })
    body = request.get_json(silent=True) or {}
    raw_urls = body.get("urls") if body.get("urls") is not None else body.get("url", "")
    custom_name = body.get("name", "")
    res = add_custom_addons_bulk(raw_urls, custom_name)
    if res.get("ok"):
        with SEARCH_CACHE_LOCK:
            SEARCH_CACHE.clear()
    return jsonify(res)


@app.route('/api/kop/addons/reorder', methods=['POST'])
def api_kop_addons_reorder():
    body = request.get_json(silent=True) or {}
    if body.get("reset"):
        updated_all = reset_addon_order()
    else:
        order_ids = body.get("order")
        addon_id = body.get("id")
        direction = body.get("direction")
        updated_all = reorder_all_addons(order_ids=order_ids, addon_id=addon_id, direction=direction)
    if updated_all is None:
        return jsonify({"ok": False, "msg": "No se pudo reordenar el addon"}), 400
    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE.clear()
    return jsonify({"ok": True, "all_addons": updated_all, "addons": get_custom_addons(include_urls=False)})


@app.route('/api/kop/addons/<addon_id>/toggle', methods=['POST'])
def api_kop_addon_toggle(addon_id):
    body = request.get_json(silent=True) or {}
    en = body.get("enabled") if "enabled" in body else None
    found = toggle_any_addon(addon_id, en)
    if not found:
        return jsonify({"ok": False, "msg": "Addon no encontrado"}), 404
    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE.clear()
    return jsonify({"ok": True, "enabled": found["enabled"], "all_addons": get_all_addons(include_urls=False), "addons": get_custom_addons()})


@app.route('/api/kop/addons/<addon_id>/rename', methods=['POST'])
def api_kop_addon_rename(addon_id):
    body = request.get_json(silent=True) or {}
    found = rename_custom_addon(addon_id, body.get("name", ""))
    if not found:
        return jsonify({"ok": False, "msg": "Nombre o addon inválido"}), 400
    return jsonify({"ok": True, "name": found["name"], "all_addons": get_all_addons(include_urls=False), "addons": get_custom_addons()})


@app.route('/api/kop/addons/<addon_id>/test', methods=['POST'])
def api_kop_addon_test(addon_id):
    items = get_custom_addons(include_urls=True)
    target = next((x for x in items if x["id"] == str(addon_id)), None)
    if not target:
        return jsonify({"ok": False, "msg": "Addon no encontrado"}), 404
    res = probe_stremio_addon(target["base_url"], timeout=6.0)
    SOURCE_DIAG.record(f"🧩 {target['name']}", res.get("ok", False), res.get("latency_ms", 0.0), 1 if res.get("ok") else 0, res.get("error", ""))
    return jsonify({"ok": bool(res.get("ok")), "latency_ms": res.get("latency_ms", 0.0), "name": res.get("name", ""), "version": res.get("version", ""), "error": res.get("error", "")})


@app.route('/api/kop/addons/<addon_id>', methods=['DELETE'])
@app.route('/api/kop/addons/<addon_id>/delete', methods=['POST'])
def api_kop_addon_delete(addon_id):
    ok = delete_custom_addon(addon_id)
    if not ok:
        return jsonify({"ok": False, "msg": "Addon no encontrado"}), 404
    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE.clear()
    return jsonify({"ok": True, "all_addons": get_all_addons(include_urls=False), "addons": get_custom_addons()})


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
            return render_template('blocked.html')
        return redirect(m)
    return redirect(u)


@app.route("/tudum.mp3")
def serve_tudum_mp3():
    for p in (
        os.path.join(BASE_DIR, "static", "tudum.mp3"),
        os.path.join(BASE_DIR, "tudum.mp3"),
    ):
        if os.path.exists(p):
            with open(p, "rb") as f:
                return Response(
                    f.read(),
                    mimetype="audio/mpeg",
                    headers={"Cache-Control": "public, max-age=604800"},
                    direct_passthrough=False,
                )
    return "", 404


@app.route('/sw.js')
def service_worker_js():
    sw_code = r"""
const KOP_CACHE = 'kop-static-v5027';
const KOP_ASSETS = [
  '/static/kop.css?v=50.27',
  '/static/kop.js?v=50.27',
  '/kop_series.css?v=50.27',
  '/kop_series.js?v=50.27',
  '/kop_player_pro.js?v=50.27',
  '/tudum.mp3',
  '/manifest.json'
];
self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(KOP_CACHE).then((c) => c.addAll(KOP_ASSETS).catch(() => {})).then(() => self.skipWaiting())
  );
});
self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(
      keys.filter((k) => k.startsWith('kop-static-') && k !== KOP_CACHE).map((k) => caches.delete(k))
    )).then(() => self.clients.claim())
  );
});
self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const isStatic = (
    url.pathname.startsWith('/static/') ||
    url.pathname === '/kop_series.css' ||
    url.pathname === '/kop_series.js' ||
    url.pathname === '/kop_player_pro.js' ||
    url.pathname === '/tudum.mp3' ||
    url.pathname === '/icon-192.png' ||
    url.pathname === '/icon-512.png' ||
    url.pathname === '/manifest.json'
  );
  if (!isStatic) return;
  e.respondWith(
    caches.match(req).then((cached) => {
      if (cached) return cached;
      return fetch(req).then((resp) => {
        if (resp && resp.ok && resp.status === 200) {
          const clone = resp.clone();
          caches.open(KOP_CACHE).then((c) => c.put(req, clone)).catch(() => {});
        }
        return resp;
      });
    })
  );
});
"""
    return Response(sw_code.strip(), mimetype='application/javascript', headers={'Cache-Control': 'no-cache'})


@app.route('/icon-512.png')
def app_icon_512():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_icon_512.png")
    if not os.path.exists(p):
        return "", 404
    with open(p, "rb") as f:
        return Response(f.read(), mimetype='image/png', headers={'Cache-Control': 'public, max-age=604800'})


@app.route('/icon-192.png')
def app_icon_192():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_icon_192.png")
    if not os.path.exists(p):
        return "", 404
    with open(p, "rb") as f:
        return Response(f.read(), mimetype='image/png', headers={'Cache-Control': 'public, max-age=604800'})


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
    return Response(json.dumps(manifest_data), mimetype='application/manifest+json', headers={'Cache-Control': 'public, max-age=86400'})


@app.route("/sub_vtt")
def sub_vtt():
    sub_path = request.args.get("url", "")
    if not sub_path:
        return Response("WEBVTT\n\n", mimetype="text/vtt")
    try:
        _, raw = fetch_cached_subtitle_bytes(sub_path)
        if raw:
            try:
                txt = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                txt = raw.decode("latin-1", errors="replace")
            txt = txt.replace("\r\n", "\n").replace("\r", "\n")
            vtt = "WEBVTT\n\n" + re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", txt)
            return Response(
                vtt,
                mimetype="text/vtt; charset=utf-8",
                headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=86400"},
            )
    except Exception as e:
        print(f"[Sub VTT error] {e}")
    return Response("WEBVTT\n\n", mimetype="text/vtt")


@app.route("/sub_dl")
def sub_dl():
    sub_path = request.args.get("url", "")
    if not sub_path:
        return redirect("/")
    try:
        out_filename, srt_bytes = fetch_cached_subtitle_bytes(sub_path)
        if srt_bytes:
            out_filename = out_filename or "subtitulo_es.srt"
            quoted_fname = urllib.parse.quote(out_filename)
            return Response(
                srt_bytes,
                mimetype="application/x-subrip",
                headers={
                    "Content-Disposition": f'attachment; filename="{out_filename}"; filename*=UTF-8\'\'{quoted_fname}',
                    "Content-Type": "application/x-subrip; charset=utf-8",
                },
            )
    except Exception as e:
        print(f"[Sub DL error] {e}")
    return redirect(urllib.parse.urljoin("https://yts-subs.com/", sub_path))


@app.route("/stream/start")
def stream_start():
    return _stream_start_handler()


@app.route("/rd_stream")
def rd_stream():
    return _rd_stream_handler()


@app.route("/rd_proxy/<path:filename>")
def rd_proxy(filename):
    return _rd_proxy_handler(filename)


@app.route("/tv_probe")
def tv_probe():
    return _tv_probe_handler()


@app.route("/tv_live_state")
def tv_live_state():
    return _tv_live_state_handler()


@app.route("/tv_direct_sub")
def tv_direct_sub():
    return _tv_direct_sub_handler()


@app.route("/api/kop/log", methods=["POST"])
def api_kop_log():
    return jsonify({"ok": True})


@app.route("/tv_direct", methods=["GET", "HEAD"])
def tv_direct():
    return _tv_direct_handler()


@app.route("/tv_audio", methods=["GET", "HEAD"])
def tv_audio():
    return _tv_audio_handler()


@app.route("/tv_remux", methods=["GET", "HEAD"])
def tv_remux():
    return _tv_remux_handler()


@app.route("/tv_hls/start")
def tv_hls_start():
    return _tv_hls_start_handler()


@app.route("/tv_hls/<hid>/<fname>")
def tv_hls_file(hid, fname):
    return _tv_hls_file_handler(hid, fname)


@app.route("/tv_stop", methods=["GET", "POST"])
def tv_stop():
    from rd_stream import _get_tv_session, _req_sid, _kill_proc
    sess = _get_tv_session(_req_sid())
    with sess["lock"]:
        for k in ("ff_proc", "aud_proc", "dir_sub_proc"):
            _kill_proc(sess.get(k))
            sess[k] = None
        _tv_hls_cleanup(sess)
        sess["vtt_lines"].clear()
        sess["vtt_lines"].append("WEBVTT\n\n")
    return jsonify({"ok": True, "sid": sess["sid"]})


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
    .carousel-container { display: flex; overflow-x: auto; gap: 12px; padding-bottom: 10px; scrollbar-width: none; -webkit-overflow-scrolling: touch; }
    .carousel-container::-webkit-scrollbar { display: none; }
    .season-card { background: #14100a; border: 1px solid rgba(251,191,36,0.2); border-radius: 10px; min-width: 105px; max-width: 105px; flex-shrink: 0; cursor: pointer; overflow: hidden; transition: border-color 0.2s, transform 0.15s; }
    .season-card.active { border-color: #fbbf24; box-shadow: 0 0 12px rgba(251,191,36,0.25); }
    .season-card:active { transform: scale(0.97); }
    .season-card img { width: 100%; height: 145px; object-fit: cover; }
    .season-title { color: #fde68a; font-size: 13px; font-weight: 800; padding: 8px 6px; text-align: center; }
    .season-progress-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 4px 0 10px; }
    .season-progress-track { flex: 1; height: 7px; border-radius: 99px; background: rgba(255,255,255,0.08); overflow: hidden; border: 1px solid rgba(251,191,36,0.18); }
    .season-progress-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #b45309, #fbbf24); border-radius: 99px; transition: width 0.25s ease; }
    .season-progress-txt { font-size: 12px; font-weight: 800; color: #fde68a; white-space: nowrap; }
    .episode-card { background: #14100a; border: 1px solid rgba(255,255,255,0.1); border-radius: 10px; min-width: 232px; max-width: 232px; flex-shrink: 0; cursor: pointer; overflow: hidden; position: relative; transition: border-color 0.2s; }
    .episode-card.ep-active { border-color: #fbbf24; box-shadow: 0 0 14px rgba(251,191,36,0.22); }
    .episode-card img { width: 100%; height: 125px; object-fit: cover; background: #0a0907; display: block; }
    .ep-badge { position: absolute; top: 8px; left: 8px; background: rgba(10,9,7,0.88); color: #fff; font-size: 12px; font-weight: 800; padding: 4px 8px; border-radius: 6px; border: 1px solid rgba(251,191,36,0.3); }
    .ep-watched-btn { position: absolute; top: 6px; right: 6px; min-width: 40px; min-height: 40px; border-radius: 99px; border: 1px solid rgba(255,255,255,0.22); background: rgba(10,9,7,0.82); color: #d6cfc2; font-size: 14px; font-weight: 900; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; touch-action: manipulation; }
    .ep-watched-btn.is-watched { background: rgba(251,191,36,0.22); border-color: #fbbf24; color: #fbbf24; }
    .ep-info { padding: 10px; }
    .ep-title { color: white; font-size: 14px; font-weight: bold; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-bottom: 4px; }
    .ep-desc { color: #a89f8f; font-size: 11px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
    '''
    return css, 200, {'Content-Type': 'text/css', 'Cache-Control': 'public, max-age=86400'}


@app.route('/kop_series.js')
def kop_series_js():
    js = r"""
    (function() {
      let watchedSet = new Set();
      try {
        const localArr = JSON.parse(localStorage.getItem('kop_watched_eps') || '[]');
        if (Array.isArray(localArr)) localArr.forEach(k => watchedSet.add(String(k).toLowerCase()));
      } catch(e) {}

      let currentSeriesContext = { sName: '', epCode: '', sNum: null, totalInSeason: 0 };

      function persistWatchedLocal() {
        try {
          localStorage.setItem('kop_watched_eps', JSON.stringify(Array.from(watchedSet).slice(-500)));
        } catch(e) {}
      }

      function syncWatchedToServer(epKey, watched) {
        fetch('/api/kop/watched_episodes', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ep_key: epKey, watched: !!watched })
        }).catch(() => {});
      }

      function updateSeasonProgressUI() {
        const cards = document.querySelectorAll('#episodes-carousel .episode-card');
        if (!cards.length) return;
        let seen = 0;
        cards.forEach(c => {
          const k = (c.dataset.wkey || '').toLowerCase();
          const isW = watchedSet.has(k);
          if (isW) seen++;
          const btn = c.querySelector('.ep-watched-btn');
          if (btn) {
            btn.classList.toggle('is-watched', isW);
            btn.textContent = isW ? '✓' : '○';
            btn.title = isW ? 'Marcar como no visto' : 'Marcar como visto';
          }
          const badge = c.querySelector('.ep-badge');
          const epCode = c.dataset.epcode || '';
          if (badge && epCode) {
            badge.innerHTML = epCode + (isW ? " <span style='color:#fbbf24'>✓</span>" : "");
          }
        });
        const pct = Math.round((seen / cards.length) * 100);
        const fill = document.getElementById('season-progress-fill');
        const txt = document.getElementById('season-progress-txt');
        if (fill) fill.style.width = pct + '%';
        if (txt) txt.textContent = `${seen}/${cards.length} vistos (${pct}%)`;
      }

      // Exposed so kop.js marks episode watched ONLY when playback actually starts
      window.kopMarkCurrentEpisodeWatched = function() {
        const q = (new URLSearchParams(window.location.search).get('q') || '').trim();
        const m = q.match(/(s\d+e\d+)/i);
        if (!m) return;
        const epCode = m[1].toUpperCase();
        const sName = (currentSeriesContext.sName || q.replace(/s\d+e\d+/i, '').trim()).toLowerCase();
        if (!sName) return;
        const wKey = (sName + '_' + epCode).toLowerCase();
        if (!watchedSet.has(wKey)) {
          watchedSet.add(wKey);
          persistWatchedLocal();
          syncWatchedToServer(wKey, true);
          updateSeasonProgressUI();
        }
      };

      function ensureProgressBar(et) {
        let row = document.getElementById('season-progress-row');
        if (!row && et && et.parentNode) {
          row = document.createElement('div');
          row.id = 'season-progress-row';
          row.className = 'season-progress-row';
          row.innerHTML = '<div class="season-progress-track"><div id="season-progress-fill" class="season-progress-fill"></div></div><div id="season-progress-txt" class="season-progress-txt">0/0 vistos</div>';
          et.parentNode.insertBefore(row, et.nextSibling);
        }
        return row;
      }

      function applyJsonEpisodeResults(d, fallbackUrl) {
        if (!d || !d.ok) { location.href = fallbackUrl; return; }
        const setCards = (listId, secId, html, emptyMsg) => {
          const list = document.getElementById(listId);
          if (list) {
            list.innerHTML = html || `<div style="padding:18px;color:#a89f8f;text-align:center;font-size:13px;">${emptyMsg}</div>`;
          } else {
            const sec = document.getElementById(secId);
            if (sec && html) {
              sec.querySelectorAll('.torrent-card').forEach(el => el.remove());
              sec.insertAdjacentHTML('beforeend', html);
            }
          }
        };
        setCards('dmm-cards-list', 'section-dmm', d.dmm_html, 'Sin enlaces Instant RD para este episodio.');
        setCards('direct-cards-list', 'section-direct', d.direct_html, 'Sin enlaces Torrentio/Directos aún.');
        setCards('nyaa-cards-list', 'section-nyaa', d.nyaa_html, 'Sin resultados en Nyaa.');

        const dmmTabCnt = document.querySelector('#tab-btn-dmm .tab-count');
        const dirTabCnt = document.getElementById('direct-tab-count');
        const nyaaTabCnt = document.getElementById('nyaa-tab-count');
        if (dmmTabCnt) dmmTabCnt.textContent = String(d.dmm_count || 0);
        if (dirTabCnt) dirTabCnt.textContent = String(d.direct_count || 0);
        if (nyaaTabCnt) nyaaTabCnt.textContent = String(d.nyaa_count || 0);

        if (window.__KOP_PAGE__) {
          window.__KOP_PAGE__.query = d.query || '';
          window.__KOP_PAGE__.pendingSearchId = d.pending_search_id || '';
          window.__KOP_PAGE__.pending_search_id = d.pending_search_id || '';
          window.__KOP_PAGE__.seasonNum = d.season_num || null;
          window.__KOP_PAGE__.episodeNum = d.episode_num || null;
          window.__KOP_PAGE__.season = d.season_num || 0;
          window.__KOP_PAGE__.episode = d.episode_num || 0;
          window.__KOP_PAGE__.nextEpUrl = d.next_ep_url || '';
          window.__KOP_PAGE__.nextEpLabel = d.next_ep_label || '';
          window.__KOP_PAGE__.prevEpUrl = d.prev_ep_url || '';
          window.__KOP_PAGE__.prevEpLabel = d.prev_ep_label || '';
          window.__KOP_PAGE__.next_ep_url = d.next_ep_url || '';
          window.__KOP_PAGE__.next_ep_label = d.next_ep_label || '';
          window.__KOP_PAGE__.prev_ep_url = d.prev_ep_url || '';
          window.__KOP_PAGE__.prev_ep_label = d.prev_ep_label || '';
        }

        const fab = document.getElementById('kop-next-ep-fab');
        if (fab) {
          if (d.next_ep_url && d.next_ep_label) {
            fab.innerHTML = '<span>▶ Siguiente: ' + d.next_ep_label + '</span>';
            fab.style.display = 'inline-flex';
            fab.onclick = function() { if (window.triggerSearchLoading) window.triggerSearchLoading(d.next_ep_label); window.location.href = d.next_ep_url; };
          } else { fab.style.display = 'none'; }
        }
        const pBtn = document.getElementById('kop-tv-prev-ep-btn');
        const nBtn = document.getElementById('kop-tv-next-ep-btn');
        if (pBtn) pBtn.style.display = d.prev_ep_url ? 'inline-flex' : 'none';
        if (nBtn) nBtn.style.display = d.next_ep_url ? 'inline-flex' : 'none';
        if (window.applyAllAddonPriorities) window.applyAllAddonPriorities();
        else if (window.applyAddonPriorityToCards) window.applyAddonPriorityToCards('section-direct');

        if (window.initPlayBtns) window.initPlayBtns();
        if (window.rebuildAllAddonTabs) window.rebuildAllAddonTabs();
        if (window.kopApplyAllSavedFilters) window.kopApplyAllSavedFilters();
        if (d.pending_search_id && window.kopStartProgressiveSearch) {
          window.kopStartProgressiveSearch(d.pending_search_id);
        }

        const savedTab = localStorage.getItem('kop_saved_tab');
        if (savedTab && typeof switchSectionTab === 'function') {
          if (savedTab === 'dmm' && (d.dmm_count || 0) > 0) switchSectionTab('dmm');
          else if (savedTab === 'direct' && (d.direct_count || 0) > 0) switchSectionTab('direct');
          else if (savedTab === 'nyaa' && (d.nyaa_count || 0) > 0) switchSectionTab('nyaa');
          else if ((d.dmm_count || 0) > 0) switchSectionTab('dmm');
          else if ((d.direct_count || 0) > 0) switchSectionTab('direct');
          else switchSectionTab('nyaa');
        } else if (typeof switchSectionTab === 'function') {
          if ((d.dmm_count || 0) > 0) switchSectionTab('dmm');
          else if ((d.direct_count || 0) > 0) switchSectionTab('direct');
          else switchSectionTab('nyaa');
        }
      }

      document.addEventListener("DOMContentLoaded", () => {
        const exp = document.getElementById('series-explorer');
        const q = new URLSearchParams(window.location.search).get('q') || '';
        if (!exp || !q) return;
        const mType = exp.getAttribute('data-media-type') || 'movie';
        const tId = exp.getAttribute('data-tmdb-id') || '';
        const iId = exp.getAttribute('data-imdb-id') || '';
        const sTitle = (exp.getAttribute('data-series-title') || q).replace(/S\d+E\d+/i, '').trim();
        if (mType === 'movie' && !/S\d+E\d+/i.test(q)) { exp.style.display = 'none'; return; }

        // Hydrate watched episodes from SQLite in background (1 call)
        fetch('/api/kop/watched_episodes').then(r => r.json()).then(data => {
          const keys = Array.isArray(data) ? data : (data && Array.isArray(data.keys) ? data.keys : (data && Array.isArray(data.items) ? data.items.map(x => x.ep_key).filter(Boolean) : []));
          if (keys.length) {
            keys.forEach(k => watchedSet.add(String(k).toLowerCase()));
            persistWatchedLocal();
            updateSeasonProgressUI();
          }
        }).catch(() => {});

        fetch(`/api/kop/tv_seasons?tmdb_id=${encodeURIComponent(tId)}&imdb_id=${encodeURIComponent(iId)}&q=${encodeURIComponent(sTitle)}`)
        .then(r => r.json()).then(d => {
          if (!d || !d.seasons || !d.seasons.length) return;
          exp.style.display = 'block';
          const sc = document.getElementById('seasons-carousel');
          sc.innerHTML = '';
          let first = null;
          const cName = (d.series_name || sTitle).replace(/S\d+E\d+/i, '').trim();
          currentSeriesContext.sName = cName;
          const useTid = d.tmdb_id || tId, useIid = d.imdb_id || iId;

          const urlEpMatch = q.match(/s(\d+)e(\d+)/i);
          const urlSeason = urlEpMatch ? String(parseInt(urlEpMatch[1], 10)) : '';

          d.seasons.forEach(s => {
            const card = document.createElement('div');
            card.className = 'season-card';
            card.dataset.s = String(s.season);
            card.innerHTML = `<img src="${s.poster || 'https://placehold.co/200x300/14100a/fde68a?text=Temp+'+s.season}" loading="lazy"><div class="season-title">Temp ${s.season} (${s.episode_count})</div>`;
            card.onclick = () => {
              document.querySelectorAll('.season-card').forEach(c => c.classList.remove('active'));
              card.classList.add('active');
              loadEps(useTid, useIid, s.season, cName);
            };
            sc.appendChild(card);
            if (!first) first = card;
          });
          const lastS = urlSeason || localStorage.getItem("kop_last_s_" + (useIid || useTid));
          const target = (lastS && document.querySelector(`.season-card[data-s="${lastS}"]`)) || first;
          if (target) target.click();
        }).catch(() => {});

        function loadEps(tid, iid, sNum, sName) {
          const ec = document.getElementById('episodes-carousel'), et = document.getElementById('episodes-title');
          if (!ec || !et) return;
          et.style.display = 'block';
          et.innerText = `Temporada ${sNum} — Cargando...`;
          ensureProgressBar(et);
          ec.innerHTML = '';
          currentSeriesContext.sNum = sNum;

          fetch(`/api/kop/tv_episodes?tmdb_id=${encodeURIComponent(tid)}&imdb_id=${encodeURIComponent(iid)}&season=${sNum}`)
          .then(r => r.json()).then(d => {
            const eps = (d && d.episodes) || [];
            et.innerText = `Temporada ${sNum} (${eps.length} capítulos)`;
            const curQ = (new URLSearchParams(window.location.search).get('q') || '').toUpperCase();
            const lowerName = sName.toLowerCase();

            // Single Set lookup per episode — zero JSON.parse inside loop!
            eps.forEach(ep => {
              const card = document.createElement('div');
              const epCode = `S${String(sNum).padStart(2,'0')}E${String(ep.episode).padStart(2,'0')}`;
              const wKey = (lowerName + '_' + epCode).toLowerCase();
              const isW = watchedSet.has(wKey);
              card.className = 'episode-card' + (curQ.includes(epCode) ? ' ep-active' : '');
              card.dataset.wkey = wKey;
              card.dataset.epcode = epCode;
              const th = ep.thumbnail || `https://placehold.co/230x125/14100a/fde68a?text=${epCode}`;
              card.innerHTML =
                `<div style="position:relative">` +
                  `<img src="${th}" loading="lazy">` +
                  `<div class="ep-badge">${epCode}${isW ? " <span style='color:#fbbf24'>✓</span>" : ""}</div>` +
                  `<button type="button" class="ep-watched-btn ${isW ? 'is-watched' : ''}" aria-label="Marcar episodio como visto">${isW ? '✓' : '○'}</button>` +
                `</div>` +
                `<div class="ep-info">` +
                  `<div class="ep-title">${ep.title || 'Episodio ' + ep.episode}</div>` +
                  `<div class="ep-desc">${ep.overview || ''}</div>` +
                `</div>`;

              // Manual tactile watched toggle (does NOT trigger episode switch)
              const wBtn = card.querySelector('.ep-watched-btn');
              if (wBtn) {
                wBtn.addEventListener('click', (ev) => {
                  ev.stopPropagation();
                  const nowW = !watchedSet.has(wKey);
                  if (nowW) watchedSet.add(wKey); else watchedSet.delete(wKey);
                  persistWatchedLocal();
                  syncWatchedToServer(wKey, nowW);
                  updateSeasonProgressUI();
                });
              }

              // Episode switch via lightweight JSON /api/search (~15x lighter than HTML)
              card.onclick = () => {
                document.querySelectorAll('.episode-card').forEach(c => c.classList.remove('ep-active'));
                card.classList.add('ep-active');
                try { localStorage.setItem("kop_last_s_" + (iid || tid), String(sNum)); } catch(e) {}
                if (window.kopSaveContinue) window.kopSaveContinue(epCode);
                const fullQ = sName + ' ' + epCode;
                const tUrl = `/?q=${encodeURIComponent(fullQ)}&type=tv&picked=1${tid ? ('&tmdb_id=' + tid) : ''}`;
                const apiUrl = `/api/search?q=${encodeURIComponent(fullQ)}&type=tv&picked=1${tid ? ('&tmdb_id=' + tid) : ''}`;
                history.replaceState(null, "", tUrl);
                const dSec = document.getElementById("section-dmm");
                const dirSec = document.getElementById("section-direct");
                if (dSec) dSec.style.opacity = "0.45";
                if (dirSec) dirSec.style.opacity = "0.45";

                fetch(apiUrl).then(r => r.json()).then(resp => {
                  if (dSec) dSec.style.opacity = "1";
                  if (dirSec) dirSec.style.opacity = "1";
                  applyJsonEpisodeResults(resp, tUrl);
                }).catch(() => { location.href = tUrl; });
              };
              ec.appendChild(card);
            });
            updateSeasonProgressUI();
          });
        }
      });
    })();
    """
    return js, 200, {'Content-Type': 'application/javascript', 'Cache-Control': 'public, max-age=86400'}


# ---------------------------------------------------------------------------
# Isolated Samsung Smart TV Environment (/tv — Tizen 4.0 / Chromium M56 ES5)
# Zero impact on mobile UI (/). Uses independent session sid=samsung_tv.
# ---------------------------------------------------------------------------
TV_CAST_LOCK = threading.Lock()
TV_CAST_STATE = {
    "seq": 0,
    "cmd_seq": 0,
    "cmd": None,
    "cast": None,
    "tv_last_seen": 0.0,
    "report": {},
}
_LAN_IP_CACHE = {"ts": 0.0, "ip": "127.0.0.1"}


def _get_lan_ip():
    now = time.time()
    if now - _LAN_IP_CACHE["ts"] < 15.0 and _LAN_IP_CACHE["ip"] != "127.0.0.1":
        return _LAN_IP_CACHE["ip"]
    ip = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.35)
        try:
            s.connect(("8.8.8.8", 80))
            cand = s.getsockname()[0]
            if cand and not cand.startswith("127."):
                ip = cand
        finally:
            s.close()
    except Exception:
        pass
    if ip == "127.0.0.1":
        try:
            cand = socket.gethostbyname(socket.gethostname())
            if cand and not cand.startswith("127."):
                ip = cand
        except Exception:
            pass
    _LAN_IP_CACHE["ts"] = now
    _LAN_IP_CACHE["ip"] = ip
    return ip


def _normalize_tv_cast_url(raw_u):
    u = str(raw_u or "").strip()
    if not u:
        return ""
    # Convert phone-local Flask URLs to relative paths so TV fetches from phone's LAN origin
    u = re.sub(r"^https?://(?:127\.0\.0\.1|localhost):5000(?=/|$)", "", u, flags=re.I)
    return u


def _format_tv_stream_items(raw_list, use_rd_default=False):
    out = []
    seen = set()
    for it in (raw_list or []):
        if not isinstance(it, dict):
            continue
        mag = str(it.get("detail_url") or it.get("magnet") or it.get("url") or "").strip()
        if not mag and it.get("hash"):
            mag = f"magnet:?xt=urn:btih:{str(it.get('hash')).strip()}"
        if not mag:
            continue
        if mag in seen:
            continue
        seen.add(mag)
        title = str(it.get("title") or "Stream").strip()
        low = (title + " " + str(it.get("codec") or "") + " " + str(it.get("quality") or "") + " " + str(it.get("audio") or "")).lower()
        is_http = bool(it.get("is_direct_http")) or mag.lower().startswith("http://") or mag.lower().startswith("https://")
        is_portal = is_http and (not bool(it.get("is_direct_http"))) and bool(re.search(r"dontorrent|grantorrent|mejortorrent|cinecalidad|mega-mkv", mag, re.I)) and not bool(re.search(r"\.(mkv|mp4|avi|m3u8)($|\?)|/rd_proxy/|addonlatam|lzid\.me|lat-add|real-debrid|debrid|pixeldrain|workers\.dev|cloudflare|:5000/|webstreamr", mag, re.I))
        if is_portal:
            continue
        is_hevc = bool(re.search(r"hevc|h\.?265|x265|10bit|10-bit|av1|vp9", low))
        is_h264 = bool(re.search(r"h\.?264|x264|avc", low)) or (not is_hevc)
        is_4k = bool(it.get("is_4k_hdr") or re.search(r"2160p|\b4k\b|uhd", low))
        is_lat = bool(it.get("is_latino") or re.search(r"latino|lat\b|dual|espa[ñn]ol|castellano|🇲🇽|🇪🇸", low))
        inst_rd = bool(it.get("instant_rd") or it.get("is_torbox"))
        qual = str(it.get("quality") or ("1080p" if "1080" in low else ("720p" if "720" in low else "HD"))).strip()
        size = str(it.get("size") or "").strip()
        src = str(it.get("source") or "Fuente").strip()
        try:
            seeds = int(str(it.get("seeds_int") or it.get("seeds") or 0).replace(",", "").strip())
        except Exception:
            seeds = 0
        # TV playability score: strongly prefer Direct HTTP / Instant RD + H.264 + Latino + 1080p/720p
        is_p2p = (not is_http) and (not inst_rd)
        tv_score = 0
        if is_http:
            tv_score += 110
        elif inst_rd:
            tv_score += 95
        else:
            tv_score -= 60
        if is_h264 and not is_hevc:
            tv_score += 36
        elif is_hevc:
            tv_score -= 16
        if is_lat:
            tv_score += 24
        if not is_4k:
            tv_score += 14
        else:
            tv_score -= 14
        if "1080" in qual:
            tv_score += 12
        elif "720" in qual:
            tv_score += 8
        tv_score += min(15, seeds // 10)
        out.append({
            "title": title[:140],
            "url": mag,
            "is_http": is_http,
            "is_p2p": is_p2p,
            "use_rd": bool((not is_http) and (use_rd_default or inst_rd or bool(REAL_DEBRID_API_KEY))),
            "quality": qual[:18],
            "size": size[:20],
            "source": src[:34],
            "is_latino": is_lat,
            "is_hevc": is_hevc,
            "is_h264": is_h264,
            "is_4k": is_4k,
            "instant_rd": inst_rd,
            "seeds": seeds,
            "tv_score": tv_score,
        })
    out.sort(key=lambda x: x["tv_score"], reverse=True)
    return out


@app.route("/api/tv/cast", methods=["POST"])
def api_tv_cast():
    d = request.get_json(silent=True) or {}
    raw_url = _normalize_tv_cast_url(d.get("url") or "")
    if not raw_url:
        return jsonify({"ok": False, "error": "Falta URL de video"}), 400
    sub_url = _normalize_tv_cast_url(d.get("sub_url") or "")
    title = str(d.get("title") or "The Kop Cinema").strip()[:160]
    offset = 0
    try:
        offset = max(0, int(float(d.get("offset") or 0)))
    except Exception:
        offset = 0
    audio_idx = -1
    try:
        if d.get("audio_idx") is not None:
            audio_idx = int(d.get("audio_idx"))
    except Exception:
        audio_idx = -1
    payload = {
        "url": raw_url,
        "title": title,
        "poster": str(d.get("poster") or "").strip(),
        "sub_url": sub_url,
        "tmdb_id": str(d.get("tmdb_id") or "").strip(),
        "media_type": str(d.get("media_type") or "movie").strip(),
        "season": int(d.get("season") or 0) if str(d.get("season") or "").isdigit() else 0,
        "episode": int(d.get("episode") or 0) if str(d.get("episode") or "").isdigit() else 0,
        "offset": offset,
        "audio_idx": audio_idx,
        "ts": time.time(),
    }
    with TV_CAST_LOCK:
        TV_CAST_STATE["seq"] = int(TV_CAST_STATE.get("seq") or 0) + 1
        TV_CAST_STATE["cast"] = payload
        seq = TV_CAST_STATE["seq"]
        tv_connected = (time.time() - float(TV_CAST_STATE.get("tv_last_seen") or 0)) < 12.0
    lan_ip = _get_lan_ip()
    return jsonify({
        "ok": True,
        "seq": seq,
        "tv_connected": tv_connected,
        "tv_url": f"http://{lan_ip}:5000/tv",
    })


@app.route("/api/tv/poll")
def api_tv_poll():
    now = time.time()
    with TV_CAST_LOCK:
        TV_CAST_STATE["tv_last_seen"] = now
        out = {
            "ok": True,
            "seq": int(TV_CAST_STATE.get("seq") or 0),
            "cmd_seq": int(TV_CAST_STATE.get("cmd_seq") or 0),
            "cmd": TV_CAST_STATE.get("cmd"),
            "cast": TV_CAST_STATE.get("cast"),
            "server_now": now,
            "lan_ip": _get_lan_ip(),
            "tv_url": f"http://{_get_lan_ip()}:5000/tv",
        }
    return jsonify(out)


@app.route("/api/tv/cmd", methods=["POST"])
def api_tv_cmd():
    d = request.get_json(silent=True) or {}
    action = str(d.get("action") or "").strip().lower()
    if not action:
        return jsonify({"ok": False, "error": "Falta acción"}), 400
    with TV_CAST_LOCK:
        TV_CAST_STATE["cmd_seq"] = int(TV_CAST_STATE.get("cmd_seq") or 0) + 1
        TV_CAST_STATE["cmd"] = {"action": action, "value": d.get("value"), "ts": time.time()}
        cseq = TV_CAST_STATE["cmd_seq"]
    return jsonify({"ok": True, "cmd_seq": cseq})


@app.route("/api/tv/report", methods=["POST"])
def api_tv_report():
    d = request.get_json(silent=True) or {}
    with TV_CAST_LOCK:
        TV_CAST_STATE["tv_last_seen"] = time.time()
        TV_CAST_STATE["report"] = {
            "state": str(d.get("state") or "idle")[:24],
            "title": str(d.get("title") or "")[:120],
            "pos": int(d.get("pos") or 0),
            "dur": int(d.get("dur") or 0),
            "vcodec": str(d.get("vcodec") or "")[:20],
            "vtrans": bool(d.get("vtrans", False)),
            "ts": time.time(),
        }
    return jsonify({"ok": True})


@app.route("/api/tv/streams")
def api_tv_streams():
    q = request.args.get("q", "").strip()
    req_type = request.args.get("type", "").strip().lower()
    req_id = request.args.get("tmdb_id", "").strip()
    picked = request.args.get("picked", "1")
    if not q:
        return jsonify({"ok": False, "streams": [], "error": "Falta búsqueda"})
    res = _execute_search(q, req_type, req_id, picked)
    if res.get("redirect_url"):
        return jsonify({"ok": True, "streams": [], "redirect": res["redirect_url"]})

    # Combine DMM, Direct, Nyaa and sort for Samsung TV compatibility
    combined = (res.get("dmm_results") or []) + (res.get("direct_results") or []) + (res.get("nyaa_results") or [])
    streams = _format_tv_stream_items(combined, use_rd_default=bool(REAL_DEBRID_API_KEY))
    subs_out = []
    for sb in (res.get("subtitles") or [])[:12]:
        if isinstance(sb, dict) and (sb.get("link") or sb.get("url")):
            raw_sl = str(sb.get("link") or sb.get("url"))
            sub_u = raw_sl if raw_sl.startswith("/sub_dl") else ("/sub_dl?url=" + urllib.parse.quote(raw_sl, safe=""))
            subs_out.append({
                "label": str(sb.get("uploader") or sb.get("title") or sb.get("lang") or "Español")[:65],
                "url": sub_u,
            })
    m = res.get("meta") or {}
    return jsonify({
        "ok": True,
        "query": q,
        "title": m.get("title_latino") or res.get("target_es") or q,
        "year": m.get("year") or "",
        "rating": m.get("rating") or "",
        "poster": m.get("poster_url") or m.get("poster") or "",
        "overview": m.get("overview") or "",
        "genres": m.get("genres") or [],
        "media_type": m.get("media_type") or req_type or "movie",
        "tmdb_id": str(m.get("tmdb_id") or req_id or ""),
        "imdb_id": str(m.get("imdb_id") or ""),
        "pending_id": res.get("pending_search_id") or "",
        "streams": streams[:40],
        "subtitles": subs_out,
    })


@app.route("/api/tv/streams_poll")
def api_tv_streams_poll():
    s_id = request.args.get("id", "").strip()
    if not s_id:
        return jsonify({"ok": True, "done": True, "streams": []})
    with pending_searches_lock:
        entry = PENDING_SEARCHES.get(s_id)
    if not entry:
        return jsonify({"ok": True, "done": True, "streams": []})

    still_running = []
    match_ctx = entry.get("match_ctx")
    for fut_item in entry.get("futures", []):
        if len(fut_item) == 3:
            kind, f, id_ver = fut_item
        else:
            kind, f = fut_item
            id_ver = kind in ("dmm", "latam_shared")
        if f.done():
            try:
                r = f.result() or []
            except Exception:
                r = []
            r = _filter_matching_results(r, match_ctx, id_verified=id_ver)
            if kind == "dmm":
                entry["dmm_results"].extend(r)
            elif kind == "latam_shared":
                for it in r:
                    c_it = dict(it)
                    c_it["instant_rd"] = True
                    entry["dmm_results"].append(c_it)
            elif kind == "nyaa":
                entry["nyaa_results"].extend(r)
            else:
                entry["direct_results"].extend(r)
        else:
            still_running.append((kind, f, id_ver))
    entry["futures"] = still_running
    done = (len(still_running) == 0) or ((time.time() - entry.get("start_time", time.time())) > 18)
    combined = (entry.get("dmm_results") or []) + (entry.get("direct_results") or []) + (entry.get("nyaa_results") or [])
    streams = _format_tv_stream_items(combined, use_rd_default=bool(REAL_DEBRID_API_KEY))
    subs_out = []
    fut_subs = entry.get("fut_subs")
    if fut_subs is not None and fut_subs.done():
        try:
            sr = fut_subs.result() or []
            if sr:
                entry["subtitles"] = sr
        except Exception:
            pass
        entry["fut_subs"] = None
    for sb in (entry.get("subtitles") or [])[:12]:
        if isinstance(sb, dict) and (sb.get("link") or sb.get("url")):
            raw_sl = str(sb.get("link") or sb.get("url"))
            sub_u = raw_sl if raw_sl.startswith("/sub_dl") else ("/sub_dl?url=" + urllib.parse.quote(raw_sl, safe=""))
            subs_out.append({
                "label": str(sb.get("uploader") or sb.get("title") or sb.get("lang") or "Español")[:65],
                "url": sub_u,
            })
    if done:
        with pending_searches_lock:
            PENDING_SEARCHES.pop(s_id, None)
    return jsonify({"ok": True, "done": done, "streams": streams[:45], "subtitles": subs_out})


@app.route("/tv")
def kop_samsung_tv_page():
    """100% Isolated Samsung Smart TV (Tizen 4.0 / Chromium M56 / ES5) Cinema UI."""
    lan_ip = _get_lan_ip()
    tv_url = f"http://{lan_ip}:5000/tv"
    html = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no">
<title>The Kop Cinema · Modo Samsung TV</title>
<link rel="preconnect" href="https://image.tmdb.org" crossorigin>
<link rel="dns-prefetch" href="https://image.tmdb.org">
<link rel="dns-prefetch" href="https://img.youtube.com">
<script src="https://cdn.jsdelivr.net/npm/hls.js@0.14.17/dist/hls.min.js"></script>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
html {
  width: 100%;
  min-height: 100%;
  background: #0B0A08;
  overflow-x: hidden;
}
body {
  width: 100%;
  min-height: 100%;
  background: #0B0A08;
  color: #F5F2EB;
  font-family: Arial, Helvetica, sans-serif;
  overflow-x: hidden;
  -webkit-font-smoothing: antialiased;
}
button, input {
  font-family: Arial, Helvetica, sans-serif;
  outline: none;
}
.tv-focusable:focus,
.tv-focusable:hover {
  border-color: #E5B828 !important;
  outline: 2px solid #FDE68A !important;
  outline-offset: 1px;
}

/* Header */
.tv-header {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  height: 74px;
  background: #141210;
  border-bottom: 2px solid rgba(229, 184, 40, 0.25);
  z-index: 50;
  padding: 0 18px;
  -webkit-transform: translateZ(0);
  transform: translateZ(0);
  will-change: transform;
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
}
.tv-brand {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  margin-right: 10px;
}
.tv-logo {
  font-size: 18px;
  font-weight: 900;
  letter-spacing: 1px;
  color: #E5B828;
  white-space: nowrap;
}
.tv-badge {
  margin-left: 8px;
  background: #1C1A16;
  border: 1px solid #E5B828;
  color: #FDE68A;
  font-size: 11px;
  font-weight: 800;
  padding: 2px 7px;
  border-radius: 99px;
  white-space: nowrap;
}
.tv-nav {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
}
.tv-tab {
  background: #1C1A16;
  border: 2px solid rgba(245, 242, 235, 0.14);
  color: #D6D0C4;
  font-size: 13px;
  font-weight: 700;
  padding: 7px 11px;
  border-radius: 10px;
  cursor: pointer;
  margin-right: 6px;
  white-space: nowrap;
}
.tv-tab.active {
  background: #E5B828;
  border-color: #F5C542;
  color: #0B0A08;
  font-weight: 900;
}
.tv-cast-status {
  background: #1C1A16;
  border: 1px solid rgba(16, 185, 129, 0.55);
  color: #A7F3D0;
  font-size: 12px;
  font-weight: 700;
  padding: 6px 11px;
  border-radius: 99px;
  white-space: nowrap;
  margin-left: 6px;
}
.tv-cast-status.is-casting {
  background: #E5B828;
  border-color: #FDE68A;
  color: #0B0A08;
}

/* Main Content */
.tv-main {
  padding: 82px 24px 44px 24px;
  min-height: 100vh;
}
.tv-banner {
  background: #141210;
  border: 1px solid rgba(229, 184, 40, 0.24);
  border-radius: 12px;
  padding: 10px 18px;
  margin-bottom: 14px;
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
}
.tv-banner-txt {
  font-size: 14px;
  color: #D6D0C4;
  line-height: 1.35;
}
.tv-banner-txt b { color: #FDE68A; }
.tv-banner-url {
  font-size: 13px;
  font-weight: 800;
  color: #E5B828;
  background: #0B0A08;
  border: 1px solid rgba(229, 184, 40, 0.35);
  padding: 5px 11px;
  border-radius: 8px;
  margin-left: 14px;
  white-space: nowrap;
}

/* Mobile-parity Filter Panel (Chromium M56 safe) */
.tv-filter-panel {
  background: #141210;
  border: 1px solid rgba(229, 184, 40, 0.22);
  border-radius: 14px;
  padding: 12px 16px 6px 16px;
  margin-bottom: 18px;
}
.tv-filter-row {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: flex-start;
  align-items: flex-start;
  margin-bottom: 6px;
}
.tv-filter-lbl {
  width: 98px;
  -webkit-flex-shrink: 0;
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 900;
  text-transform: uppercase;
  letter-spacing: 0.6px;
  color: #E5B828;
  padding-top: 8px;
  margin-right: 10px;
}
.tv-filter-chips {
  -webkit-flex: 1;
  flex: 1;
  min-width: 0;
  font-size: 0;
}
.tv-fchip {
  display: inline-block;
  background: #1C1A16;
  border: 2px solid rgba(245, 242, 235, 0.13);
  color: #D6D0C4;
  font-size: 13px;
  font-weight: 700;
  padding: 6px 12px;
  border-radius: 99px;
  cursor: pointer;
  margin: 0 7px 7px 0;
  vertical-align: top;
}
.tv-fchip.active {
  background: #E5B828;
  border-color: #F5C542;
  color: #0B0A08;
  font-weight: 900;
}
.tv-fchip.reset {
  border-color: rgba(229, 184, 40, 0.45);
  color: #FDE68A;
}

.tv-sec-bar {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
  margin: 0 0 14px 0;
}
.tv-sec-title {
  font-size: 20px;
  font-weight: 800;
  color: #FDE68A;
  margin: 0;
  letter-spacing: 0.4px;
}
.tv-sec-meta {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
}
.tv-sec-count {
  font-size: 13px;
  font-weight: 700;
  color: #B8B0A0;
  background: #141210;
  border: 1px solid rgba(245, 242, 235, 0.12);
  padding: 5px 12px;
  border-radius: 99px;
}
.tv-load-more-wrap {
  text-align: center;
  margin-top: 10px;
  display: none;
}
.tv-load-more-btn {
  background: #1C1A16;
  border: 2px solid #E5B828;
  color: #FDE68A;
  font-size: 16px;
  font-weight: 900;
  padding: 13px 34px;
  border-radius: 12px;
  cursor: pointer;
}
.tv-load-more-btn:disabled {
  opacity: 0.55;
  cursor: default;
}

/* Search Panel */
.tv-search-panel {
  display: none;
  margin-bottom: 24px;
  background: #141210;
  border: 1px solid rgba(229, 184, 40, 0.25);
  border-radius: 14px;
  padding: 18px;
}
.tv-search-row {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
}
.tv-search-inp {
  -webkit-flex: 1;
  flex: 1;
  height: 52px;
  background: #0B0A08;
  border: 2px solid rgba(229, 184, 40, 0.35);
  border-radius: 10px;
  color: #F5F2EB;
  font-size: 20px;
  padding: 0 16px;
  margin-right: 12px;
}
.tv-search-btn {
  height: 52px;
  padding: 0 28px;
  border-radius: 10px;
  border: 2px solid #F5C542;
  background: #E5B828;
  color: #0B0A08;
  font-size: 18px;
  font-weight: 900;
  cursor: pointer;
}
.tv-quick-row {
  margin-top: 12px;
}
.tv-qchip {
  display: inline-block;
  background: #1C1A16;
  border: 2px solid rgba(245, 242, 235, 0.14);
  color: #F5F2EB;
  font-size: 14px;
  font-weight: 700;
  padding: 7px 14px;
  border-radius: 99px;
  cursor: pointer;
  margin: 0 8px 8px 0;
}

/* Poster Grid (7 columns horizontal, Chromium M56 safe & smooth scroll) */
.tv-grid {
  font-size: 0;
  margin-right: -1.0%;
}
.tv-card {
  display: inline-block;
  vertical-align: top;
  width: 13.28%;
  margin: 0 1.0% 14px 0;
  background: #141210;
  border: 2px solid rgba(245, 242, 235, 0.10);
  border-radius: 10px;
  overflow: hidden;
  cursor: pointer;
  text-align: left;
  position: relative;
  contain: layout style;
}
.tv-card-img-box {
  width: 100%;
  height: 224px;
  background: #1C1A16;
  position: relative;
  overflow: hidden;
  contain: layout paint;
}
.tv-card-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.tv-card-rate {
  position: absolute;
  top: 6px;
  right: 6px;
  background: rgba(11, 10, 8, 0.88);
  border: 1px solid #E5B828;
  color: #FDE68A;
  font-size: 11px;
  font-weight: 800;
  padding: 2px 6px;
  border-radius: 6px;
}
.tv-card-type {
  position: absolute;
  top: 6px;
  left: 6px;
  background: rgba(11, 10, 8, 0.85);
  color: #F5F2EB;
  font-size: 10px;
  font-weight: 800;
  padding: 2px 6px;
  border-radius: 6px;
}
.tv-card-info {
  padding: 8px 9px 9px 9px;
}
.tv-card-title {
  font-size: 13px;
  font-weight: 800;
  color: #F5F2EB;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  margin-bottom: 3px;
}
.tv-card-year {
  font-size: 11px;
  color: #B8B0A0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tv-card-prog {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 5px;
  background: rgba(11, 10, 8, 0.85);
}
.tv-card-prog-fill {
  height: 100%;
  background: #E5B828;
}
.tv-card-resume {
  position: absolute;
  left: 6px;
  bottom: 9px;
  background: rgba(11, 10, 8, 0.90);
  border: 1px solid #E5B828;
  color: #FDE68A;
  font-size: 10px;
  font-weight: 800;
  padding: 2px 6px;
  border-radius: 5px;
}
.tv-empty {
  background: #141210;
  border: 1px solid rgba(245, 242, 235, 0.1);
  border-radius: 12px;
  padding: 34px 20px;
  text-align: center;
  font-size: 17px;
  color: #FDE68A;
}

/* Preview Modal (Trailer + Synopsis + Watch Button) */
.tv-preview-ov {
  display: none;
  position: fixed;
  top: 0; left: 0; right: 0; bottom: 0;
  background: #0B0A08;
  z-index: 110;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 18px 32px 24px 32px;
}
.tv-prev-top {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
  margin-bottom: 14px;
  padding-bottom: 10px;
  border-bottom: 1px solid rgba(229, 184, 40, 0.22);
}
.tv-prev-top-lbl {
  font-size: 14px;
  font-weight: 800;
  color: #FDE68A;
  letter-spacing: 0.4px;
}
.tv-prev-body {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: stretch;
  align-items: stretch;
}
.tv-prev-trailer-col {
  width: 56%;
  margin-right: 24px;
  -webkit-flex-shrink: 0;
  flex-shrink: 0;
}
.tv-prev-sec-hdr {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
  margin-bottom: 8px;
}
.tv-prev-sec-lbl {
  font-size: 12px;
  font-weight: 900;
  text-transform: uppercase;
  letter-spacing: 0.7px;
  color: #E5B828;
}
.tv-prev-stop-tr {
  background: #1C1A16;
  border: 2px solid rgba(229, 184, 40, 0.45);
  color: #FDE68A;
  font-size: 12px;
  font-weight: 800;
  padding: 4px 12px;
  border-radius: 8px;
  cursor: pointer;
  display: none;
}
.tv-prev-trailer-box {
  width: 100%;
  height: 368px;
  background: #141210;
  border: 2px solid rgba(229, 184, 40, 0.26);
  border-radius: 14px;
  overflow: hidden;
  position: relative;
}
.tv-prev-tr-bg {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  opacity: 0.72;
}
.tv-prev-tr-scrim {
  position: absolute;
  top: 0; left: 0; right: 0; bottom: 0;
  background: rgba(11, 10, 8, 0.42);
  display: -webkit-flex;
  display: flex;
  -webkit-flex-direction: column;
  flex-direction: column;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: center;
  justify-content: center;
  padding: 16px;
  text-align: center;
}
.tv-prev-tr-play {
  background: #E5B828;
  border: 2px solid #FDE68A;
  color: #0B0A08;
  font-size: 18px;
  font-weight: 900;
  padding: 14px 28px;
  border-radius: 99px;
  cursor: pointer;
}
.tv-prev-tr-note {
  margin-top: 10px;
  font-size: 13px;
  font-weight: 700;
  color: #F5F2EB;
  background: rgba(11, 10, 8, 0.75);
  padding: 5px 12px;
  border-radius: 99px;
}
.tv-prev-iframe {
  width: 100%;
  height: 100%;
  border: 0;
  display: block;
  background: #000000;
}
.tv-prev-info-col {
  -webkit-flex: 1;
  flex: 1;
  min-width: 0;
  display: -webkit-flex;
  display: flex;
  -webkit-flex-direction: column;
  flex-direction: column;
}
.tv-prev-head-card {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: flex-start;
  align-items: flex-start;
  margin-bottom: 14px;
}
.tv-prev-poster {
  width: 96px;
  height: 140px;
  object-fit: cover;
  border-radius: 10px;
  background: #1C1A16;
  border: 1px solid rgba(229, 184, 40, 0.28);
  margin-right: 16px;
  -webkit-flex-shrink: 0;
  flex-shrink: 0;
}
.tv-prev-head-txt {
  -webkit-flex: 1;
  flex: 1;
  min-width: 0;
}
.tv-prev-badge {
  display: inline-block;
  background: #1C1A16;
  border: 1px solid #E5B828;
  color: #FDE68A;
  font-size: 11px;
  font-weight: 900;
  padding: 3px 9px;
  border-radius: 99px;
  margin-bottom: 7px;
  letter-spacing: 0.5px;
}
.tv-prev-title {
  font-size: 26px;
  font-weight: 900;
  color: #F5F2EB;
  line-height: 1.18;
  margin-bottom: 8px;
}
.tv-prev-meta {
  font-size: 14px;
  font-weight: 700;
  color: #FDE68A;
  line-height: 1.4;
}
.tv-prev-ovw-box {
  background: #141210;
  border: 1px solid rgba(245, 242, 235, 0.12);
  border-radius: 12px;
  padding: 14px 16px;
  -webkit-flex: 1;
  flex: 1;
  display: -webkit-flex;
  display: flex;
  -webkit-flex-direction: column;
  flex-direction: column;
}
.tv-prev-ovw-txt {
  font-size: 15px;
  line-height: 1.55;
  color: #E2DDD2;
  margin-top: 6px;
  max-height: 162px;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
}
.tv-prev-cast {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid rgba(245, 242, 235, 0.08);
  font-size: 13px;
  color: #B8B0A0;
  display: none;
}
.tv-prev-cast b { color: #FDE68A; }
.tv-prev-actions {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid rgba(229, 184, 40, 0.22);
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
}
.tv-prev-watch-btn {
  -webkit-flex: 1;
  flex: 1;
  background: #10B981;
  border: 2px solid #34D399;
  color: #04150E;
  font-size: 20px;
  font-weight: 900;
  padding: 15px 28px;
  border-radius: 12px;
  cursor: pointer;
  margin-right: 14px;
  letter-spacing: 0.3px;
}
.tv-prev-sec-btn {
  background: #1C1A16;
  border: 2px solid rgba(229, 184, 40, 0.42);
  color: #FDE68A;
  font-size: 16px;
  font-weight: 800;
  padding: 15px 24px;
  border-radius: 12px;
  cursor: pointer;
  white-space: nowrap;
}

/* Detail & Sources Modal */
.tv-detail-ov {
  display: none;
  position: fixed;
  top: 0; left: 0; right: 0; bottom: 0;
  background: #0B0A08;
  z-index: 120;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 24px 44px;
}
.tv-detail-top {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
  margin-bottom: 18px;
  padding-bottom: 12px;
  border-bottom: 1px solid rgba(229, 184, 40, 0.22);
}
.tv-back-btn {
  background: #1C1A16;
  border: 2px solid rgba(229, 184, 40, 0.4);
  color: #FDE68A;
  font-size: 16px;
  font-weight: 800;
  padding: 10px 20px;
  border-radius: 10px;
  cursor: pointer;
}
.tv-detail-cols {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: flex-start;
  align-items: flex-start;
}
.tv-detail-left {
  width: 320px;
  margin-right: 28px;
  -webkit-flex-shrink: 0;
  flex-shrink: 0;
}
.tv-detail-poster {
  width: 100%;
  height: 440px;
  object-fit: cover;
  border-radius: 12px;
  background: #1C1A16;
  border: 1px solid rgba(245, 242, 235, 0.14);
  display: block;
  margin-bottom: 14px;
}
.tv-detail-title {
  font-size: 26px;
  font-weight: 900;
  color: #F5F2EB;
  margin-bottom: 6px;
}
.tv-detail-meta {
  font-size: 15px;
  color: #FDE68A;
  margin-bottom: 12px;
}
.tv-detail-ovw {
  font-size: 14px;
  line-height: 1.5;
  color: #C9C2B4;
  margin-bottom: 16px;
}
.tv-play-best {
  width: 100%;
  padding: 15px 18px;
  border-radius: 12px;
  border: 2px solid #34D399;
  background: #10B981;
  color: #04150E;
  font-size: 18px;
  font-weight: 900;
  cursor: pointer;
  margin-bottom: 10px;
}
.tv-detail-right {
  -webkit-flex: 1;
  flex: 1;
  min-width: 0;
}
.tv-ep-bar {
  margin-bottom: 16px;
  background: #141210;
  border: 1px solid rgba(245, 242, 235, 0.1);
  border-radius: 12px;
  padding: 12px 14px;
}
.tv-ep-lbl {
  font-size: 14px;
  font-weight: 800;
  color: #E5B828;
  margin-bottom: 8px;
}
.tv-chip-row {
  max-height: 150px;
  overflow-y: auto;
}
.tv-ep-chip {
  display: inline-block;
  background: #1C1A16;
  border: 2px solid rgba(245, 242, 235, 0.14);
  color: #F5F2EB;
  font-size: 14px;
  font-weight: 700;
  padding: 7px 13px;
  border-radius: 8px;
  cursor: pointer;
  margin: 0 8px 8px 0;
}
.tv-ep-chip.active {
  background: #E5B828;
  border-color: #F5C542;
  color: #0B0A08;
  font-weight: 900;
}
.tv-stream-row {
  width: 100%;
  background: #141210;
  border: 2px solid rgba(245, 242, 235, 0.12);
  border-radius: 12px;
  padding: 13px 16px;
  margin-bottom: 10px;
  cursor: pointer;
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
  text-align: left;
  color: #F5F2EB;
}
.tv-st-info {
  -webkit-flex: 1;
  flex: 1;
  min-width: 0;
  margin-right: 14px;
}
.tv-st-title {
  font-size: 15px;
  font-weight: 800;
  color: #F5F2EB;
  margin-bottom: 5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tv-st-tags {
  font-size: 13px;
  color: #B8B0A0;
}
.tv-st-tag {
  display: inline-block;
  background: #1C1A16;
  border: 1px solid rgba(245, 242, 235, 0.14);
  padding: 2px 7px;
  border-radius: 6px;
  margin-right: 6px;
  font-weight: 700;
  font-size: 12px;
}
.tv-st-tag.gold { border-color: #E5B828; color: #FDE68A; }
.tv-st-tag.green { border-color: #10B981; color: #6EE7B7; }
.tv-st-play-pill {
  background: #10B981;
  color: #04150E;
  font-size: 14px;
  font-weight: 900;
  padding: 8px 16px;
  border-radius: 9px;
  white-space: nowrap;
}

/* Fullscreen TV Player */
.tv-player-ov {
  display: none;
  position: fixed;
  top: 0; left: 0; right: 0; bottom: 0;
  width: 100%;
  height: 100vh;
  background: #000000;
  z-index: 300;
  overflow: hidden;
}
.tv-video {
  width: 100%;
  height: 100%;
  background: #000000;
  object-fit: contain;
  display: block;
}
.tv-sub-box {
  position: absolute;
  left: 6%;
  right: 6%;
  bottom: 112px;
  text-align: center;
  z-index: 310;
  pointer-events: none;
}
.tv-sub-text {
  display: inline-block;
  background: rgba(0, 0, 0, 0.72);
  color: #FDE68A;
  font-size: 30px;
  font-weight: 800;
  line-height: 1.32;
  padding: 6px 16px;
  border-radius: 8px;
  text-shadow: 0 2px 6px #000000;
}
.tv-sub-box.sz-lg .tv-sub-text { font-size: 38px; }
.tv-sub-box.sz-xl .tv-sub-text { font-size: 46px; }
.tv-player-hud {
  position: absolute;
  top: 0; left: 0; right: 0; bottom: 0;
  z-index: 320;
  pointer-events: none;
}
.tv-player-hud.is-hidden .tv-p-top,
.tv-player-hud.is-hidden .tv-p-bot {
  display: none;
}
.tv-p-top {
  position: absolute;
  top: 0; left: 0; right: 0;
  padding: 20px 28px;
  background: linear-gradient(to bottom, rgba(0,0,0,0.88), rgba(0,0,0,0));
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
  pointer-events: auto;
}
.tv-p-title {
  font-size: 22px;
  font-weight: 900;
  color: #F5F2EB;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  margin-right: 16px;
}
.tv-p-meta {
  font-size: 14px;
  color: #FDE68A;
  font-weight: 700;
}
.tv-p-bot {
  position: absolute;
  left: 0; right: 0; bottom: 0;
  padding: 18px 28px 24px 28px;
  background: linear-gradient(to top, rgba(0,0,0,0.92), rgba(0,0,0,0));
  pointer-events: auto;
}
.tv-prog-wrap {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  margin-bottom: 14px;
}
.tv-time {
  font-size: 16px;
  font-weight: 800;
  color: #FDE68A;
  min-width: 82px;
}
.tv-time.right { text-align: right; }
.tv-prog-track {
  -webkit-flex: 1;
  flex: 1;
  height: 12px;
  background: rgba(245, 242, 235, 0.22);
  border-radius: 6px;
  margin: 0 14px;
  position: relative;
  cursor: pointer;
}
.tv-prog-fill {
  height: 100%;
  width: 0%;
  background: #E5B828;
  border-radius: 6px;
}
.tv-p-btns {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
  -webkit-justify-content: space-between;
  justify-content: space-between;
}
.tv-p-group {
  display: -webkit-flex;
  display: flex;
  -webkit-align-items: center;
  align-items: center;
}
.tv-p-btn {
  background: #1C1A16;
  border: 2px solid rgba(245, 242, 235, 0.2);
  color: #F5F2EB;
  font-size: 13px;
  font-weight: 800;
  padding: 9px 11px;
  border-radius: 10px;
  cursor: pointer;
  margin-right: 7px;
  white-space: nowrap;
}
.tv-p-btn:last-child {
  margin-right: 0;
}
.tv-p-btn.play {
  background: #10B981;
  border-color: #10B981;
  color: #0B0A08;
  padding: 9px 16px;
  font-size: 14px;
}
.tv-p-btn.gold {
  background: #141210;
  border-color: #E5B828;
  color: #FDE68A;
}
.tv-p-loader {
  position: absolute;
  top: 50%;
  left: 50%;
  -webkit-transform: translate(-50%, -50%);
  transform: translate(-50%, -50%);
  background: rgba(20, 18, 16, 0.94);
  border: 2px solid #E5B828;
  color: #FDE68A;
  font-size: 20px;
  font-weight: 800;
  padding: 18px 30px;
  border-radius: 14px;
  z-index: 330;
  display: none;
}
.tv-toast {
  position: fixed;
  top: 86px;
  left: 50%;
  -webkit-transform: translateX(-50%);
  transform: translateX(-50%);
  background: #141210;
  border: 2px solid #E5B828;
  color: #FDE68A;
  font-size: 17px;
  font-weight: 800;
  padding: 11px 24px;
  border-radius: 99px;
  z-index: 400;
  display: none;
}
</style>
</head>
<body>

<div class="tv-header">
  <div class="tv-brand">
    <div class="tv-logo">THE KOP CINEMA</div>
    <div class="tv-badge">TV · v50.27</div>
  </div>
  <div class="tv-nav">
    <button type="button" id="nav-home" class="tv-tab tv-focusable active" onclick="tvSelectTab('home')">🏠 Inicio</button>
    <button type="button" id="nav-movie" class="tv-tab tv-focusable" onclick="tvSelectTab('movie')">🎬 Películas</button>
    <button type="button" id="nav-tv" class="tv-tab tv-focusable" onclick="tvSelectTab('tv')">📺 Series</button>
    <button type="button" id="nav-anime" class="tv-tab tv-focusable" onclick="tvSelectTab('anime')">🎌 Anime</button>
    <button type="button" id="nav-continue" class="tv-tab tv-focusable" onclick="tvSelectTab('continue')">🕒 Continuar</button>
    <button type="button" id="nav-vault" class="tv-tab tv-focusable" onclick="tvSelectTab('vault')">⭐ Mi Lista</button>
    <button type="button" id="nav-search" class="tv-tab tv-focusable" onclick="tvSelectTab('search')">🔍 Buscar</button>
  </div>
  <div id="tv-cast-pill" class="tv-cast-status">🟢 Listo · Cast</div>
</div>

<div class="tv-main">
  <div class="tv-banner">
    <div class="tv-banner-txt">
      <b>Modo Samsung TV aislado:</b> Envía cualquier película o serie desde tu celular tocando <b>«📺 Enviar a Samsung TV»</b>, o navega aquí con los filtros y tu control remoto.
    </div>
    <div class="tv-banner-url" id="tv-lan-url">__TV_URL__</div>
  </div>

  <div id="tv-filter-panel" class="tv-filter-panel">
    <div class="tv-filter-row">
      <div class="tv-filter-lbl">Catálogo</div>
      <div id="tv-cat-chips" class="tv-filter-chips">
        <button type="button" class="tv-fchip tv-focusable active" data-cat="popular" onclick="tvSetCatalog('popular','Populares')">🔥 Populares</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="trending_day" onclick="tvSetCatalog('trending_day','Tendencias')">⚡ Tendencias</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="now_playing" onclick="tvSetCatalog('now_playing','En Cartelera')">🎟️ En Cartelera</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="new" onclick="tvSetCatalog('new','Recientes')">🆕 Recientes</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="top_rated" onclick="tvSetCatalog('top_rated','Mejor Valoradas')">⭐ Mejor Valoradas</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="blockbusters" onclick="tvSetCatalog('blockbusters','Taquilleras')">💰 Taquilleras</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="classics" onclick="tvSetCatalog('classics','Clásicos')">🏛️ Clásicos</button>
        <button type="button" class="tv-fchip tv-focusable" data-cat="hidden_gems" onclick="tvSetCatalog('hidden_gems','Joyas Ocultas')">💎 Joyas Ocultas</button>
      </div>
    </div>
    <div class="tv-filter-row">
      <div class="tv-filter-lbl">Géneros</div>
      <div id="tv-genre-chips" class="tv-filter-chips">
        <button type="button" class="tv-fchip tv-focusable active" data-genre="all" onclick="tvSetGenre('all','Todos')">Todos</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="27" onclick="tvSetGenre('27','Terror')">👻 Terror</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="35" onclick="tvSetGenre('35','Comedia')">😂 Comedia</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="28" onclick="tvSetGenre('28','Acción')">💥 Acción</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="878" onclick="tvSetGenre('878','Ciencia Ficción')">🚀 Sci-Fi</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="53" onclick="tvSetGenre('53','Suspenso')">🔪 Suspenso</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="18" onclick="tvSetGenre('18','Drama')">🎭 Drama</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="12" onclick="tvSetGenre('12','Aventura')">🗺️ Aventura</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="14" onclick="tvSetGenre('14','Fantasía')">🐉 Fantasía</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="16" onclick="tvSetGenre('16','Animación')">🎨 Animación</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="80" onclick="tvSetGenre('80','Crimen')">🕵️ Crimen</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="10749" onclick="tvSetGenre('10749','Romance')">❤️ Romance</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="10751" onclick="tvSetGenre('10751','Familia')">👨‍👩‍👧 Familia</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="9648" onclick="tvSetGenre('9648','Misterio')">🧩 Misterio</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="99" onclick="tvSetGenre('99','Documental')">🌍 Documental</button>
        <button type="button" class="tv-fchip tv-focusable" data-genre="10752" onclick="tvSetGenre('10752','Bélica')">⚔️ Bélica</button>
      </div>
    </div>
    <div class="tv-filter-row" style="margin-bottom:0;">
      <div class="tv-filter-lbl">Plataforma</div>
      <div id="tv-prov-chips" class="tv-filter-chips">
        <button type="button" class="tv-fchip tv-focusable active" data-prov="all" onclick="tvSetProvider('all','Todas')">Todas</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="8" onclick="tvSetProvider('8','Netflix')">Netflix</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="337" onclick="tvSetProvider('337','Disney+')">Disney+</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="119" onclick="tvSetProvider('119','Prime Video')">Prime Video</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="1899" onclick="tvSetProvider('1899','Max')">Max</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="350" onclick="tvSetProvider('350','Apple TV+')">Apple TV+</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="531" onclick="tvSetProvider('531','Paramount+')">Paramount+</button>
        <button type="button" class="tv-fchip tv-focusable" data-prov="283" onclick="tvSetProvider('283','Crunchyroll')">Crunchyroll</button>
        <button type="button" id="tv-sp-kdrama" class="tv-fchip tv-focusable" onclick="tvSetSpecialType('kdrama','🇰🇷 K-Dramas')">🇰🇷 K-Dramas</button>
        <button type="button" id="tv-sp-spanish" class="tv-fchip tv-focusable" onclick="tvSetSpecialType('spanish','🇪🇸 En Español')">🇪🇸 En Español</button>
        <button type="button" id="tv-reset-btn" class="tv-fchip reset tv-focusable" style="display:none;" onclick="tvResetFilters()">↺ Limpiar filtros</button>
      </div>
    </div>
  </div>

  <div id="tv-search-panel" class="tv-search-panel">
    <div class="tv-search-row">
      <input type="text" id="tv-search-inp" class="tv-search-inp tv-focusable" placeholder="Escribe película o serie (ej: Matrix, Breaking Bad)..." onkeydown="if(event.keyCode===13){tvDoSearch();}" />
      <button type="button" class="tv-search-btn tv-focusable" onclick="tvDoSearch()">🔍 Buscar</button>
    </div>
    <div class="tv-quick-row">
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','27','Terror')">👻 Terror</button>
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','35','Comedia')">😂 Comedia</button>
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','28','Acción')">💥 Acción</button>
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','878','Ciencia Ficción')">🚀 Sci-Fi</button>
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','53','Suspenso')">🔪 Suspenso</button>
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','16','Animación')">🎨 Animación</button>
      <button type="button" class="tv-qchip tv-focusable" onclick="tvQuickGenre('movie','18','Drama')">🎭 Drama</button>
    </div>
  </div>

  <div class="tv-sec-bar">
    <h2 id="tv-sec-title" class="tv-sec-title">🔥 Películas Populares</h2>
    <div class="tv-sec-meta">
      <span id="tv-sec-count" class="tv-sec-count">Cargando...</span>
    </div>
  </div>
  <div id="tv-grid" class="tv-grid">
    <div class="tv-empty">Cargando catálogo para Samsung TV...</div>
  </div>
  <div id="tv-load-more-wrap" class="tv-load-more-wrap">
    <button type="button" id="tv-load-more-btn" class="tv-load-more-btn tv-focusable" onclick="tvLoadMore()">➕ Cargar más películas</button>
  </div>
</div>

<!-- Preview Overlay (Trailer + Synopsis + Watch Button before Streams) -->
<div id="tv-preview-ov" class="tv-preview-ov">
  <div class="tv-prev-top">
    <button type="button" id="tv-prev-back-btn" class="tv-back-btn tv-focusable" onclick="tvClosePreview()">← Volver al catálogo</button>
    <div id="tv-prev-top-lbl" class="tv-prev-top-lbl">🎬 Ficha y Tráiler</div>
  </div>
  <div class="tv-prev-body">
    <div class="tv-prev-trailer-col">
      <div class="tv-prev-sec-hdr">
        <div class="tv-prev-sec-lbl">🎬 Tráiler Oficial</div>
        <button type="button" id="tv-prev-stop-tr-btn" class="tv-prev-stop-tr tv-focusable" onclick="tvStopPreviewTrailer()">⏹ Detener Tráiler</button>
      </div>
      <div id="tv-prev-trailer-stage" class="tv-prev-trailer-box">
        <div class="tv-prev-tr-scrim">
          <div class="tv-prev-tr-note">⏳ Buscando tráiler...</div>
        </div>
      </div>
    </div>
    <div class="tv-prev-info-col">
      <div class="tv-prev-head-card">
        <img id="tv-prev-poster" class="tv-prev-poster" src="" alt="" />
        <div class="tv-prev-head-txt">
          <div id="tv-prev-badge" class="tv-prev-badge">PELÍCULA</div>
          <div id="tv-prev-title" class="tv-prev-title">Título</div>
          <div id="tv-prev-meta" class="tv-prev-meta"></div>
        </div>
      </div>
      <div class="tv-prev-ovw-box">
        <div class="tv-prev-sec-lbl">📖 Sinopsis</div>
        <div id="tv-prev-ovw" class="tv-prev-ovw-txt">Cargando sinopsis...</div>
        <div id="tv-prev-cast" class="tv-prev-cast"></div>
      </div>
    </div>
  </div>
  <div class="tv-prev-actions">
    <button type="button" id="tv-prev-watch-btn" class="tv-prev-watch-btn tv-focusable" onclick="tvPreviewProceedToWatch(false)">▶ VER PELÍCULA · Elegir enlace</button>
    <button type="button" id="tv-prev-restart-btn" class="tv-prev-sec-btn tv-focusable" style="display:none;margin-right:10px;" onclick="tvPreviewProceedToWatch(true)">↺ Desde el inicio</button>
    <button type="button" class="tv-prev-sec-btn tv-focusable" onclick="tvClosePreview()">← Volver</button>
  </div>
</div>

<!-- Detail & Stream Picker Overlay -->
<div id="tv-detail-ov" class="tv-detail-ov">
  <div class="tv-detail-top">
    <button type="button" class="tv-back-btn tv-focusable" onclick="tvCloseDetail()">← Volver al catálogo</button>
    <div id="tv-detail-status" style="font-size:15px;color:#FDE68A;font-weight:700;"></div>
  </div>
  <div class="tv-detail-cols">
    <div class="tv-detail-left">
      <img id="tv-det-poster" class="tv-detail-poster" src="" alt="" />
      <div id="tv-det-title" class="tv-detail-title">Título</div>
      <div id="tv-det-meta" class="tv-detail-meta"></div>
      <div id="tv-det-ovw" class="tv-detail-ovw"></div>
      <button type="button" id="tv-play-best-btn" class="tv-play-best tv-focusable" onclick="tvPlayBestStream()" style="display:none;">⚡ Reproducir Mejor Opción</button>
    </div>
    <div class="tv-detail-right">
      <div id="tv-series-box" class="tv-ep-bar" style="display:none;">
        <div class="tv-ep-lbl">📺 Temporadas</div>
        <div id="tv-seasons-row" class="tv-chip-row"></div>
        <div class="tv-ep-lbl" style="margin-top:10px;">🎬 Episodios</div>
        <div id="tv-episodes-row" class="tv-chip-row"></div>
      </div>
      <div id="tv-subs-box" class="tv-ep-bar" style="display:none;">
        <div class="tv-ep-lbl">💬 Subtítulos en Español disponibles</div>
        <div id="tv-subs-row" class="tv-chip-row"></div>
      </div>
      <div class="tv-ep-lbl" id="tv-streams-hdr">⚡ Enlaces compatibles con Samsung TV</div>
      <div id="tv-streams-list"></div>
    </div>
  </div>
</div>

<!-- Fullscreen TV Video Player -->
<div id="tv-player-ov" class="tv-player-ov" onclick="tvShowHud(true)" onmousemove="tvShowHud(true)">
  <video id="tv-video" class="tv-video" autoplay playsinline></video>
  <div id="tv-sub-box" class="tv-sub-box"><span id="tv-sub-text" class="tv-sub-text" style="display:none;"></span></div>
  <div id="tv-p-loader" class="tv-p-loader">⏳ Conectando video...</div>
  <div id="tv-player-hud" class="tv-player-hud" onmousemove="tvShowHud(true)">
    <div class="tv-p-top">
      <div style="min-width:0;-webkit-flex:1;flex:1;">
        <div id="tv-p-title" class="tv-p-title">Reproduciendo...</div>
        <div id="tv-p-meta" class="tv-p-meta">Samsung TV · Audio MKV</div>
      </div>
      <button type="button" class="tv-p-btn tv-focusable" onclick="tvStopPlayer(event)">✕ Salir</button>
    </div>
    <div class="tv-p-bot" onclick="event.stopPropagation()">
      <div class="tv-prog-wrap">
        <span id="tv-t-cur" class="tv-time">0:00:00</span>
        <div id="tv-prog-track" class="tv-prog-track" onclick="tvSeekByClick(event)">
          <div id="tv-prog-fill" class="tv-prog-fill"></div>
        </div>
        <span id="tv-t-dur" class="tv-time right">--:--:--</span>
      </div>
      <div class="tv-p-btns">
        <div class="tv-p-group">
          <button type="button" class="tv-p-btn tv-focusable" onclick="tvSeek(-60)">« 1m</button>
          <button type="button" class="tv-p-btn tv-focusable" onclick="tvSeek(-15)">↺ 15s</button>
          <button type="button" id="tv-p-play" class="tv-p-btn play tv-focusable" onclick="tvTogglePlay()">⏸ Pausa</button>
          <button type="button" class="tv-p-btn tv-focusable" onclick="tvSeek(15)">15s ↻</button>
          <button type="button" class="tv-p-btn tv-focusable" onclick="tvSeek(60)">1m »</button>
        </div>
        <div class="tv-p-group">
          <button type="button" id="tv-p-next" class="tv-p-btn gold tv-focusable" style="display:none;" onclick="tvNextEpisode()">⏭ Sig. Ep</button>
          <button type="button" id="tv-p-aud" class="tv-p-btn gold tv-focusable" onclick="tvCycleAudio()">🔊 Audio 1</button>
          <button type="button" id="tv-p-snd" class="tv-p-btn gold tv-focusable" onclick="tvCycleSoundMode()">🎵 HLS TV</button>
          <button type="button" id="tv-p-sub" class="tv-p-btn tv-focusable" onclick="tvCycleSub()">💬 Sub: OFF</button>
          <button type="button" id="tv-p-subsz" class="tv-p-btn tv-focusable" onclick="tvCycleSubSize()">🔤 M</button>
          <button type="button" id="tv-p-vmode" class="tv-p-btn tv-focusable" onclick="tvToggleVtrans()">🔧 Copia</button>
          <button type="button" class="tv-p-btn tv-focusable" onclick="tvToggleFull()">⛶</button>
        </div>
      </div>
    </div>
  </div>
</div>

<div id="tv-toast" class="tv-toast"></div>

<script>
/* Pure ES5 for Samsung Tizen 4.0 (Chromium M56 / TizenBrowser 2.1.3) */
(function () {
  var TV_SID = 'samsung_tv';
  var castSeq = 0;
  var cmdSeq = 0;
  var pollTimer = null;
  var streamPollTimer = null;
  var toastTimer = null;
  var hudTimer = null;
  var subPollTimer = null;
  var reportTimer = null;

  var curTab = 'home';
  var curDetail = null;
  var curStreams = [];
  var curExtSubs = [];
  var selectedExtSubUrl = '';

  /* Player state */
  var pState = {
    open: false,
    rawUrl: '',
    title: '',
    offset: 0,
    dur: 0,
    audioIdx: 0,
    tracks: [],
    mkvSubs: [],
    subMode: 'none', /* 'none' | 'mkv' | 'ext' */
    subMkvIdx: -1,
    subExtUrl: '',
    subCues: [],
    subAbs: true,
    subBase: 0,
    subSizeIdx: 0,
    vcodec: '',
    vtrans: false,
    loadSeq: 0,
    seekTimer: null,
    pendingSeek: null,
    remuxBase: 0,
    wantPlay: true,
    stallTimer: null,
    seekRetried: false,
    resolveSeq: 0,
    subCueIdx: 0,
    _lastSubTxt: null,
    _lastSecInt: -1,
    _lastProgPct: -1,
    _lastVttSig: '',
    _lastSaveTs: 0,
    mediaMeta: null,
    streamMagnet: '',
    useRd: true,
    soundMode: (function () {
      try {
        var sm = localStorage.getItem('kop_tv_sound_mode');
        if (sm === 'hls' || sm === 'ts' || sm === 'mp3' || sm === 'direct') return sm;
      } catch (e) {}
      return 'hls';
    })()
  };

  function byId(id) { return document.getElementById(id); }

  /* Cached hot DOM refs to avoid repeated lookups during playback */
  var dom = {
    v: null, tCur: null, tDur: null, progFill: null,
    subText: null, hud: null, loader: null, pPlay: null,
    nextBtn: null, mainWrap: null, headerWrap: null
  };
  function initDomRefs() {
    dom.v = byId('tv-video');
    dom.tCur = byId('tv-t-cur');
    dom.tDur = byId('tv-t-dur');
    dom.progFill = byId('tv-prog-fill');
    dom.subText = byId('tv-sub-text');
    dom.hud = byId('tv-player-hud');
    dom.loader = byId('tv-p-loader');
    dom.pPlay = byId('tv-p-play');
    dom.nextBtn = byId('tv-p-next');
    dom.mainWrap = document.querySelector('.tv-main');
    dom.headerWrap = document.querySelector('.tv-header');
  }

  function escHtml(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /* Bounded ES5 LRU Cache for Catalog, Details, Seasons, Episodes */
  function makeLruCache(maxItems, ttlMs) {
    var store = {};
    var order = [];
    return {
      get: function (key) {
        var entry = store[key];
        if (!entry) return null;
        if ((new Date().getTime() - entry.ts) > ttlMs) {
          delete store[key];
          return null;
        }
        return entry.val;
      },
      set: function (key, val) {
        if (!store[key]) {
          order.push(key);
          if (order.length > maxItems) {
            var oldK = order.shift();
            if (oldK && oldK !== key) delete store[oldK];
          }
        }
        store[key] = { val: val, ts: new Date().getTime() };
      }
    };
  }
  var discCache = makeLruCache(24, 300000);
  var detailCache = makeLruCache(40, 900000);
  var seasonsCache = makeLruCache(24, 900000);
  var episodesCache = makeLruCache(40, 900000);

  /* Channel-based XHR Abort Manager */
  var activeXhrs = {};
  function abortChannel(chan) {
    if (chan && activeXhrs[chan]) {
      try { activeXhrs[chan].abort(); } catch (e) {}
      activeXhrs[chan] = null;
    }
  }

  function xhrJson(method, url, bodyObj, cb, timeoutMs, chan) {
    if (chan) abortChannel(chan);
    var xhr = new XMLHttpRequest();
    if (chan) activeXhrs[chan] = xhr;
    var done = false;
    function finish(err, data) {
      if (done) return;
      done = true;
      if (chan && activeXhrs[chan] === xhr) activeXhrs[chan] = null;
      cb(err, data);
    }
    xhr.open(method, url, true);
    xhr.timeout = timeoutMs || 15000;
    if (bodyObj !== null && bodyObj !== undefined) {
      xhr.setRequestHeader('Content-Type', 'application/json');
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (xhr.status === 0 && done) return;
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          finish(null, JSON.parse(xhr.responseText || '{}'));
        } catch (e) {
          finish(e, null);
        }
      } else {
        finish(new Error('HTTP ' + xhr.status), null);
      }
    };
    xhr.onabort = function () {
      done = true;
      if (chan && activeXhrs[chan] === xhr) activeXhrs[chan] = null;
    };
    xhr.onerror = function () { finish(new Error('Network error'), null); };
    xhr.ontimeout = function () { finish(new Error('Timeout'), null); };
    xhr.send(bodyObj !== null && bodyObj !== undefined ? JSON.stringify(bodyObj) : null);
    return xhr;
  }

  function xhrText(url, cb) {
    var xhr = new XMLHttpRequest();
    xhr.open('GET', url, true);
    xhr.timeout = 10000;
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      if (xhr.status >= 200 && xhr.status < 300) cb(null, xhr.responseText || '');
      else cb(new Error('HTTP ' + xhr.status), '');
    };
    xhr.onerror = function () { cb(new Error('Network'), ''); };
    xhr.ontimeout = function () { cb(new Error('Timeout'), ''); };
    xhr.send(null);
  }

  /* ===== Progress Store (localStorage + /api/kop/history & /api/kop/playback) ===== */
  var PROG_LS_KEY = 'kop_tv_progress_v1';
  function readProgressMap() {
    try {
      var raw = localStorage.getItem(PROG_LS_KEY);
      if (raw) {
        var obj = JSON.parse(raw);
        if (obj && typeof obj === 'object') return obj;
      }
    } catch (e) {}
    return {};
  }
  function writeProgressMap(map) {
    try {
      var keys = [];
      var k;
      for (k in map) {
        if (map.hasOwnProperty(k)) keys.push(k);
      }
      if (keys.length > 40) {
        keys.sort(function (a, b) {
          return (map[b].updatedAt || 0) - (map[a].updatedAt || 0);
        });
        var trimmed = {};
        var i;
        for (i = 0; i < 40; i++) trimmed[keys[i]] = map[keys[i]];
        map = trimmed;
      }
      localStorage.setItem(PROG_LS_KEY, JSON.stringify(map));
    } catch (e) {}
  }
  function makeProgressKey(id, type, title) {
    var mt = (type === 'tv' || type === 'anime' || type === 'kdrama') ? 'tv' : 'movie';
    if (id) return mt + ':' + String(id);
    return mt + ':t:' + String(title || '').toLowerCase().replace(/\s+/g, ' ').slice(0, 60);
  }
  function getSavedProgress(id, type, title) {
    var map = readProgressMap();
    var k1 = makeProgressKey(id, type, title);
    if (map[k1]) return map[k1];
    if (title) {
      var k2 = makeProgressKey('', type, title);
      if (map[k2]) return map[k2];
    }
    return null;
  }
  function fmtEpCode(sNum, eNum) {
    var s = parseInt(sNum || 1, 10) || 1;
    var e = parseInt(eNum || 1, 10) || 1;
    return 'S' + (s < 10 ? '0' + s : s) + 'E' + (e < 10 ? '0' + e : e);
  }
  function saveTvPlaybackProgress(forceServer) {
    if (!pState.mediaMeta) return;
    var v = dom.v || byId('tv-video');
    var realPos = v ? Math.floor(pState.remuxBase + (v.currentTime || 0)) : Math.floor(pState.offset || 0);
    var dur = Math.floor(pState.dur || 0);
    if (realPos < 15) return;
    var now = new Date().getTime();
    if (!forceServer && (now - pState._lastSaveTs) < 14000) return;
    pState._lastSaveTs = now;

    var m = pState.mediaMeta;
    var pct = dur > 0 ? Math.min(100, Math.round((realPos / dur) * 100)) : 0;
    var epCode = (m.type === 'tv') ? fmtEpCode(m.season, m.episode) : '';
    var pKey = makeProgressKey(m.id, m.type, m.title);
    var rec = {
      key: pKey,
      id: m.id || '',
      tmdb_id: m.id || '',
      type: m.type || 'movie',
      media_type: m.type || 'movie',
      title: m.title || pState.title || '',
      poster: m.poster || '',
      year: m.year || '',
      rating: m.rating || '',
      season: m.type === 'tv' ? (m.season || 1) : 0,
      episode: m.type === 'tv' ? (m.episode || 1) : 0,
      episode_code: epCode,
      pos: realPos,
      dur: dur,
      pct: pct,
      updatedAt: now
    };
    var map = readProgressMap();
    map[pKey] = rec;
    writeProgressMap(map);

    xhrJson('POST', '/api/kop/history', {
      key: pKey,
      item_key: pKey,
      tmdb_id: rec.id,
      id: rec.id,
      media_type: rec.type,
      type: rec.type,
      title: rec.title,
      query: rec.title,
      poster: rec.poster,
      year: rec.year,
      rating: rec.rating,
      episode_code: epCode,
      season: rec.season,
      episode: rec.episode,
      position: realPos,
      pos: realPos,
      duration: dur,
      dur: dur,
      progress: pct
    }, function () {}, 4000);

    xhrJson('POST', '/api/kop/playback', {
      item_key: pKey,
      key: pKey,
      query: rec.title,
      title: rec.title,
      stream_magnet: pState.streamMagnet || pState.rawUrl || '',
      stream_title: pState.title || rec.title,
      use_rd: pState.useRd ? 1 : 0,
      tmdb_id: rec.id,
      media_type: rec.type,
      poster: rec.poster,
      year: rec.year,
      season: rec.season,
      episode: rec.episode,
      episode_code: epCode,
      position_sec: realPos,
      duration_sec: dur,
      remux_mode: 1,
      audio_idx: pState.audioIdx || 0,
      sub_mode: pState.subMode || 'none',
      sub_mkv_idx: pState.subMkvIdx,
      sub_ext_url: pState.subExtUrl || '',
      position: realPos,
      pos: realPos,
      duration: dur,
      dur: dur,
      progress: pct
    }, function () {}, 4000);
  }

  function showToast(msg, ms) {
    var el = byId('tv-toast');
    if (!el) return;
    el.innerHTML = escHtml(msg);
    el.style.display = 'block';
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.style.display = 'none'; }, ms || 2800);
  }

  function fmtTime(sec) {
    var s = Math.max(0, Math.floor(sec || 0));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var r = s % 60;
    return h + ':' + (m < 10 ? '0' + m : m) + ':' + (r < 10 ? '0' + r : r);
  }

  /* ===== Catalog & Navigation (Mobile-parity Discover + Filters + Pagination) ===== */
  var discState = {
    type: 'movie',
    typeLabel: '🎬 Películas',
    catalog: 'popular',
    catalogLabel: 'Populares',
    genre: 'all',
    genreLabel: 'Todos',
    provider: 'all',
    providerLabel: 'Todas',
    page: 1,
    totalPages: 1,
    hasMore: false,
    loading: false,
    items: [],
    reqSeq: 0
  };

  function setActiveNav(tab) {
    var ids = ['home', 'movie', 'tv', 'anime', 'continue', 'vault', 'search'];
    var i;
    for (i = 0; i < ids.length; i++) {
      var b = byId('nav-' + ids[i]);
      if (b) {
        b.className = 'tv-tab tv-focusable' + (ids[i] === tab ? ' active' : '');
      }
    }
  }

  function syncFilterChipsUI() {
    var i, btns;
    var catBox = byId('tv-cat-chips');
    if (catBox) {
      btns = catBox.getElementsByTagName('button');
      for (i = 0; i < btns.length; i++) {
        var cVal = btns[i].getAttribute('data-cat');
        btns[i].className = 'tv-fchip tv-focusable' + (cVal === discState.catalog ? ' active' : '');
      }
    }
    var genBox = byId('tv-genre-chips');
    if (genBox) {
      btns = genBox.getElementsByTagName('button');
      for (i = 0; i < btns.length; i++) {
        var gVal = btns[i].getAttribute('data-genre');
        btns[i].className = 'tv-fchip tv-focusable' + (gVal === discState.genre ? ' active' : '');
      }
    }
    var provBox = byId('tv-prov-chips');
    if (provBox) {
      btns = provBox.getElementsByTagName('button');
      for (i = 0; i < btns.length; i++) {
        var pVal = btns[i].getAttribute('data-prov');
        if (pVal !== null) {
          btns[i].className = 'tv-fchip tv-focusable' + (pVal === discState.provider ? ' active' : '');
        }
      }
    }
    var kdBtn = byId('tv-sp-kdrama');
    if (kdBtn) kdBtn.className = 'tv-fchip tv-focusable' + (discState.type === 'kdrama' ? ' active' : '');
    var esBtn = byId('tv-sp-spanish');
    if (esBtn) esBtn.className = 'tv-fchip tv-focusable' + (discState.type === 'spanish' ? ' active' : '');

    var hasActive = (discState.genre !== 'all') || (discState.provider !== 'all') || (discState.catalog !== 'popular') || (discState.type === 'kdrama') || (discState.type === 'spanish');
    var rstBtn = byId('tv-reset-btn');
    if (rstBtn) rstBtn.style.display = hasActive ? 'inline-block' : 'none';
  }

  function buildDiscoverHeading() {
    var parts = [discState.typeLabel || '🎬 Películas'];
    if (discState.catalogLabel) parts.push(discState.catalogLabel);
    if (discState.genre && discState.genre !== 'all' && discState.genreLabel) parts.push(discState.genreLabel);
    if (discState.provider && discState.provider !== 'all' && discState.providerLabel) parts.push(discState.providerLabel);
    return parts.join(' · ');
  }

  function updateLoadMoreUI() {
    var wrap = byId('tv-load-more-wrap');
    var btn = byId('tv-load-more-btn');
    if (!wrap || !btn) return;
    var show = (curTab === 'home' || curTab === 'movie' || curTab === 'tv' || curTab === 'anime') && discState.hasMore && discState.items.length > 0;
    wrap.style.display = show ? 'block' : 'none';
    if (discState.loading) {
      btn.disabled = true;
      btn.innerHTML = '⏳ Cargando página ' + (discState.page + 1) + '...';
    } else {
      btn.disabled = false;
      var noun = (discState.type === 'tv' || discState.type === 'anime' || discState.type === 'kdrama') ? 'series' : 'películas';
      btn.innerHTML = '➕ Cargar más ' + noun + ' (Pág. ' + (discState.page + 1) + ')';
    }
  }

  var BLANK_IMG = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
  var imgObserver = null;
  function ensureImgObserver() {
    if (imgObserver || !window.IntersectionObserver) return imgObserver;
    try {
      imgObserver = new window.IntersectionObserver(function (entries) {
        var i;
        for (i = 0; i < entries.length; i++) {
          if (entries[i].isIntersecting || entries[i].intersectionRatio > 0) {
            var img = entries[i].target;
            var realSrc = img.getAttribute('data-src');
            if (realSrc) {
              img.setAttribute('src', realSrc);
              img.removeAttribute('data-src');
            }
            imgObserver.unobserve(img);
          }
        }
      }, { rootMargin: '280px 0px' });
    } catch (e) {
      imgObserver = null;
    }
    return imgObserver;
  }

  function observeLazyImages(container) {
    if (!container) return;
    var imgs = container.querySelectorAll('img[data-src]');
    var obs = ensureImgObserver();
    var i;
    for (i = 0; i < imgs.length; i++) {
      if (obs) {
        obs.observe(imgs[i]);
      } else {
        var rs = imgs[i].getAttribute('data-src');
        if (rs) {
          imgs[i].setAttribute('src', rs);
          imgs[i].removeAttribute('data-src');
        }
      }
    }
  }

  function buildCardHtml(it, idx) {
    var mt = (it.type === 'tv' || it.type === 'anime' || it.type === 'kdrama' || it.media_type === 'tv') ? 'tv' : 'movie';
    var title = it.title || it.name || 'Sin título';
    var year = it.year || '';
    var rating = it.rating ? ('★ ' + it.rating) : '';
    var poster = (it.poster || '').replace('/w500/', '/w185/').replace('/w342/', '/w185/');
    if (!poster) poster = 'https://placehold.co/240x360/1C1A16/FDE68A?text=Sin+Poster';
    var typeLbl = mt === 'tv' ? 'SERIE' : 'PELÍCULA';
    var progHtml = '';
    var resBadge = '';
    var pct = parseInt(it.progress_pct || it.pct || 0, 10) || 0;
    var rPos = parseInt(it.resume_pos || it.pos || 0, 10) || 0;
    if (rPos >= 15) {
      var rLbl = (it.episode_code ? (it.episode_code + ' · ') : '') + fmtTime(rPos);
      resBadge = '<span class="tv-card-resume">▶ ' + escHtml(rLbl) + '</span>';
      if (pct <= 0) pct = 12;
      progHtml = '<div class="tv-card-prog"><div class="tv-card-prog-fill" style="width:' + Math.min(100, pct) + '%;"></div></div>';
    }
    var useLazy = (idx >= 14);
    var imgAttr = useLazy
      ? ('src="' + BLANK_IMG + '" data-src="' + escHtml(poster) + '"')
      : ('src="' + escHtml(poster) + '"');
    return '<button type="button" class="tv-card tv-focusable" data-idx="' + idx + '" onclick="window._tvOpenCard(' + idx + ')">'
      + '<div class="tv-card-img-box">'
      + '<img class="tv-card-img" decoding="async" ' + imgAttr + ' alt="" />'
      + '<span class="tv-card-type">' + typeLbl + '</span>'
      + (rating ? '<span class="tv-card-rate">' + escHtml(rating) + '</span>' : '')
      + resBadge
      + progHtml
      + '</div>'
      + '<div class="tv-card-info">'
      + '<div class="tv-card-title">' + escHtml(title) + '</div>'
      + '<div class="tv-card-year">' + escHtml(year || typeLbl) + '</div>'
      + '</div>'
      + '</button>';
  }

  function renderGrid(items, emptyMsg, appendMode) {
    var grid = byId('tv-grid');
    if (!grid) return;
    if (!appendMode) {
      if (!items || !items.length) {
        window._tvGridItems = [];
        grid.innerHTML = '<div class="tv-empty">' + escHtml(emptyMsg || 'Sin resultados') + '</div>';
        return;
      }
      var html = '';
      var i;
      for (i = 0; i < items.length; i++) {
        html += buildCardHtml(items[i], i);
      }
      window._tvGridItems = items.slice(0);
      grid.innerHTML = html;
      observeLazyImages(grid);
      return;
    }
    if (!items || !items.length) return;
    var existing = window._tvGridItems || [];
    var startIdx = existing.length;
    var extraHtml = '';
    var j;
    for (j = 0; j < items.length; j++) {
      existing.push(items[j]);
      extraHtml += buildCardHtml(items[j], startIdx + j);
    }
    window._tvGridItems = existing;
    grid.insertAdjacentHTML('beforeend', extraHtml);
    observeLazyImages(grid);
  }

  var lastFocusedCardEl = null;
  var curPreview = null;
  var previewSeq = 0;
  var scrollAnimId = 0;

  function setBodyScrollLock(locked) {
    try {
      document.body.style.overflow = locked ? 'hidden' : '';
    } catch (e) {}
  }

  function smoothScrollToY(targetY) {
    if (scrollAnimId) {
      cancelAnimationFrame(scrollAnimId);
      scrollAnimId = 0;
    }
    var startY = window.pageYOffset || document.documentElement.scrollTop || 0;
    var maxY = Math.max(0, (document.documentElement.scrollHeight || 0) - (window.innerHeight || 720));
    var destY = Math.max(0, Math.min(maxY, Math.round(targetY)));
    var diff = destY - startY;
    if (Math.abs(diff) < 8) return;
    var duration = 180;
    var t0 = 0;
    function step(ts) {
      if (!t0) t0 = ts;
      var p = Math.min(1, (ts - t0) / duration);
      var ease = 1 - Math.pow(1 - p, 3);
      window.scrollTo(0, Math.round(startY + diff * ease));
      if (p < 1) {
        scrollAnimId = requestAnimationFrame(step);
      } else {
        scrollAnimId = 0;
      }
    }
    if (window.requestAnimationFrame) {
      scrollAnimId = requestAnimationFrame(step);
    } else {
      window.scrollTo(0, destY);
    }
  }

  function initSmoothTvScroll() {
    function cancelAnim() {
      if (scrollAnimId) {
        cancelAnimationFrame(scrollAnimId);
        scrollAnimId = 0;
      }
    }
    window.addEventListener('wheel', cancelAnim, { passive: true });
    window.addEventListener('touchstart', cancelAnim, { passive: true });
    document.addEventListener('focusin', function (ev) {
      var el = ev.target;
      if (!el || !el.className) return;
      if (pState.open) return;
      var prevOv = byId('tv-preview-ov');
      var detOv = byId('tv-detail-ov');
      if ((prevOv && prevOv.style.display === 'block') || (detOv && detOv.style.display === 'block')) return;
      var cls = String(el.className);
      if (cls.indexOf('tv-card') === -1 && cls.indexOf('tv-fchip') === -1 && cls.indexOf('tv-load-more-btn') === -1) return;
      var rect = el.getBoundingClientRect();
      var topSafe = 96;
      var botSafe = (window.innerHeight || 720) - 36;
      var curY = window.pageYOffset || document.documentElement.scrollTop || 0;
      if (rect.top < topSafe) {
        smoothScrollToY(curY + rect.top - topSafe - 16);
      } else if (rect.bottom > botSafe) {
        smoothScrollToY(curY + rect.bottom - botSafe + 24);
      }
    });
  }

  window._tvOpenCard = function (idx) {
    var items = window._tvGridItems || [];
    var it = items[idx];
    if (!it) return;
    if (document.activeElement && document.activeElement.className && String(document.activeElement.className).indexOf('tv-card') !== -1) {
      lastFocusedCardEl = document.activeElement;
    } else {
      lastFocusedCardEl = null;
    }
    openPreview(it);
  };

  function applyDiscoverResponse(d, targetPage, appendMode, fromCache) {
    var cnt = byId('tv-sec-count');
    discState.loading = false;
    var list = (d && (d.results || d.items)) ? (d.results || d.items) : [];
    if (!list.length) {
      if (!appendMode) {
        discState.hasMore = false;
        if (cnt) cnt.innerHTML = '0 títulos';
        renderGrid([], 'No se encontraron títulos con esa combinación de filtros. Prueba limpiar filtros.', false);
      } else {
        discState.hasMore = false;
        showToast('No hay más resultados en esta categoría');
      }
      updateLoadMoreUI();
      return;
    }

    var seen = {};
    var i;
    for (i = 0; i < discState.items.length; i++) {
      if (discState.items[i].id) seen[String(discState.items[i].id)] = true;
    }
    var fresh = [];
    for (i = 0; i < list.length; i++) {
      var cid = list[i].id ? String(list[i].id) : '';
      if (cid && seen[cid]) continue;
      if (cid) seen[cid] = true;
      fresh.push(list[i]);
    }

    discState.page = targetPage;
    discState.totalPages = (d && d.total_pages) ? d.total_pages : targetPage;
    discState.hasMore = !!(d && d.has_more && !d.is_backup && targetPage < discState.totalPages);

    if (appendMode) {
      for (i = 0; i < fresh.length; i++) discState.items.push(fresh[i]);
      renderGrid(fresh, '', true);
    } else {
      discState.items = fresh.slice(0);
      renderGrid(discState.items, 'Sin títulos disponibles', false);
    }

    if (cnt) {
      var backupTag = (d && d.is_backup) ? ' · Respaldo' : (fromCache ? ' · ⚡ Caché' : '');
      cnt.innerHTML = discState.items.length + ' títulos · Pág. ' + discState.page + backupTag;
    }
    updateLoadMoreUI();
  }

  function fetchDiscoverPage(appendMode) {
    var targetPage = appendMode ? (discState.page + 1) : 1;
    var myReq = ++discState.reqSeq;
    syncFilterChipsUI();

    var sec = byId('tv-sec-title');
    if (sec) sec.innerHTML = escHtml(buildDiscoverHeading());
    var cnt = byId('tv-sec-count');

    var cacheKey = [discState.type, discState.catalog, discState.genre, discState.provider, targetPage].join('|');
    var cached = discCache.get(cacheKey);
    if (cached) {
      abortChannel('discover');
      if (!appendMode) {
        discState.items = [];
        discState.page = 1;
      }
      applyDiscoverResponse(cached, targetPage, appendMode, true);
      return;
    }

    discState.loading = true;
    if (!appendMode) {
      discState.items = [];
      discState.page = 1;
      discState.hasMore = false;
      if (cnt) cnt.innerHTML = '⏳ Cargando...';
      var grid = byId('tv-grid');
      if (grid) grid.innerHTML = '<div class="tv-empty">⏳ Cargando catálogo...</div>';
    }
    updateLoadMoreUI();

    var url = '/api/kop/discover?type=' + encodeURIComponent(discState.type)
      + '&catalog=' + encodeURIComponent(discState.catalog)
      + '&page=' + targetPage;
    if (discState.genre && discState.genre !== 'all') {
      url += '&genre=' + encodeURIComponent(discState.genre);
    }
    if (discState.provider && discState.provider !== 'all') {
      url += '&provider=' + encodeURIComponent(discState.provider);
    }

    xhrJson('GET', url, null, function (err, d) {
      if (myReq !== discState.reqSeq) return;
      if (err || !d) {
        applyDiscoverResponse(null, targetPage, appendMode, false);
        return;
      }
      if ((d.results && d.results.length) || (d.items && d.items.length)) {
        discCache.set(cacheKey, d);
      }
      applyDiscoverResponse(d, targetPage, appendMode, false);
    }, 14000, 'discover');
  }

  window.tvLoadMore = function () {
    if (discState.loading || !discState.hasMore) return;
    fetchDiscoverPage(true);
  };

  window.tvSetCatalog = function (cat, label) {
    discState.catalog = cat || 'popular';
    discState.catalogLabel = label || 'Populares';
    fetchDiscoverPage(false);
  };

  window.tvSetGenre = function (genreId, label) {
    discState.genre = genreId || 'all';
    discState.genreLabel = label || 'Todos';
    fetchDiscoverPage(false);
  };

  window.tvSetProvider = function (provId, label) {
    discState.provider = provId || 'all';
    discState.providerLabel = label || 'Todas';
    fetchDiscoverPage(false);
  };

  window.tvSetSpecialType = function (spType, label) {
    if (discState.type === spType) {
      discState.type = (curTab === 'tv') ? 'tv' : (curTab === 'anime' ? 'anime' : 'movie');
      discState.typeLabel = (discState.type === 'tv') ? '📺 Series' : (discState.type === 'anime' ? '🎌 Anime' : '🎬 Películas');
    } else {
      discState.type = spType;
      discState.typeLabel = label || spType;
    }
    fetchDiscoverPage(false);
  };

  window.tvResetFilters = function () {
    discState.type = (curTab === 'tv') ? 'tv' : (curTab === 'anime' ? 'anime' : 'movie');
    discState.typeLabel = (discState.type === 'tv') ? '📺 Series' : (discState.type === 'anime' ? '🎌 Anime' : '🎬 Películas');
    discState.catalog = 'popular';
    discState.catalogLabel = 'Populares';
    discState.genre = 'all';
    discState.genreLabel = 'Todos';
    discState.provider = 'all';
    discState.providerLabel = 'Todas';
    fetchDiscoverPage(false);
  };

  function loadContinueWatching() {
    abortChannel('discover');
    discState.reqSeq++;
    discState.hasMore = false;
    updateLoadMoreUI();
    var sec = byId('tv-sec-title');
    if (sec) sec.innerHTML = '🕒 Continuar Viendo';
    var cnt = byId('tv-sec-count');
    if (cnt) cnt.innerHTML = 'Cargando...';
    var grid = byId('tv-grid');
    if (grid) grid.innerHTML = '<div class="tv-empty">⏳ Cargando tu historial...</div>';
    xhrJson('GET', '/api/kop/continue?profile=owner&limit=35', null, function (err, d) {
      var list = (d && d.items) ? d.items : [];
      var localMap = readProgressMap();
      var mapped = [];
      var seen = {};
      var i, k;

      /* First merge server continue-watching (synced with owner phone & TV) */
      for (i = 0; i < list.length && mapped.length < 35; i++) {
        var h = list[i];
        var hid = h.tmdb_id || h.id || '';
        var htype = h.media_type || h.type || 'movie';
        var htitle = h.title || h.query || '';
        var hk = makeProgressKey(hid, htype, htitle);
        if (seen[hk]) continue;
        seen[hk] = true;
        var hPos = parseInt(h.position_sec || h.position || h.pos || 0, 10) || 0;
        var hDur = parseInt(h.duration_sec || h.duration || h.dur || 0, 10) || 0;
        var hPct = parseInt(h.progress_pct || h.progress || 0, 10) || (hDur > 0 ? Math.round((hPos / hDur) * 100) : 0);
        var hS = parseInt(h.season || 0, 10) || 0;
        var hE = parseInt(h.episode || 0, 10) || 0;
        var hEpCode = h.episode_code || ((hS > 0 && hE > 0) ? fmtEpCode(hS, hE) : '');
        var locRec = localMap[hk];
        if (locRec && (locRec.updatedAt || 0) > ((h.updated_at || 0) * 1000) && (locRec.pos || 0) > hPos) {
          hPos = locRec.pos || hPos;
          hDur = locRec.dur || hDur;
          hPct = locRec.pct || hPct;
        }
        mapped.push({
          id: hid,
          type: htype,
          title: htitle,
          poster: h.poster || (locRec && locRec.poster) || '',
          year: hEpCode ? (hEpCode + (h.year ? (' · ' + h.year) : '')) : (h.year || ''),
          rating: h.rating || '',
          episode_code: hEpCode,
          resume_pos: hPos,
          resume_season: hS,
          resume_episode: hE,
          progress_pct: hPct
        });
      }

      /* Include any remaining local TV sessions */
      var localArr = [];
      for (k in localMap) {
        if (localMap.hasOwnProperty(k)) localArr.push(localMap[k]);
      }
      localArr.sort(function (a, b) { return (b.updatedAt || 0) - (a.updatedAt || 0); });
      for (i = 0; i < localArr.length && mapped.length < 35; i++) {
        var lp = localArr[i];
        var lk = makeProgressKey(lp.id, lp.type, lp.title);
        if (seen[lk]) continue;
        seen[lk] = true;
        mapped.push({
          id: lp.id || '',
          type: lp.type || 'movie',
          title: lp.title || '',
          poster: lp.poster || '',
          year: lp.episode_code ? (lp.episode_code + (lp.year ? (' · ' + lp.year) : '')) : (lp.year || ''),
          rating: lp.rating || '',
          episode_code: lp.episode_code || '',
          resume_pos: lp.pos || 0,
          resume_season: lp.season || 0,
          resume_episode: lp.episode || 0,
          progress_pct: lp.pct || 0
        });
      }

      if (!mapped.length) {
        if (cnt) cnt.innerHTML = '0 títulos';
        renderGrid([], 'Aún no tienes películas en Continuar Viendo.', false);
        return;
      }
      if (cnt) cnt.innerHTML = mapped.length + ' títulos';
      renderGrid(mapped, 'Sin historial', false);
    }, 10000, 'discover');
  }

  function loadVaultList() {
    abortChannel('discover');
    discState.reqSeq++;
    discState.hasMore = false;
    updateLoadMoreUI();
    var sec = byId('tv-sec-title');
    if (sec) sec.innerHTML = '⭐ Mi Lista (Bóveda)';
    var cnt = byId('tv-sec-count');
    if (cnt) cnt.innerHTML = 'Cargando...';
    var grid = byId('tv-grid');
    if (grid) grid.innerHTML = '<div class="tv-empty">⏳ Cargando tu lista guardada...</div>';
    xhrJson('GET', '/api/kop/vault', null, function (err, d) {
      var list = (d && d.items) ? d.items : [];
      if (!list.length) {
        if (cnt) cnt.innerHTML = '0 títulos';
        renderGrid([], 'Tu lista está vacía. Guarda películas o series desde tu celular.', false);
        return;
      }
      var mapped = [];
      var i;
      for (i = 0; i < list.length && i < 40; i++) {
        var v = list[i];
        mapped.push({
          id: v.id || v.tmdb_id || '',
          type: v.type || v.media_type || 'movie',
          title: v.title || v.orig || '',
          poster: v.poster || '',
          year: v.year || '',
          rating: v.rating || ''
        });
      }
      if (cnt) cnt.innerHTML = mapped.length + ' títulos';
      renderGrid(mapped, 'Sin elementos en Mi Lista', false);
    }, 10000, 'discover');
  }

  window.tvSelectTab = function (tab) {
    curTab = tab;
    setActiveNav(tab);
    var sp = byId('tv-search-panel');
    var fp = byId('tv-filter-panel');
    var showFilters = (tab === 'home' || tab === 'movie' || tab === 'tv' || tab === 'anime');
    if (sp) sp.style.display = (tab === 'search') ? 'block' : 'none';
    if (fp) fp.style.display = showFilters ? 'block' : 'none';

    if (tab === 'home') {
      discState.type = 'movie';
      discState.typeLabel = '🎬 Películas';
      discState.catalog = 'popular';
      discState.catalogLabel = 'Populares';
      discState.genre = 'all';
      discState.genreLabel = 'Todos';
      discState.provider = 'all';
      discState.providerLabel = 'Todas';
      fetchDiscoverPage(false);
    } else if (tab === 'movie') {
      discState.type = 'movie';
      discState.typeLabel = '🎬 Películas';
      fetchDiscoverPage(false);
    } else if (tab === 'tv') {
      discState.type = 'tv';
      discState.typeLabel = '📺 Series';
      fetchDiscoverPage(false);
    } else if (tab === 'anime') {
      discState.type = 'anime';
      discState.typeLabel = '🎌 Anime';
      discState.genre = 'all';
      discState.genreLabel = 'Todos';
      fetchDiscoverPage(false);
    } else if (tab === 'continue') {
      loadContinueWatching();
    } else if (tab === 'vault') {
      loadVaultList();
    } else if (tab === 'search') {
      discState.reqSeq++;
      discState.hasMore = false;
      updateLoadMoreUI();
      var sec = byId('tv-sec-title');
      if (sec) sec.innerHTML = '🔍 Buscar Películas y Series';
      var cnt = byId('tv-sec-count');
      if (cnt) cnt.innerHTML = 'Búsqueda directa';
      var inp = byId('tv-search-inp');
      if (inp) inp.focus();
    }
  };

  window.tvQuickGenre = function (type, genreId, label) {
    curTab = (type === 'tv') ? 'tv' : 'movie';
    setActiveNav(curTab);
    var sp = byId('tv-search-panel');
    var fp = byId('tv-filter-panel');
    if (sp) sp.style.display = 'none';
    if (fp) fp.style.display = 'block';
    discState.type = type || 'movie';
    discState.typeLabel = (type === 'tv') ? '📺 Series' : '🎬 Películas';
    discState.catalog = 'popular';
    discState.catalogLabel = 'Populares';
    discState.genre = genreId || 'all';
    discState.genreLabel = label || 'Todos';
    discState.provider = 'all';
    discState.providerLabel = 'Todas';
    fetchDiscoverPage(false);
  };

  window.tvDoSearch = function () {
    var inp = byId('tv-search-inp');
    var q = inp ? String(inp.value || '').replace(/^\s+|\s+$/g, '') : '';
    if (q.length < 2) {
      showToast('Escribe al menos 2 letras para buscar');
      return;
    }
    discState.reqSeq++;
    discState.hasMore = false;
    updateLoadMoreUI();
    var sec = byId('tv-sec-title');
    if (sec) sec.innerHTML = '🔍 Resultados para: ' + escHtml(q);
    var cnt = byId('tv-sec-count');
    if (cnt) cnt.innerHTML = 'Buscando...';
    var grid = byId('tv-grid');
    if (grid) grid.innerHTML = '<div class="tv-empty">⏳ Buscando «' + escHtml(q) + '»...</div>';
    xhrJson('GET', '/api/suggest?q=' + encodeURIComponent(q), null, function (err, d) {
      var list = (d && d.suggestions) ? d.suggestions : [];
      var mapped = [];
      var i;
      for (i = 0; i < list.length; i++) {
        var s = list[i];
        if (s.media_type === 'Actor') continue;
        mapped.push({
          id: s.tmdb_id || '',
          type: (s.raw_type === 'tv' || s.media_type === 'Serie') ? 'tv' : 'movie',
          title: s.title_es || s.title_orig || q,
          year: s.year || '',
          poster: s.poster || '',
          rating: s.rating || ''
        });
      }
      if (!mapped.length) {
        if (cnt) cnt.innerHTML = 'Búsqueda directa';
        openDetail({ id: '', type: 'movie', title: q, year: '', poster: '' });
      } else {
        if (cnt) cnt.innerHTML = mapped.length + ' resultados';
        renderGrid(mapped, 'Sin resultados', false);
      }
    }, 10000, 'search');
  };

  /* ===== Preview Overlay (Trailer + Synopsis before Streams) ===== */
  function renderPreviewTrailerIdle() {
    var stage = byId('tv-prev-trailer-stage');
    var stopBtn = byId('tv-prev-stop-tr-btn');
    if (stopBtn) stopBtn.style.display = 'none';
    if (!stage || !curPreview) return;
    var key = curPreview.trailerKey || '';
    var bgUrl = key
      ? ('https://img.youtube.com/vi/' + encodeURIComponent(key) + '/hqdefault.jpg')
      : (curPreview.backdrop || curPreview.poster || '');
    var imgTag = bgUrl ? ('<img class="tv-prev-tr-bg" src="' + escHtml(bgUrl) + '" alt="" />') : '';
    if (key) {
      stage.innerHTML = imgTag
        + '<div class="tv-prev-tr-scrim">'
        + '<button type="button" id="tv-prev-play-tr-btn" class="tv-prev-tr-play tv-focusable" onclick="tvPlayPreviewTrailer()">▶ Reproducir Tráiler</button>'
        + '<div class="tv-prev-tr-note">YouTube · Tráiler oficial</div>'
        + '</div>';
    } else {
      stage.innerHTML = imgTag
        + '<div class="tv-prev-tr-scrim">'
        + '<div class="tv-prev-tr-note">Tráiler no disponible en TMDB para este título</div>'
        + '</div>';
    }
  }

  window.tvPlayPreviewTrailer = function () {
    if (!curPreview || !curPreview.trailerKey) return;
    var stage = byId('tv-prev-trailer-stage');
    var stopBtn = byId('tv-prev-stop-tr-btn');
    if (!stage) return;
    var src = 'https://www.youtube.com/embed/' + encodeURIComponent(curPreview.trailerKey) + '?autoplay=1&rel=0&modestbranding=1&playsinline=1';
    stage.innerHTML = '<iframe class="tv-prev-iframe" src="' + src + '" frameborder="0" allow="autoplay; encrypted-media; fullscreen" allowfullscreen></iframe>';
    if (stopBtn) stopBtn.style.display = 'inline-block';
  };

  window.tvStopPreviewTrailer = function () {
    renderPreviewTrailerIdle();
  };

  function applyPreviewDetails(d) {
    if (!curPreview) return;
    var castEl = byId('tv-prev-cast');
    if (d && d.id) {
      if (d.title) curPreview.title = d.title;
      if (d.year) curPreview.year = d.year;
      if (d.rating) curPreview.rating = d.rating;
      if (d.overview) curPreview.overview = d.overview;
      if (d.genres) curPreview.genres = d.genres;
      if (d.poster) curPreview.poster = d.poster;
      if (d.backdrop) curPreview.backdrop = d.backdrop;
      if (d.cast) curPreview.cast = d.cast;
      if (d.trailer_key) curPreview.trailerKey = d.trailer_key;

      if (byId('tv-prev-title')) byId('tv-prev-title').innerHTML = escHtml(curPreview.title);
      if (byId('tv-prev-poster') && curPreview.poster) byId('tv-prev-poster').src = curPreview.poster;
      var mp = [];
      if (curPreview.year) mp.push(curPreview.year);
      if (curPreview.rating) mp.push('★ ' + curPreview.rating);
      if (curPreview.genres) mp.push(curPreview.genres);
      if (byId('tv-prev-meta')) byId('tv-prev-meta').innerHTML = escHtml(mp.join(' · '));
      if (byId('tv-prev-ovw')) byId('tv-prev-ovw').innerHTML = escHtml(curPreview.overview || 'Sinopsis no disponible en este momento.');
      if (castEl && curPreview.cast) {
        castEl.innerHTML = '<b>Reparto:</b> ' + escHtml(curPreview.cast);
        castEl.style.display = 'block';
      }
    } else {
      if (byId('tv-prev-ovw') && !curPreview.overview) {
        byId('tv-prev-ovw').innerHTML = 'Sinopsis no disponible en este momento.';
      }
    }
    renderPreviewTrailerIdle();
  }

  function openPreview(item) {
    previewSeq++;
    var mySeq = previewSeq;
    abortChannel('preview');
    var mt = (item.type === 'tv' || item.type === 'anime' || item.type === 'kdrama' || item.media_type === 'tv') ? 'tv' : 'movie';
    var saved = getSavedProgress(item.id || item.tmdb_id || '', mt, item.title || item.name || '');
    var rPos = parseInt(item.resume_pos || (saved ? saved.pos : 0) || 0, 10) || 0;
    var rDur = saved ? (saved.dur || 0) : 0;
    if (rDur > 0 && (rPos / rDur) >= 0.92) rPos = 0;
    var rSeason = parseInt(item.resume_season || (saved ? saved.season : 0) || 0, 10) || 0;
    var rEp = parseInt(item.resume_episode || (saved ? saved.episode : 0) || 0, 10) || 0;

    curPreview = {
      id: String(item.id || item.tmdb_id || ''),
      type: mt,
      title: item.title || item.name || 'Título',
      year: item.year || '',
      poster: (item.poster || '').replace('/w185/', '/w500/').replace('/w342/', '/w500/'),
      backdrop: item.backdrop || '',
      rating: item.rating || '',
      overview: item.overview || '',
      genres: '',
      cast: '',
      trailerKey: '',
      resumePos: rPos,
      resumeSeason: rSeason,
      resumeEpisode: rEp
    };

    setBodyScrollLock(true);
    var ov = byId('tv-preview-ov');
    if (ov) {
      ov.style.display = 'block';
      ov.scrollTop = 0;
    }

    var badge = byId('tv-prev-badge');
    if (badge) badge.innerHTML = (mt === 'tv') ? '📺 SERIE' : '🎬 PELÍCULA';
    if (byId('tv-prev-title')) byId('tv-prev-title').innerHTML = escHtml(curPreview.title);
    var metaInit = [];
    if (curPreview.year) metaInit.push(curPreview.year);
    if (curPreview.rating) metaInit.push('★ ' + curPreview.rating);
    if (byId('tv-prev-meta')) byId('tv-prev-meta').innerHTML = escHtml(metaInit.join(' · '));
    if (byId('tv-prev-poster')) byId('tv-prev-poster').src = curPreview.poster || 'https://placehold.co/300x450/1C1A16/FDE68A?text=Sin+Poster';
    if (byId('tv-prev-ovw')) byId('tv-prev-ovw').innerHTML = curPreview.overview ? escHtml(curPreview.overview) : '⏳ Cargando sinopsis...';
    var castEl = byId('tv-prev-cast');
    if (castEl) { castEl.style.display = 'none'; castEl.innerHTML = ''; }

    var watchBtn = byId('tv-prev-watch-btn');
    var restartBtn = byId('tv-prev-restart-btn');
    if (rPos >= 30) {
      var resTag = (mt === 'tv' && rSeason > 0 && rEp > 0) ? (fmtEpCode(rSeason, rEp) + ' · ') : '';
      if (watchBtn) watchBtn.innerHTML = '▶ REANUDAR ' + resTag + fmtTime(rPos) + ' · Elegir enlace';
      if (restartBtn) restartBtn.style.display = 'inline-block';
    } else {
      if (watchBtn) watchBtn.innerHTML = (mt === 'tv') ? '▶ VER SERIE · Temporadas y enlaces' : '▶ VER PELÍCULA · Elegir enlace';
      if (restartBtn) restartBtn.style.display = 'none';
    }
    var stopBtn = byId('tv-prev-stop-tr-btn');
    if (stopBtn) stopBtn.style.display = 'none';

    var stage = byId('tv-prev-trailer-stage');
    if (stage) {
      var bg0 = curPreview.backdrop || curPreview.poster || '';
      stage.innerHTML = (bg0 ? ('<img class="tv-prev-tr-bg" src="' + escHtml(bg0) + '" alt="" />') : '')
        + '<div class="tv-prev-tr-scrim"><div class="tv-prev-tr-note">⏳ Buscando tráiler y sinopsis...</div></div>';
    }

    setTimeout(function () {
      var wb = byId('tv-prev-watch-btn');
      if (wb && ov && ov.style.display === 'block') {
        try { wb.focus(); } catch (e) {}
      }
    }, 60);

    if (!curPreview.id) {
      if (byId('tv-prev-ovw') && !curPreview.overview) {
        byId('tv-prev-ovw').innerHTML = 'Sinopsis no disponible para esta búsqueda directa.';
      }
      renderPreviewTrailerIdle();
      return;
    }

    var dKey = mt + '|' + curPreview.id;
    var cachedDet = detailCache.get(dKey);
    if (cachedDet) {
      applyPreviewDetails(cachedDet);
      return;
    }

    xhrJson('GET', '/api/kop/details?id=' + encodeURIComponent(curPreview.id) + '&type=' + encodeURIComponent(mt), null, function (err, d) {
      if (mySeq !== previewSeq || !curPreview) return;
      if (!err && d && d.id) {
        detailCache.set(dKey, d);
        applyPreviewDetails(d);
      } else {
        applyPreviewDetails(null);
      }
    }, 9000, 'preview');
  }

  window.tvClosePreview = function () {
    previewSeq++;
    abortChannel('preview');
    var stage = byId('tv-prev-trailer-stage');
    if (stage) stage.innerHTML = '';
    var stopBtn = byId('tv-prev-stop-tr-btn');
    if (stopBtn) stopBtn.style.display = 'none';
    var ov = byId('tv-preview-ov');
    if (ov) ov.style.display = 'none';
    var detOv = byId('tv-detail-ov');
    if (!detOv || detOv.style.display !== 'block') {
      setBodyScrollLock(false);
    }
    if (lastFocusedCardEl) {
      try { lastFocusedCardEl.focus(); } catch (e) {}
    }
  };

  window.tvPreviewProceedToWatch = function (fromStart) {
    if (!curPreview) return;
    var useResume = !fromStart && curPreview.resumePos >= 30;
    var itemToWatch = {
      id: curPreview.id,
      type: curPreview.type,
      title: curPreview.title,
      year: curPreview.year,
      poster: curPreview.poster,
      rating: curPreview.rating,
      overview: curPreview.overview,
      resumeOffset: useResume ? curPreview.resumePos : 0,
      resumeSeason: useResume ? curPreview.resumeSeason : 0,
      resumeEpisode: useResume ? curPreview.resumeEpisode : 0
    };
    previewSeq++;
    abortChannel('preview');
    var stage = byId('tv-prev-trailer-stage');
    if (stage) stage.innerHTML = '';
    var stopBtn = byId('tv-prev-stop-tr-btn');
    if (stopBtn) stopBtn.style.display = 'none';
    var ov = byId('tv-preview-ov');
    if (ov) ov.style.display = 'none';
    openDetail(itemToWatch);
  };

  /* ===== Detail & Streams ===== */
  function openDetail(item) {
    if (streamPollTimer) { clearTimeout(streamPollTimer); streamPollTimer = null; }
    abortChannel('streams');
    curDetail = {
      id: String(item.id || item.tmdb_id || ''),
      type: (item.type === 'tv' || item.type === 'anime' || item.media_type === 'tv') ? 'tv' : 'movie',
      title: item.title || 'Título',
      year: item.year || '',
      poster: item.poster || '',
      rating: item.rating || '',
      season: (item.resumeSeason && item.resumeSeason > 0) ? item.resumeSeason : 1,
      episode: (item.resumeEpisode && item.resumeEpisode > 0) ? item.resumeEpisode : 1,
      resumeOffset: parseInt(item.resumeOffset || 0, 10) || 0,
      pendingTargetSeason: (item.resumeSeason && item.resumeSeason > 0) ? item.resumeSeason : 0,
      pendingTargetEpisode: (item.resumeEpisode && item.resumeEpisode > 0) ? item.resumeEpisode : 0,
      seasonsList: [],
      episodesList: []
    };
    curStreams = [];
    curExtSubs = [];
    selectedExtSubUrl = '';

    setBodyScrollLock(true);
    var ov = byId('tv-detail-ov');
    if (ov) {
      ov.style.display = 'block';
      ov.scrollTop = 0;
    }
    if (byId('tv-det-title')) byId('tv-det-title').innerHTML = escHtml(curDetail.title);
    if (byId('tv-det-meta')) byId('tv-det-meta').innerHTML = escHtml((curDetail.year || '') + (curDetail.rating ? (' · ★ ' + curDetail.rating) : ''));
    if (byId('tv-det-ovw')) byId('tv-det-ovw').innerHTML = item.overview ? escHtml(item.overview) : 'Cargando ficha...';
    if (byId('tv-det-poster')) byId('tv-det-poster').src = curDetail.poster || 'https://placehold.co/300x450/1C1A16/FDE68A?text=Sin+Poster';
    var bestBtn = byId('tv-play-best-btn');
    if (bestBtn) {
      bestBtn.style.display = 'none';
      bestBtn.innerHTML = curDetail.resumeOffset >= 30
        ? ('⚡ Reanudar en ' + fmtTime(curDetail.resumeOffset))
        : '⚡ Reproducir Mejor Opción';
    }
    if (byId('tv-subs-box')) byId('tv-subs-box').style.display = 'none';
    if (byId('tv-streams-list')) byId('tv-streams-list').innerHTML = '<div class="tv-empty">⏳ Buscando los mejores enlaces H.264 / Latino...</div>';

    var sBox = byId('tv-series-box');
    if (curDetail.type === 'tv') {
      if (sBox) sBox.style.display = 'block';
      loadTvSeasons(curDetail.id, curDetail.title);
    } else {
      if (sBox) sBox.style.display = 'none';
      fetchTvStreams(curDetail.title, 'movie', curDetail.id);
    }
  }

  window.tvCloseDetail = function () {
    if (streamPollTimer) { clearTimeout(streamPollTimer); streamPollTimer = null; }
    abortChannel('streams');
    var ov = byId('tv-detail-ov');
    if (ov) ov.style.display = 'none';
    var prevOv = byId('tv-preview-ov');
    if (!prevOv || prevOv.style.display !== 'block') {
      setBodyScrollLock(false);
    }
    if (lastFocusedCardEl) {
      try { lastFocusedCardEl.focus(); } catch (e) {}
    }
  };

  function renderTvSeasons(d, tmdbId, title) {
    var sr = byId('tv-seasons-row');
    var seasons = (d && d.seasons) ? d.seasons : [];
    if (!seasons.length) {
      curDetail.seasonsList = [];
      fetchTvStreams(title + ' S01E01', 'tv', tmdbId);
      return;
    }
    if (d.tmdb_id) curDetail.id = String(d.tmdb_id);
    if (d.series_name) curDetail.title = d.series_name;
    curDetail.seasonsList = [];
    var html = '';
    var i;
    var pickS = seasons[0].season;
    for (i = 0; i < seasons.length; i++) {
      var sn = seasons[i].season;
      curDetail.seasonsList.push(sn);
      if (curDetail.pendingTargetSeason && sn === curDetail.pendingTargetSeason) {
        pickS = sn;
      }
      html += '<button type="button" id="tv-sn-' + sn + '" class="tv-ep-chip tv-focusable' + (sn === pickS ? ' active' : '') + '" onclick="window._tvPickSeason(' + sn + ')">Temp ' + sn + '</button>';
    }
    curDetail.pendingTargetSeason = 0;
    if (sr) sr.innerHTML = html;
    window._tvPickSeason(pickS);
  }

  function loadTvSeasons(tmdbId, title) {
    var sr = byId('tv-seasons-row');
    var er = byId('tv-episodes-row');
    if (sr) sr.innerHTML = 'Cargando temporadas...';
    if (er) er.innerHTML = '';
    var sk = String(tmdbId || '') + '|' + String(title || '');
    var cached = seasonsCache.get(sk);
    if (cached) {
      renderTvSeasons(cached, tmdbId, title);
      return;
    }
    xhrJson('GET', '/api/kop/tv_seasons?tmdb_id=' + encodeURIComponent(tmdbId) + '&q=' + encodeURIComponent(title), null, function (err, d) {
      if (!err && d && d.seasons && d.seasons.length) seasonsCache.set(sk, d);
      renderTvSeasons(d, tmdbId, title);
    });
  }

  function renderTvEpisodes(sNum, d) {
    var er = byId('tv-episodes-row');
    var eps = (d && d.episodes) ? d.episodes : [];
    if (!eps.length) {
      curDetail.episodesList = [];
      var code0 = fmtEpCode(sNum, 1);
      fetchTvStreams(curDetail.title + ' ' + code0, 'tv', curDetail.id);
      return;
    }
    curDetail.episodesList = [];
    var html = '';
    var i;
    var pickE = eps[0].episode;
    for (i = 0; i < eps.length; i++) {
      var epn = eps[i].episode;
      curDetail.episodesList.push(epn);
      if (curDetail.pendingTargetEpisode && epn === curDetail.pendingTargetEpisode) {
        pickE = epn;
      }
      var label = 'E' + (epn < 10 ? '0' + epn : epn) + (eps[i].title ? (' · ' + eps[i].title.slice(0, 20)) : '');
      html += '<button type="button" id="tv-ep-' + epn + '" class="tv-ep-chip tv-focusable' + (epn === pickE ? ' active' : '') + '" onclick="window._tvPickEpisode(' + sNum + ',' + epn + ')">' + escHtml(label) + '</button>';
    }
    curDetail.pendingTargetEpisode = 0;
    if (er) er.innerHTML = html;
    window._tvPickEpisode(sNum, pickE);
  }

  window._tvPickSeason = function (sNum) {
    curDetail.season = sNum;
    var sr = byId('tv-seasons-row');
    if (sr) {
      var btns = sr.getElementsByTagName('button');
      var i;
      for (i = 0; i < btns.length; i++) {
        btns[i].className = 'tv-ep-chip tv-focusable' + (btns[i].id === ('tv-sn-' + sNum) ? ' active' : '');
      }
    }
    var er = byId('tv-episodes-row');
    if (er) er.innerHTML = 'Cargando episodios...';
    var ek = String(curDetail.id || '') + '|' + sNum;
    var cached = episodesCache.get(ek);
    if (cached) {
      renderTvEpisodes(sNum, cached);
      return;
    }
    xhrJson('GET', '/api/kop/tv_episodes?tmdb_id=' + encodeURIComponent(curDetail.id) + '&season=' + sNum, null, function (err, d) {
      if (!err && d && d.episodes && d.episodes.length) episodesCache.set(ek, d);
      renderTvEpisodes(sNum, d);
    });
  };

  window._tvPickEpisode = function (sNum, eNum) {
    if (curDetail.season !== sNum || curDetail.episode !== eNum) {
      curDetail.resumeOffset = 0;
      var bestBtn = byId('tv-play-best-btn');
      if (bestBtn) bestBtn.innerHTML = '⚡ Reproducir Mejor Opción';
    }
    curDetail.season = sNum;
    curDetail.episode = eNum;
    var er = byId('tv-episodes-row');
    if (er) {
      var btns = er.getElementsByTagName('button');
      var i;
      for (i = 0; i < btns.length; i++) {
        btns[i].className = 'tv-ep-chip tv-focusable' + (btns[i].id === ('tv-ep-' + eNum) ? ' active' : '');
      }
    }
    var code = fmtEpCode(sNum, eNum);
    fetchTvStreams(curDetail.title + ' ' + code, 'tv', curDetail.id);
  };

  function renderStreamsList(streams, subs) {
    curStreams = streams || [];
    if (subs && subs.length) {
      curExtSubs = subs;
      var sBox = byId('tv-subs-box');
      var sRow = byId('tv-subs-row');
      if (sBox && sRow) {
        sBox.style.display = 'block';
        var sh = '<button type="button" class="tv-ep-chip tv-focusable' + (!selectedExtSubUrl ? ' active' : '') + '" onclick="window._tvPickSub(-1)">Sin externo</button>';
        var j;
        for (j = 0; j < subs.length && j < 8; j++) {
          var isAct = (selectedExtSubUrl === subs[j].url);
          sh += '<button type="button" class="tv-ep-chip tv-focusable' + (isAct ? ' active' : '') + '" onclick="window._tvPickSub(' + j + ')">💬 ' + escHtml(subs[j].label.slice(0, 32)) + '</button>';
        }
        sRow.innerHTML = sh;
      }
    }
    var bestBtn = byId('tv-play-best-btn');
    if (bestBtn) bestBtn.style.display = curStreams.length ? 'block' : 'none';
    var box = byId('tv-streams-list');
    if (!box) return;
    if (!curStreams.length) {
      box.innerHTML = '<div class="tv-empty">Buscando más fuentes... (o envía un enlace desde tu celular)</div>';
      return;
    }
    var html = '';
    var i;
    for (i = 0; i < curStreams.length && i < 25; i++) {
      var s = curStreams[i];
      var tags = '';
      if (s.is_latino) tags += '<span class="tv-st-tag gold">🇲🇽 LAT</span>';
      if (s.is_http) tags += '<span class="tv-st-tag green">⚡ Directo</span>';
      else if (s.instant_rd) tags += '<span class="tv-st-tag green">⚡ RD</span>';
      else tags += '<span class="tv-st-tag">🐢 P2P</span>';
      tags += '<span class="tv-st-tag">' + escHtml(s.quality) + '</span>';
      if (s.is_hevc) tags += '<span class="tv-st-tag">HEVC→H264</span>';
      else tags += '<span class="tv-st-tag green">H.264 ✓</span>';
      if (s.size) tags += '<span class="tv-st-tag">' + escHtml(s.size) + '</span>';
      tags += '<span class="tv-st-tag">' + escHtml(s.source) + '</span>';
      html += '<button type="button" class="tv-stream-row tv-focusable" onclick="window._tvPlayIdx(' + i + ')">'
        + '<div class="tv-st-info">'
        + '<div class="tv-st-title">' + escHtml(s.title) + '</div>'
        + '<div class="tv-st-tags">' + tags + '</div>'
        + '</div>'
        + '<span class="tv-st-play-pill">▶ Ver</span>'
        + '</button>';
    }
    box.innerHTML = html;
  }

  window._tvPickSub = function (idx) {
    if (idx < 0 || !curExtSubs[idx]) {
      selectedExtSubUrl = '';
      showToast('Subtítulo externo desactivado');
    } else {
      selectedExtSubUrl = curExtSubs[idx].url;
      showToast('💬 Subtítulo listo: ' + curExtSubs[idx].label.slice(0, 30));
    }
    renderStreamsList(curStreams, curExtSubs);
  };

  function fetchTvStreams(q, type, tmdbId) {
    if (streamPollTimer) { clearTimeout(streamPollTimer); streamPollTimer = null; }
    var st = byId('tv-detail-status');
    if (st) st.innerHTML = '⏳ Consultando tus addons...';
    if (byId('tv-streams-list')) byId('tv-streams-list').innerHTML = '<div class="tv-empty">⏳ Buscando enlaces para Samsung TV...</div>';
    var url = '/api/tv/streams?q=' + encodeURIComponent(q) + '&type=' + encodeURIComponent(type || 'movie') + '&picked=1';
    if (tmdbId) url += '&tmdb_id=' + encodeURIComponent(tmdbId);
    xhrJson('GET', url, null, function (err, d) {
      if (err || !d) {
        if (st) st.innerHTML = 'Error al buscar fuentes';
        if (byId('tv-streams-list')) byId('tv-streams-list').innerHTML = '<div class="tv-empty">⚠️ Tardó demasiado en responder. Intenta abrir la película de nuevo.</div>';
        return;
      }
      if (d.title && byId('tv-det-title')) byId('tv-det-title').innerHTML = escHtml(d.title);
      if (d.overview && byId('tv-det-ovw')) byId('tv-det-ovw').innerHTML = escHtml(d.overview);
      if (d.poster && byId('tv-det-poster')) byId('tv-det-poster').src = d.poster;
      if (byId('tv-det-meta')) {
        var metaP = [];
        if (d.year) metaP.push(d.year);
        if (d.rating) metaP.push('★ ' + d.rating);
        if (d.genres && d.genres.length) metaP.push(d.genres.slice(0, 3).join(' · '));
        byId('tv-det-meta').innerHTML = escHtml(metaP.join(' · '));
      }
      renderStreamsList(d.streams || [], d.subtitles || []);
      if (d.pending_id) {
        if (st) st.innerHTML = '⏳ ' + (d.streams || []).length + ' enlaces · cargando más addons...';
        pollPendingStreams(d.pending_id, 0);
      } else {
        if (st) st.innerHTML = '✓ ' + (d.streams || []).length + ' enlaces listos';
      }
    }, 26000, 'streams');
  }

  function pollPendingStreams(pid, tries) {
    if (tries > 18) return;
    streamPollTimer = setTimeout(function () {
      xhrJson('GET', '/api/tv/streams_poll?id=' + encodeURIComponent(pid), null, function (err, d) {
        if (err || !d) return;
        renderStreamsList(d.streams || [], d.subtitles || []);
        var st = byId('tv-detail-status');
        if (d.done) {
          if (st) st.innerHTML = '✓ ' + (d.streams || []).length + ' enlaces listos';
        } else {
          if (st) st.innerHTML = '⏳ ' + (d.streams || []).length + ' enlaces · cargando más...';
          pollPendingStreams(pid, tries + 1);
        }
      }, 10000);
    }, 1000);
  }

  window.tvPlayBestStream = function () {
    if (curStreams && curStreams.length) window._tvPlayIdx(0);
  };

  function buildCurrentMediaMeta() {
    if (!curDetail) return null;
    return {
      id: curDetail.id || '',
      type: curDetail.type || 'movie',
      title: curDetail.title || '',
      poster: curDetail.poster || '',
      year: curDetail.year || '',
      rating: curDetail.rating || '',
      season: curDetail.season || 1,
      episode: curDetail.episode || 1,
      seasonsList: curDetail.seasonsList ? curDetail.seasonsList.slice(0) : [],
      episodesList: curDetail.episodesList ? curDetail.episodesList.slice(0) : []
    };
  }

  window._tvPlayIdx = function (idx) {
    var s = curStreams[idx];
    if (!s) return;
    var myResSeq = ++pState.resolveSeq;
    var playTitle = (curDetail ? curDetail.title : s.title);
    if (curDetail && curDetail.type === 'tv') {
      playTitle += ' ' + fmtEpCode(curDetail.season, curDetail.episode);
    }
    var startOffset = (curDetail && curDetail.resumeOffset >= 30) ? curDetail.resumeOffset : 0;
    var metaObj = buildCurrentMediaMeta();
    if (s.is_http) {
      openTvPlayer({ url: s.url, stream_magnet: s.url, use_rd: false, title: playTitle, sub_url: selectedExtSubUrl, offset: startOffset, force_hevc: s.is_hevc, media_meta: metaObj });
      return;
    }
    var stEl = byId('tv-detail-status');
    var msgRes = s.instant_rd ? '⚡ Abriendo enlace instantáneo RD...' : '⏳ Resolviendo torrent (elige ⚡ Directo / ⚡ RD para carga rápida)...';
    if (stEl) stEl.innerHTML = msgRes;
    showToast(msgRes, 6000);
    var epP = '';
    if (curDetail && curDetail.type === 'tv') {
      epP = '&ep=' + fmtEpCode(curDetail.season, curDetail.episode);
    }
    var endpoint = s.use_rd ? '/rd_stream?magnet=' : '/stream/start?magnet=';
    xhrJson('GET', endpoint + encodeURIComponent(s.url) + epP, null, function (err, d) {
      if (myResSeq !== pState.resolveSeq) return;
      if (err || !d || d.error || !d.url) {
        var errMsg = (d && d.error) ? d.error : 'tardó demasiado — prueba otro enlace ⚡ Directo o ⚡ RD';
        if (stEl) stEl.innerHTML = '⚠️ ' + escHtml(errMsg);
        showToast('⚠️ ' + errMsg, 4500);
        return;
      }
      if (stEl) stEl.innerHTML = '✓ Enlace listo';
      openTvPlayer({ url: d.url, stream_magnet: s.url, use_rd: !!s.use_rd, title: playTitle, sub_url: selectedExtSubUrl, offset: startOffset, force_hevc: s.is_hevc, media_meta: metaObj });
    }, 38000);
  };

  /* ===== Subtitle VTT Parser & O(1) Cursor Lookup (ES5) ===== */
  function parseVttTime(str) {
    var parts = String(str || '').replace(',', '.').split(':');
    if (parts.length === 3) {
      return parseFloat(parts[0]) * 3600 + parseFloat(parts[1]) * 60 + parseFloat(parts[2]);
    }
    if (parts.length === 2) {
      return parseFloat(parts[0]) * 60 + parseFloat(parts[1]);
    }
    return 0;
  }

  function parseVtt(raw) {
    var cues = [];
    if (!raw) return cues;
    var blocks = String(raw).replace(/\r\n/g, '\n').replace(/\r/g, '\n').split(/\n\n+/);
    var i;
    for (i = 0; i < blocks.length; i++) {
      var lines = blocks[i].split('\n');
      var timeIdx = -1;
      var j;
      for (j = 0; j < lines.length; j++) {
        if (lines[j].indexOf('-->') !== -1) { timeIdx = j; break; }
      }
      if (timeIdx === -1) continue;
      var m = lines[timeIdx].split('-->');
      var st = parseVttTime(m[0].replace(/^\s+|\s+$/g, ''));
      var en = parseVttTime(m[1].replace(/^\s+|\s+$/g, '').split(' ')[0]);
      var txt = lines.slice(timeIdx + 1).join('\n').replace(/<[^>]+>/g, '').replace(/^\s+|\s+$/g, '');
      if (txt && en > st) {
        cues.push({ s: st, e: en, t: txt });
      }
    }
    return cues;
  }

  function findCueBinary(cues, sec) {
    var lo = 0;
    var hi = cues.length - 1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      var c = cues[mid];
      if (sec < c.s) hi = mid - 1;
      else if (sec > c.e) lo = mid + 1;
      else return mid;
    }
    return -1;
  }

  function renderActiveSub(realSec) {
    var el = dom.subText || byId('tv-sub-text');
    if (!el) return;
    var found = '';
    if (pState.subMode !== 'none' && pState.subCues.length) {
      var lookupSec = (pState.subMode === 'mkv' && pState.subAbs === false) ? (realSec - (pState.subBase || 0)) : realSec;
      var cues = pState.subCues;
      var idx = pState.subCueIdx;
      var hit = -1;
      if (idx >= 0 && idx < cues.length) {
        if (lookupSec >= cues[idx].s && lookupSec <= cues[idx].e) {
          hit = idx;
        } else if ((idx + 1) < cues.length && lookupSec >= cues[idx + 1].s && lookupSec <= cues[idx + 1].e) {
          hit = idx + 1;
        } else if ((idx + 1) < cues.length && lookupSec > cues[idx].e && lookupSec < cues[idx + 1].s) {
          hit = -1;
        } else {
          hit = findCueBinary(cues, lookupSec);
        }
      } else {
        hit = findCueBinary(cues, lookupSec);
      }
      if (hit >= 0) {
        pState.subCueIdx = hit;
        found = cues[hit].t;
      }
    }
    if (found === pState._lastSubTxt) return;
    pState._lastSubTxt = found;
    if (found) {
      el.innerHTML = escHtml(found).replace(/\n/g, '<br>');
      el.style.display = 'inline-block';
    } else {
      el.style.display = 'none';
    }
  }

  function loadExtSubVtt(url) {
    pState.subCues = [];
    pState.subCueIdx = 0;
    pState.subAbs = true;
    pState.subBase = 0;
    pState._lastSubTxt = null;
    if (!url) return;
    xhrText('/sub_vtt?url=' + encodeURIComponent(url), function (err, txt) {
      if (!err && txt) {
        pState.subCues = parseVtt(txt);
        pState.subCueIdx = 0;
      }
    });
  }

  function startMkvSubPoll() {
    if (subPollTimer) clearInterval(subPollTimer);
    pState._lastVttSig = '';
    subPollTimer = setInterval(function () {
      if (!pState.open || pState.subMode !== 'mkv') return;
      xhrJson('GET', '/tv_live_state?sid=' + encodeURIComponent(TV_SID), null, function (err, d) {
        if (!err && d) {
          if (typeof d.sub_abs === 'boolean') pState.subAbs = d.sub_abs;
          if (typeof d.sub_ss === 'number' && d.sub_ss >= 0) pState.subBase = d.sub_ss;
          if (d.vtt) {
            var sig = d.vtt.length + '|' + d.vtt.slice(-80);
            if (sig !== pState._lastVttSig) {
              pState._lastVttSig = sig;
              pState.subCues = parseVtt(d.vtt);
              pState.subCueIdx = 0;
            }
          }
          if (typeof d.remux_ss === 'number' && d.remux_ss >= 0) {
            pState.remuxBase = d.remux_ss;
          }
        }
      });
    }, 1500);
  }

  /* ===== Isolated Samsung TV Player (sid=samsung_tv) ===== */
  function updatePlayerBadges() {
    var audBtn = byId('tv-p-aud');
    if (audBtn) {
      var tr = pState.tracks[pState.audioIdx];
      audBtn.innerHTML = '🔊 ' + escHtml(tr ? tr.lang.slice(0, 18) : ('Audio ' + (pState.audioIdx + 1)));
    }
    var subBtn = byId('tv-p-sub');
    if (subBtn) {
      if (pState.subMode === 'ext') subBtn.innerHTML = '💬 Sub: Externo';
      else if (pState.subMode === 'mkv' && pState.subMkvIdx >= 0) subBtn.innerHTML = '💬 Sub MKV #' + (pState.subMkvIdx + 1);
      else subBtn.innerHTML = '💬 Sub: OFF';
    }
    var sndBtn = byId('tv-p-snd');
    var sndNames = { hls: '🎵 HLS TV', ts: '🎵 MPEG-TS', mp3: '🎵 MP4+MP3', direct: '🎵 Directo' };
    if (sndBtn) {
      sndBtn.innerHTML = sndNames[pState.soundMode] || '🎵 HLS TV';
    }
    var vmBtn = byId('tv-p-vmode');
    if (vmBtn) {
      vmBtn.innerHTML = pState.vtrans ? '🔧 H.264 TV' : '🔧 Copia';
    }
    var metaEl = byId('tv-p-meta');
    if (metaEl) {
      var vc = pState.vcodec ? pState.vcodec.toUpperCase() : 'AUTO';
      var smLbl = sndNames[pState.soundMode] || 'HLS TV';
      metaEl.innerHTML = 'Samsung TV · ' + smLbl + ' · ' + (pState.vtrans ? 'H.264 TV' : vc);
    }
  }

  function showLoader(show, txt) {
    var el = byId('tv-p-loader');
    if (!el) return;
    if (txt) el.innerHTML = escHtml(txt);
    el.style.display = show ? 'block' : 'none';
  }

  window.tvShowHud = function (autoHide) {
    var hud = byId('tv-player-hud');
    if (!hud) return;
    hud.className = 'tv-player-hud';
    if (hudTimer) clearTimeout(hudTimer);
    if (autoHide !== false) {
      hudTimer = setTimeout(function () {
        var v = byId('tv-video');
        if (pState.open && v && !v.paused && pState.pendingSeek === null) {
          hud.className = 'tv-player-hud is-hidden';
        }
      }, 12000);
    }
  };

  var hlsInst = null;
  function destroyHls() {
    if (!hlsInst) return;
    try { hlsInst.stopLoad(); } catch (e1) {}
    try { hlsInst.detachMedia(); } catch (e2) {}
    try { hlsInst.destroy(); } catch (e3) {}
    hlsInst = null;
  }

  function reloadTvVideo(msg, isRetry) {
    var v = byId('tv-video');
    if (!v || !pState.rawUrl) return;
    var seq = ++pState.loadSeq;
    pState.wantPlay = true;
    pState.seekRetried = !!isRetry;
    if (pState.stallTimer) { clearTimeout(pState.stallTimer); pState.stallTimer = null; }
    updatePlayerBadges();
    showLoader(true, msg || ('⏳ Cargando en ' + fmtTime(pState.offset) + '...'));
    tvShowHud(true);

    var ssInt = Math.floor(pState.offset);
    var tsNow = new Date().getTime();
    var sm = pState.soundMode || 'hls';
    var sParam = '';
    if (pState.subMode === 'mkv' && pState.subMkvIdx >= 0) {
      sParam = '&s=' + pState.subMkvIdx;
      pState.subCues = [];
      pState.subCueIdx = 0;
      pState.subAbs = (sm === 'direct');
      pState.subBase = ssInt;
      pState._lastSubTxt = null;
      startMkvSubPoll();
    } else if (pState.subMode === 'ext' && pState.subExtUrl) {
      if (!pState.subCues.length) loadExtSubVtt(pState.subExtUrl);
    }
    var vtParam = pState.vtrans ? '&vtrans=h264' : '';

    /* Detach HLS.js & pause BEFORE stopping FFmpeg so Tizen 4.0 never freezes */
    destroyHls();
    try { v.pause(); } catch (e0) {}

    xhrJson('POST', '/tv_stop?sid=' + encodeURIComponent(TV_SID), {}, function () {
      if (seq !== pState.loadSeq || !pState.open) return;
      if (sm === 'hls') {
        pState.remuxBase = ssInt;
        var hlsUrl = '/tv_hls/start?sid=' + encodeURIComponent(TV_SID)
          + '&u=' + encodeURIComponent(pState.rawUrl)
          + '&a=' + pState.audioIdx
          + sParam
          + vtParam
          + '&ss=' + ssInt
          + '&t=' + tsNow;
        showLoader(true, msg || '⏳ Preparando HLS.js (audio + video)...');
        xhrJson('GET', hlsUrl, null, function (errH, dh) {
          if (seq !== pState.loadSeq || !pState.open) return;
          if (errH || !dh || !dh.ok || !dh.m3u8) {
            pState.soundMode = 'mp3';
            showToast('🎵 HLS no disponible — cambiando a MP4+MP3...');
            reloadTvVideo('🎵 Cargando MP4+MP3...', true);
            return;
          }
          setTimeout(function () {
            if (seq !== pState.loadSeq || !pState.open) return;
            v.muted = false;
            v.volume = 1.0;
            if (window.Hls && window.Hls.isSupported()) {
              destroyHls();
              hlsInst = new window.Hls({
                enableWorker: false,
                lowLatencyMode: false,
                liveMaxLatencyDurationCount: Infinity,
                maxBufferLength: 24,
                maxMaxBufferLength: 40,
                startPosition: 0,
                maxFragLookUpTolerance: 0.5
              });
              hlsInst.loadSource(dh.m3u8);
              hlsInst.attachMedia(v);
              hlsInst.on(window.Hls.Events.MANIFEST_PARSED, function () {
                if (seq !== pState.loadSeq || !pState.open) return;
                v.muted = false;
                v.volume = 1.0;
                var mEl = byId('tv-p-meta');
                if (mEl) mEl.innerHTML = 'Samsung TV · HLS.js MSE ✓ · AAC Estéreo';
                try {
                  var prH = v.play();
                  if (prH && prH.catch) prH.catch(function () {});
                } catch (eH) {}
              });
              hlsInst.on(window.Hls.Events.ERROR, function (_ev, data) {
                if (!data || !data.fatal || seq !== pState.loadSeq || !pState.open) return;
                if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) {
                  try { hlsInst.startLoad(); } catch (eN) {}
                } else if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) {
                  try { hlsInst.recoverMediaError(); } catch (eM) {}
                } else {
                  destroyHls();
                  pState.soundMode = 'mp3';
                  showToast('🎵 Reintentando en MP4+MP3...');
                  reloadTvVideo('🎵 Cargando MP4+MP3...', true);
                }
              });
            } else {
              v.src = dh.m3u8 + '?t=' + (new Date().getTime());
              v.load();
              try {
                var prN = v.play();
                if (prN && prN.catch) prN.catch(function () {});
              } catch (eN2) {}
            }
          }, 160);
        }, 18000);
        return;
      }

      var src = '';
      if (sm === 'direct') {
        pState.remuxBase = 0;
        src = '/tv_direct?sid=' + encodeURIComponent(TV_SID)
          + '&u=' + encodeURIComponent(pState.rawUrl)
          + '&t=' + tsNow;
      } else {
        pState.remuxBase = ssInt;
        var extraMode = (sm === 'ts') ? '&fmt=mpegts' : '&acodec=mp3';
        src = '/tv_remux?tv_profile=1&sid=' + encodeURIComponent(TV_SID)
          + '&u=' + encodeURIComponent(pState.rawUrl)
          + '&a=' + pState.audioIdx
          + sParam
          + vtParam
          + extraMode
          + '&ss=' + ssInt
          + '&t=' + tsNow;
      }
      setTimeout(function () {
        if (seq !== pState.loadSeq || !pState.open) return;
        v.muted = false;
        v.volume = 1.0;
        v.src = src;
        v.load();
        try {
          var pr = v.play();
          if (pr && pr.catch) pr.catch(function () {});
        } catch (e1) {}
      }, 280);
    }, 3000);

    /* Auto-recovery if seek stalls in Tizen M56 */
    pState.stallTimer = setTimeout(function () {
      if (!pState.open || seq !== pState.loadSeq || !pState.wantPlay) return;
      if (v.readyState >= 2 && v.paused) {
        try { v.play(); } catch (e2) {}
        return;
      }
      if (v.readyState < 2 && !pState.seekRetried) {
        showToast('🔄 Reintentando salto a ' + fmtTime(pState.offset) + '...');
        reloadTvVideo('🔄 Reintentando en ' + fmtTime(pState.offset) + '...', true);
      }
    }, 15000);
  }

  function computeNextEpisode(meta) {
    if (!meta || meta.type !== 'tv') return null;
    var eps = meta.episodesList || [];
    var seasons = meta.seasonsList || [];
    var i;
    for (i = 0; i < eps.length; i++) {
      if (eps[i] === meta.episode && (i + 1) < eps.length) {
        var nextE = eps[i + 1];
        return { season: meta.season, episode: nextE, crossSeason: false, label: fmtEpCode(meta.season, nextE) };
      }
    }
    for (i = 0; i < seasons.length; i++) {
      if (seasons[i] === meta.season && (i + 1) < seasons.length) {
        var nextS = seasons[i + 1];
        return { season: nextS, episode: 1, crossSeason: true, label: fmtEpCode(nextS, 1) };
      }
    }
    return null;
  }

  function updateNextEpisodeButton() {
    var btn = dom.nextBtn || byId('tv-p-next');
    if (!btn) return;
    var nxt = computeNextEpisode(pState.mediaMeta);
    if (nxt) {
      btn.innerHTML = '⏭ ' + escHtml(nxt.label);
      btn.style.display = 'inline-block';
    } else {
      btn.style.display = 'none';
    }
  }

  window.tvNextEpisode = function () {
    var meta = pState.mediaMeta;
    var nxt = computeNextEpisode(meta);
    if (!nxt) {
      showToast('No hay más episodios disponibles');
      return;
    }
    /* Mark current episode watched */
    if (meta && meta.title) {
      var epKey = (String(meta.id || meta.title).toLowerCase()) + '_' + fmtEpCode(meta.season, meta.episode).toLowerCase();
      xhrJson('POST', '/api/kop/watched_episodes', {
        ep_key: epKey,
        watched: true,
        series_title: meta.title,
        season: meta.season,
        episode: meta.episode
      }, function () {}, 4000);
    }
    tvStopPlayer();
    showToast('⏭ Cargando enlaces de ' + nxt.label + '...', 3200);
    var detOv = byId('tv-detail-ov');
    if (detOv) detOv.style.display = 'block';
    setBodyScrollLock(true);
    if (curDetail) {
      curDetail.resumeOffset = 0;
      if (nxt.crossSeason) {
        curDetail.pendingTargetEpisode = nxt.episode;
        window._tvPickSeason(nxt.season);
      } else {
        window._tvPickEpisode(nxt.season, nxt.episode);
      }
    }
  };

  function setMainLayerVisible(visible) {
    var val = visible ? '' : 'hidden';
    if (dom.mainWrap) dom.mainWrap.style.visibility = val;
    if (dom.headerWrap) dom.headerWrap.style.visibility = val;
  }

  function openTvPlayer(opts) {
    var url = opts.url || '';
    if (!url) return;
    pState.open = true;
    pState.wantPlay = true;
    pState.seekRetried = false;
    pState.rawUrl = url;
    pState.title = opts.title || 'The Kop Cinema';
    pState.offset = Math.max(0, parseInt(opts.offset || 0, 10) || 0);
    pState.dur = 0;
    pState.audioIdx = (typeof opts.audio_idx === 'number' && opts.audio_idx >= 0) ? opts.audio_idx : 0;
    pState.tracks = [];
    pState.mkvSubs = [];
    pState.subCues = [];
    pState.subCueIdx = 0;
    pState._lastSubTxt = null;
    pState._lastSecInt = -1;
    pState._lastProgPct = -1;
    pState._lastVttSig = '';
    pState._lastSaveTs = 0;
    pState.mediaMeta = opts.media_meta || null;
    pState.streamMagnet = opts.stream_magnet || url;
    pState.useRd = (opts.use_rd !== false);
    pState.subExtUrl = opts.sub_url || '';
    pState.subMode = pState.subExtUrl ? 'ext' : 'none';
    pState.subMkvIdx = -1;
    pState.vcodec = '';
    pState.vtrans = !!opts.force_hevc;
    pState.pendingSeek = null;

    setBodyScrollLock(true);
    setMainLayerVisible(false);
    var ov = byId('tv-player-ov');
    if (ov) ov.style.display = 'block';
    if (byId('tv-p-title')) byId('tv-p-title').innerHTML = escHtml(pState.title);
    if (dom.tCur) dom.tCur.textContent = fmtTime(pState.offset);
    if (dom.tDur) dom.tDur.textContent = '--:--:--';
    if (dom.progFill) dom.progFill.style.width = '0%';
    updateNextEpisodeButton();
    tvShowHud(true);
    showLoader(true, '⏳ Analizando audio y video para Samsung TV...');

    if (pState.subMode === 'ext') loadExtSubVtt(pState.subExtUrl);

    var launched = false;
    var mySeq = pState.loadSeq;
    function launchOnce() {
      if (launched || !pState.open || mySeq !== pState.loadSeq) return;
      launched = true;
      reloadTvVideo('⏳ Iniciando reproducción...');
    }
    var tmr = setTimeout(launchOnce, 2200);

    xhrJson('GET', '/tv_probe?sid=' + encodeURIComponent(TV_SID) + '&u=' + encodeURIComponent(url), null, function (err, d) {
      clearTimeout(tmr);
      if (!pState.open || err || !d) { launchOnce(); return; }
      if (d.duration && d.duration > 0) {
        pState.dur = d.duration;
        if (byId('tv-t-dur')) byId('tv-t-dur').innerHTML = fmtTime(pState.dur);
      }
      var needLateH264 = false;
      if (d.vcodec) {
        pState.vcodec = String(d.vcodec).toLowerCase();
        if (pState.vcodec === 'hevc' || pState.vcodec === 'h265' || pState.vcodec === 'av1' || pState.vcodec === 'vp9') {
          if (!pState.vtrans) needLateH264 = true;
          pState.vtrans = true;
        }
      }
      var prevAudIdx = pState.audioIdx;
      var needLateAudio = false;
      if (d.tracks && d.tracks.length) {
        pState.tracks = d.tracks;
        /* Strict priority: 1. Latino (0) -> 2. Castellano (1) -> Español (2) -> 3. Inglés (3) -> fallback 0 */
        if (!(typeof opts.audio_idx === 'number' && opts.audio_idx >= 0)) {
          var bestIdx = (typeof d.tracks[0].idx === 'number') ? d.tracks[0].idx : 0;
          var bestPrio = (typeof d.tracks[0].prio === 'number') ? d.tracks[0].prio : 9;
          var i;
          for (i = 0; i < d.tracks.length; i++) {
            var pr = (typeof d.tracks[i].prio === 'number') ? d.tracks[i].prio : 9;
            var trIdx = (typeof d.tracks[i].idx === 'number') ? d.tracks[i].idx : i;
            if (pr <= 3 && pr < bestPrio) { bestPrio = pr; bestIdx = trIdx; }
            else if (bestPrio >= 10 && pr < bestPrio) { bestPrio = pr; bestIdx = trIdx; }
          }
          pState.audioIdx = bestIdx;
          if (launched && pState.audioIdx !== prevAudIdx) needLateAudio = true;
        }
      }
      if (d.mkv_subs && d.mkv_subs.length) {
        pState.mkvSubs = [];
        var k;
        for (k = 0; k < d.mkv_subs.length; k++) {
          if (!d.mkv_subs[k].is_image) pState.mkvSubs.push(d.mkv_subs[k]);
        }
        /* Subtitles stay OFF by default until the user manually selects one */
      }
      updatePlayerBadges();
      if (!launched) {
        launchOnce();
      } else if (needLateH264) {
        showToast('🔧 Video HEVC detectado — activando modo H.264 TV...');
        reloadTvVideo('🔧 Convirtiendo video a H.264 para Samsung TV...');
      } else if (needLateAudio) {
        var chosenLbl = (pState.tracks[pState.audioIdx] && pState.tracks[pState.audioIdx].lang) || 'Audio preferido';
        showToast('🔊 Cambiando a ' + chosenLbl + '...');
        reloadTvVideo('🔊 Cambiando a ' + chosenLbl + '...');
      }
    });
  }

  window.tvTogglePlay = function () {
    var v = byId('tv-video');
    if (!v) return;
    if (v.paused) {
      pState.wantPlay = true;
      try {
        var pr = v.play();
        if (pr && pr.catch) pr.catch(function () {});
      } catch (e) {}
      tvShowHud(true);
    } else {
      pState.wantPlay = false;
      v.pause();
      tvShowHud(false);
    }
  };

  window.tvSeek = function (delta) {
    var v = byId('tv-video');
    if (!v || !pState.open) return;
    var dur = pState.dur || ((v.duration && isFinite(v.duration)) ? v.duration : 0);
    if (dur > 0 && pState.dur <= 0) {
      pState.dur = dur;
      if (byId('tv-t-dur')) byId('tv-t-dur').innerHTML = fmtTime(dur);
    }
    if (pState.soundMode === 'direct') {
      var curD = Math.floor(v.currentTime || 0);
      var tgtD = Math.max(0, curD + delta);
      if (dur > 0 && tgtD > dur - 2) tgtD = Math.max(0, dur - 2);
      try { v.currentTime = tgtD; } catch (eD) {}
      if (byId('tv-t-cur')) byId('tv-t-cur').innerHTML = fmtTime(tgtD);
      if (dur > 0 && byId('tv-prog-fill')) {
        byId('tv-prog-fill').style.width = Math.min(100, Math.round((tgtD / dur) * 100)) + '%';
      }
      tvShowHud(true);
      return;
    }
    var cur = (pState.pendingSeek !== null) ? pState.pendingSeek : (pState.remuxBase + Math.floor(v.currentTime || 0));
    var target = Math.max(0, cur + delta);
    if (dur > 0 && target > dur - 2) target = Math.max(0, dur - 2);
    pState.pendingSeek = target;
    if (byId('tv-t-cur')) byId('tv-t-cur').innerHTML = fmtTime(target);
    if (dur > 0 && byId('tv-prog-fill')) {
      byId('tv-prog-fill').style.width = Math.min(100, Math.round((target / dur) * 100)) + '%';
    }
    tvShowHud(true);
    showLoader(true, '⏩ Saltando a ' + fmtTime(target) + '...');
    if (pState.seekTimer) clearTimeout(pState.seekTimer);
    pState.seekTimer = setTimeout(function () {
      var fin = pState.pendingSeek;
      pState.pendingSeek = null;
      if (fin === null) return;
      pState.offset = fin;
      reloadTvVideo('⏳ Cargando en ' + fmtTime(fin) + '...');
    }, 800);
  };

  window.tvSeekByClick = function (ev) {
    var tr = byId('tv-prog-track');
    var v = byId('tv-video');
    var dur = pState.dur || ((v && v.duration && isFinite(v.duration)) ? v.duration : 0);
    if (!tr || dur <= 0) return;
    if (pState.dur <= 0) {
      pState.dur = dur;
      if (byId('tv-t-dur')) byId('tv-t-dur').innerHTML = fmtTime(dur);
    }
    var rect = tr.getBoundingClientRect();
    var pct = (ev.clientX - rect.left) / (rect.width || 1);
    if (pct < 0) pct = 0;
    if (pct > 1) pct = 1;
    var target = Math.floor(pct * dur);
    if (byId('tv-t-cur')) byId('tv-t-cur').innerHTML = fmtTime(target);
    if (byId('tv-prog-fill')) byId('tv-prog-fill').style.width = Math.min(100, Math.round(pct * 100)) + '%';
    tvShowHud(true);
    if (pState.soundMode === 'direct' && v) {
      try { v.currentTime = target; } catch (eC) {}
      return;
    }
    pState.offset = target;
    pState.pendingSeek = null;
    reloadTvVideo('⏳ Saltando a ' + fmtTime(target) + '...');
  };

  var _tvAudBusyUntil = 0;
  window.tvCycleSoundMode = function () {
    var now = new Date().getTime();
    if (now < _tvAudBusyUntil) return;
    _tvAudBusyUntil = now + 1800;
    var order = ['hls', 'ts', 'mp3', 'direct'];
    var idx = order.indexOf(pState.soundMode);
    var nextMode = order[(idx + 1) % order.length];
    pState.soundMode = nextMode;
    try { localStorage.setItem('kop_tv_sound_mode', nextMode); } catch (e) {}
    var v = byId('tv-video');
    if (v) pState.offset = pState.remuxBase + Math.floor(v.currentTime || 0);
    var names = {
      hls: 'HLS TV (.m3u8 nativo Samsung)',
      ts: 'MPEG-TS (Streaming TV)',
      mp3: 'MP4 + MP3',
      direct: 'Directo (Decodificador TV)'
    };
    showToast('🎵 Modo Sonido: ' + names[nextMode], 3500);
    reloadTvVideo('🎵 Cambiando a ' + names[nextMode] + '...');
  };

  window.tvCycleAudio = function () {
    var now = new Date().getTime();
    if (now < _tvAudBusyUntil) return;
    _tvAudBusyUntil = now + 1800;
    function doSwitch() {
      if (!pState.tracks.length || pState.tracks.length < 2) {
        showToast('Solo hay 1 pista de audio en este enlace');
        return;
      }
      var curPos = 0;
      var i;
      for (i = 0; i < pState.tracks.length; i++) {
        if (pState.tracks[i].idx === pState.audioIdx) { curPos = i; break; }
      }
      var nextTr = pState.tracks[(curPos + 1) % pState.tracks.length];
      var v = byId('tv-video');
      if (v) pState.offset = pState.remuxBase + Math.floor(v.currentTime || 0);
      pState.audioIdx = nextTr.idx;
      showToast('🔊 Audio: ' + nextTr.lang);
      reloadTvVideo('🔊 Cambiando a ' + nextTr.lang + '...');
    }
    if (pState.tracks.length >= 2) {
      doSwitch();
      return;
    }
    xhrJson('GET', '/tv_live_state?sid=' + encodeURIComponent(TV_SID), null, function (e, st) {
      if (!e && st && st.tracks && st.tracks.length) {
        pState.tracks = st.tracks;
        updatePlayerBadges();
      }
      doSwitch();
    }, 4000);
  };

  window.tvCycleSub = function () {
    var v = byId('tv-video');
    if (v) pState.offset = pState.remuxBase + Math.floor(v.currentTime || 0);
    if (pState.subMode === 'none') {
      if (pState.mkvSubs.length) {
        pState.subMode = 'mkv';
        pState.subMkvIdx = pState.mkvSubs[0].idx;
        showToast('💬 Subtítulo MKV: ' + pState.mkvSubs[0].label);
        reloadTvVideo('💬 Activando subtítulo MKV...');
      } else if (pState.subExtUrl) {
        pState.subMode = 'ext';
        loadExtSubVtt(pState.subExtUrl);
        updatePlayerBadges();
        showToast('💬 Subtítulo externo activado');
      } else {
        showToast('No hay subtítulos disponibles en este archivo');
      }
      return;
    }
    if (pState.subMode === 'mkv') {
      var curI = -1;
      var i;
      for (i = 0; i < pState.mkvSubs.length; i++) {
        if (pState.mkvSubs[i].idx === pState.subMkvIdx) { curI = i; break; }
      }
      if (curI >= 0 && curI + 1 < pState.mkvSubs.length) {
        pState.subMkvIdx = pState.mkvSubs[curI + 1].idx;
        showToast('💬 Subtítulo MKV: ' + pState.mkvSubs[curI + 1].label);
        reloadTvVideo('💬 Cambiando subtítulo...');
        return;
      }
      if (pState.subExtUrl) {
        pState.subMode = 'ext';
        pState.subMkvIdx = -1;
        loadExtSubVtt(pState.subExtUrl);
        updatePlayerBadges();
        showToast('💬 Subtítulo externo activado');
        return;
      }
      pState.subMode = 'none';
      pState.subMkvIdx = -1;
      pState.subCues = [];
      updatePlayerBadges();
      showToast('💬 Subtítulos desactivados');
      return;
    }
    pState.subMode = 'none';
    pState.subCues = [];
    updatePlayerBadges();
    showToast('💬 Subtítulos desactivados');
  };

  window.tvCycleSubSize = function () {
    pState.subSizeIdx = (pState.subSizeIdx + 1) % 3;
    var box = byId('tv-sub-box');
    var btn = byId('tv-p-subsz');
    var cls = ['tv-sub-box', 'tv-sub-box sz-lg', 'tv-sub-box sz-xl'][pState.subSizeIdx];
    var lbl = ['🔤 M', '🔤 G', '🔤 XL'][pState.subSizeIdx];
    if (box) box.className = cls;
    if (btn) btn.innerHTML = lbl;
    showToast('Tamaño de subtítulos: ' + lbl);
  };

  window.tvToggleVtrans = function () {
    var v = byId('tv-video');
    if (v) pState.offset = pState.remuxBase + Math.floor(v.currentTime || 0);
    pState.vtrans = !pState.vtrans;
    showToast(pState.vtrans ? '🔧 Activando modo H.264 compatible Samsung TV...' : '⚡ Cambiando a copia directa de video...');
    reloadTvVideo(pState.vtrans ? '🔧 Convirtiendo video a H.264...' : '⚡ Cargando video directo...');
  };

  window.tvToggleFull = function () {
    var ov = byId('tv-player-ov');
    if (!ov) return;
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      if (document.exitFullscreen) document.exitFullscreen();
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
    } else {
      if (ov.requestFullscreen) ov.requestFullscreen();
      else if (ov.webkitRequestFullscreen) ov.webkitRequestFullscreen();
    }
  };

  window.tvStopPlayer = function (ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    saveTvPlaybackProgress(true);
    pState.open = false;
    pState.wantPlay = false;
    pState.loadSeq++;
    pState._lastSubTxt = null;
    if (pState.seekTimer) { clearTimeout(pState.seekTimer); pState.seekTimer = null; }
    if (pState.stallTimer) { clearTimeout(pState.stallTimer); pState.stallTimer = null; }
    if (subPollTimer) { clearInterval(subPollTimer); subPollTimer = null; }
    destroyHls();
    /* Hide player immediately so UI stays responsive on Tizen 4.0 */
    var st = dom.subText || byId('tv-sub-text');
    if (st) st.style.display = 'none';
    showLoader(false);
    var ov = byId('tv-player-ov');
    if (ov) ov.style.display = 'none';
    setMainLayerVisible(true);
    var detOv = byId('tv-detail-ov');
    var prevOv = byId('tv-preview-ov');
    if ((!detOv || detOv.style.display !== 'block') && (!prevOv || prevOv.style.display !== 'block')) {
      setBodyScrollLock(false);
    }
    try {
      if (document.fullscreenElement || document.webkitFullscreenElement) {
        if (document.exitFullscreen) document.exitFullscreen();
        else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      }
    } catch (eFs) {}
    var v = dom.v || byId('tv-video');
    if (v) { try { v.pause(); } catch (eV) {} }
    /* Kill FFmpeg on server FIRST, then clear src after socket closes (avoids Tizen v.load() freeze) */
    xhrJson('POST', '/tv_stop?sid=' + encodeURIComponent(TV_SID), {}, function () {
      setTimeout(function () {
        if (pState.open) return;
        if (v) {
          try { v.removeAttribute('src'); } catch (e1) {}
        }
      }, 150);
    }, 2500);
    xhrJson('POST', '/api/tv/report', { state: 'idle', title: '', pos: 0, dur: 0 }, function () {}, 2500);
  };

  /* Bind video events once */
  function bindVideo() {
    var v = dom.v || byId('tv-video');
    if (!v) return;
    function ensureAutoResume() {
      if (pState.open && pState.wantPlay && v.paused) {
        try {
          var pr = v.play();
          if (pr && pr.catch) pr.catch(function () {});
        } catch (e) {}
      }
    }
    v.addEventListener('loadedmetadata', function () {
      if (pState.soundMode === 'direct') {
        if (v.duration && isFinite(v.duration) && v.duration > 0) {
          pState.dur = v.duration;
          if (dom.tDur) dom.tDur.textContent = fmtTime(pState.dur);
        }
        if (pState.offset > 2) {
          try { v.currentTime = pState.offset; } catch (e) {}
        }
      }
      ensureAutoResume();
    });
    v.addEventListener('loadeddata', ensureAutoResume);
    v.addEventListener('canplay', ensureAutoResume);
    v.addEventListener('playing', function () {
      if (pState.stallTimer) { clearTimeout(pState.stallTimer); pState.stallTimer = null; }
      pState.seekRetried = false;
      showLoader(false);
      if (dom.pPlay) dom.pPlay.innerHTML = '⏸ Pausa';
      tvShowHud(true);
      var mySeq = pState.loadSeq;
      /* Sync exact keyframe remux_ss for frame-accurate subtitles (MKV & external) */
      setTimeout(function () {
        if (!pState.open || mySeq !== pState.loadSeq) return;
        xhrJson('GET', '/tv_live_state?sid=' + encodeURIComponent(TV_SID), null, function (e, st) {
          if (!e && st && typeof st.remux_ss === 'number' && st.remux_ss >= 0 && pState.soundMode !== 'direct') {
            pState.remuxBase = st.remux_ss;
          }
          if (!e && st && st.duration && st.duration > 0 && pState.dur <= 0) {
            pState.dur = st.duration;
            if (dom.tDur) dom.tDur.textContent = fmtTime(pState.dur);
          }
        });
      }, 700);
      /* Black-screen watchdog for Tizen M56 when HEVC plays audio without video */
      if (!pState.vtrans && pState.soundMode !== 'direct') {
        setTimeout(function () {
          if (!pState.open || mySeq !== pState.loadSeq || pState.vtrans) return;
          if (!v.paused && (v.currentTime || 0) > 1.2 && (!v.videoWidth || v.videoWidth === 0)) {
            pState.offset = pState.remuxBase + Math.floor(v.currentTime || 0);
            pState.vtrans = true;
            showToast('🔧 Video sin imagen (HEVC) — cambiando a H.264 TV...');
            reloadTvVideo('🔧 Convirtiendo video a H.264 para Samsung TV...');
          }
        }, 2400);
      }
    });
    v.addEventListener('pause', function () {
      if (dom.pPlay) dom.pPlay.innerHTML = '▶ Play';
      if (pState.open) saveTvPlaybackProgress(true);
      if (!pState.wantPlay) tvShowHud(false);
    });
    v.addEventListener('waiting', function () {
      if (pState.open) showLoader(true, '⏳ Cargando...');
    });
    v.addEventListener('timeupdate', function () {
      if (!pState.open) return;
      var realSec = pState.remuxBase + (v.currentTime || 0);
      if (pState.pendingSeek === null) {
        var secInt = Math.floor(realSec);
        if (secInt !== pState._lastSecInt) {
          pState._lastSecInt = secInt;
          if (dom.tCur) dom.tCur.textContent = fmtTime(secInt);
          if (pState.dur > 0 && dom.progFill) {
            var pct = Math.min(100, (secInt / pState.dur) * 100);
            if (Math.abs(pct - pState._lastProgPct) >= 0.2) {
              pState._lastProgPct = pct;
              dom.progFill.style.width = pct.toFixed(1) + '%';
            }
          }
          saveTvPlaybackProgress(false);
        }
      }
      renderActiveSub(realSec);
    });
    v.addEventListener('error', function () {
      if (!pState.open) return;
      if (pState.soundMode === 'hls') {
        pState.soundMode = 'ts';
        showToast('🎵 Cambiando a MPEG-TS...');
        reloadTvVideo('🎵 Cargando en formato MPEG-TS...');
      } else if (pState.soundMode === 'ts') {
        pState.soundMode = 'mp3';
        showToast('🎵 Cambiando a MP4 + MP3...');
        reloadTvVideo('🎵 Cargando en formato MP4 + MP3...');
      } else if (!pState.vtrans) {
        pState.vtrans = true;
        showToast('🔧 Reintentando con video H.264 compatible...');
        reloadTvVideo('🔧 Convirtiendo video a H.264 para Samsung TV...');
      } else {
        showLoader(true, '⚠️ No se pudo reproducir este enlace. Prueba otro.');
      }
    });
  }

  /* ===== Adaptive Visibility-Aware Poll for Mobile Cast & Remote Commands ===== */
  var fastRemoteUntil = 0;
  function getNextPollDelay() {
    if (document.hidden) return 8000;
    var now = new Date().getTime();
    if (now < fastRemoteUntil) return 1500;
    if (pState.open) return 4000;
    return 2200;
  }

  function scheduleCastPoll() {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(function () {
      if (document.hidden) {
        scheduleCastPoll();
        return;
      }
      xhrJson('GET', '/api/tv/poll', null, function (e2, d2) {
        if (!e2 && d2 && d2.ok) {
          if (d2.seq && d2.seq > castSeq && d2.cast && d2.cast.url) {
            castSeq = d2.seq;
            fastRemoteUntil = new Date().getTime() + 20000;
            var pill = byId('tv-cast-pill');
            if (pill) {
              pill.className = 'tv-cast-status is-casting';
              pill.innerHTML = '📺 Recibiendo: ' + escHtml((d2.cast.title || '').slice(0, 22));
              setTimeout(function () {
                pill.className = 'tv-cast-status';
                pill.innerHTML = '🟢 Listo · Cast';
              }, 4500);
            }
            showToast('📲 Recibido desde tu celular: ' + (d2.cast.title || 'Video'), 3200);
            openTvPlayer(d2.cast);
          }
          if (d2.cmd_seq && d2.cmd_seq > cmdSeq && d2.cmd) {
            cmdSeq = d2.cmd_seq;
            fastRemoteUntil = new Date().getTime() + 20000;
            var act = d2.cmd.action;
            if (act === 'toggle') tvTogglePlay();
            else if (act === 'pause') { var vp = dom.v || byId('tv-video'); if (vp) vp.pause(); }
            else if (act === 'play') { var vpl = dom.v || byId('tv-video'); if (vpl) try { vpl.play(); } catch (ex) {} }
            else if (act === 'seek') tvSeek(parseInt(d2.cmd.value || 0, 10));
            else if (act === 'stop') tvStopPlayer();
          }
        }
        scheduleCastPoll();
      }, 6000);
    }, getNextPollDelay());
  }

  function startCastPoll() {
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) scheduleCastPoll();
    });
    xhrJson('GET', '/api/tv/poll', null, function (err, d) {
      if (!err && d && d.ok) {
        castSeq = d.seq || 0;
        cmdSeq = d.cmd_seq || 0;
        if (d.tv_url && byId('tv-lan-url')) byId('tv-lan-url').innerHTML = escHtml(d.tv_url);
        /* Auto-play if user sent a video from phone within the last 120s before opening /tv */
        if (d.cast && d.cast.url && d.server_now && d.cast.ts && (d.server_now - d.cast.ts) < 120) {
          showToast('📲 Reproduciendo lo enviado desde tu celular: ' + (d.cast.title || 'Video'), 3500);
          openTvPlayer(d.cast);
        }
      }
      scheduleCastPoll();
    });

    reportTimer = setInterval(function () {
      if (!pState.open) return;
      var v = dom.v || byId('tv-video');
      var realPos = v ? Math.floor(pState.remuxBase + (v.currentTime || 0)) : 0;
      xhrJson('POST', '/api/tv/report', {
        state: (v && !v.paused) ? 'playing' : 'paused',
        title: pState.title,
        pos: realPos,
        dur: Math.floor(pState.dur || 0),
        vcodec: pState.vcodec,
        vtrans: pState.vtrans
      }, function () {});
    }, 5000);
  }

  /* ===== 2D Spatial D-Pad Remote Navigation (ES5 / Chromium M56) ===== */
  function getActiveFocusRoot() {
    var detOv = byId('tv-detail-ov');
    if (detOv && detOv.style.display === 'block') return detOv;
    var prevOv = byId('tv-preview-ov');
    if (prevOv && prevOv.style.display === 'block') return prevOv;
    return document.body;
  }

  function getVisibleFocusables(root) {
    var all = root.querySelectorAll('.tv-focusable');
    var out = [];
    var i;
    for (i = 0; i < all.length; i++) {
      var el = all[i];
      if (el.disabled) continue;
      if (root === document.body) {
        var p = el.parentNode;
        var inOverlay = false;
        while (p && p !== document.body) {
          if (p.id === 'tv-preview-ov' || p.id === 'tv-detail-ov' || p.id === 'tv-player-ov') {
            inOverlay = true;
            break;
          }
          p = p.parentNode;
        }
        if (inOverlay) continue;
      }
      if (el.offsetWidth <= 0 || el.offsetHeight <= 0) continue;
      out.push(el);
    }
    return out;
  }

  function tvMoveFocus(dir) {
    var root = getActiveFocusRoot();
    var list = getVisibleFocusables(root);
    if (!list.length) return;
    var cur = document.activeElement;
    var curIdx = -1;
    var i;
    for (i = 0; i < list.length; i++) {
      if (list[i] === cur) { curIdx = i; break; }
    }
    if (curIdx === -1) {
      var firstTarget = (root === document.body) ? (byId('tv-grid') && byId('tv-grid').querySelector('.tv-card') || list[0]) : list[0];
      if (firstTarget) firstTarget.focus();
      return;
    }

    var cr = cur.getBoundingClientRect();
    var cx = cr.left + cr.width * 0.5;
    var cy = cr.top + cr.height * 0.5;
    var best = null;
    var bestScore = 1e12;

    for (i = 0; i < list.length; i++) {
      if (i === curIdx) continue;
      var cand = list[i];
      var r = cand.getBoundingClientRect();
      var tx = r.left + r.width * 0.5;
      var ty = r.top + r.height * 0.5;
      var dx = tx - cx;
      var dy = ty - cy;
      var primary = 0;
      var perp = 0;

      if (dir === 'right') {
        if (dx <= 6) continue;
        if (r.bottom < cr.top - 10 || r.top > cr.bottom + 10) continue;
        primary = dx;
        perp = Math.abs(dy);
      } else if (dir === 'left') {
        if (dx >= -6) continue;
        if (r.bottom < cr.top - 10 || r.top > cr.bottom + 10) continue;
        primary = -dx;
        perp = Math.abs(dy);
      } else if (dir === 'down') {
        if (dy <= 6) continue;
        primary = dy;
        perp = Math.abs(dx);
      } else if (dir === 'up') {
        if (dy >= -6) continue;
        primary = -dy;
        perp = Math.abs(dx);
      }

      var score = primary + perp * 2.6;
      if (score < bestScore) {
        bestScore = score;
        best = cand;
      }
    }

    /* Wrap left/right smoothly to next/prev grid card if at row edge */
    if (!best && (dir === 'right' || dir === 'left')) {
      var nextI = dir === 'right' ? (curIdx + 1) : (curIdx - 1);
      if (nextI >= 0 && nextI < list.length) best = list[nextI];
    }
    if (best) {
      best.focus();
    }
  }

  /* ===== Samsung TV Remote Key Handling ===== */
  document.addEventListener('keydown', function (ev) {
    var k = ev.keyCode || ev.which;
    if (pState.open) {
      if (k === 13 || k === 32 || k === 415 || k === 19 || k === 10252) {
        if (!document.activeElement || document.activeElement.tagName !== 'BUTTON') {
          ev.preventDefault();
          tvTogglePlay();
        }
      } else if (k === 37 || k === 412) {
        ev.preventDefault();
        tvSeek(-15);
      } else if (k === 39 || k === 417) {
        ev.preventDefault();
        tvSeek(15);
      } else if (k === 38 || k === 40) {
        tvShowHud(true);
      } else if (k === 10009 || k === 27 || k === 413) {
        ev.preventDefault();
        tvStopPlayer();
      }
      return;
    }

    var detOv = byId('tv-detail-ov');
    var prevOv = byId('tv-preview-ov');
    if (k === 10009 || k === 27) {
      if (detOv && detOv.style.display === 'block') {
        ev.preventDefault();
        tvCloseDetail();
        return;
      }
      if (prevOv && prevOv.style.display === 'block') {
        ev.preventDefault();
        tvClosePreview();
        return;
      }
    }

    var actTag = document.activeElement ? document.activeElement.tagName : '';
    if (actTag === 'INPUT' && (k === 37 || k === 39)) return;
    if (k === 37) { ev.preventDefault(); tvMoveFocus('left'); }
    else if (k === 38) { ev.preventDefault(); tvMoveFocus('up'); }
    else if (k === 39) { ev.preventDefault(); tvMoveFocus('right'); }
    else if (k === 40) { ev.preventDefault(); tvMoveFocus('down'); }
  });

  initDomRefs();
  bindVideo();
  initSmoothTvScroll();
  startCastPoll();
  tvSelectTab('home');
})();
</script>
</body>
</html>
""".replace("__TV_URL__", tv_url)
    return html, 200, {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, threaded=True)
