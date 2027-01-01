import concurrent.futures
import datetime
import gzip
import json
import logging
import os
import re
import time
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
    delete_history,
    delete_watchlist,
    export_user_data,
    get_history,
    get_playback_session,
    get_watched_episodes,
    get_watchlist,
    import_user_data,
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


def _sort_direct_items(items):
    def _k(item):
        try:
            rank = int(item.get("addon_rank", 950))
        except Exception:
            rank = 950
        prio = item.get("priority", 4)
        try:
            seeds = -int(str(item.get("seeds", 0)).replace(",", "").strip())
        except Exception:
            seeds = 0
        return (rank, prio, seeds)
    items.sort(key=_k)
    return items


def _sort_dmm_items(items):
    def _k(x):
        try:
            rank = int(x.get("addon_rank", 950))
        except Exception:
            rank = 950
        return (rank, 0 if x.get("instant_rd") else 1, x.get("priority", 4))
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


@app.route("/api/kop/history", methods=["GET", "POST", "DELETE"])
def api_kop_history():
    if request.method == "GET":
        return jsonify({"ok": True, "items": get_history()})
    if request.method == "DELETE":
        key = request.args.get("key", "").strip()
        if key:
            delete_history(key)
        return jsonify({"ok": True})
    payload = request.get_json(silent=True) or {}
    saved = upsert_history(payload)
    return jsonify({"ok": bool(saved), "item": saved})


@app.route("/api/kop/playback", methods=["GET", "POST"])
def api_kop_playback():
    if request.method == "GET":
        key = request.args.get("key", "").strip()
        q = request.args.get("q", "").strip()
        t = request.args.get("title", "").strip()
        item = get_playback_session(item_key=key, query=q, title=t)
        return jsonify({"ok": True, "item": item})
    payload = request.get_json(silent=True) or {}
    saved = upsert_playback_session(payload)
    return jsonify({"ok": bool(saved), "item": saved})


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
    mirrors = MIRROR_BENCH.snapshot()
    mirrors["dontorrent"] = get_active_dontorrent() or "-"
    return jsonify({
        "ok": True,
        "version": "v42",
        "sources": SOURCE_DIAG.snapshot(),
        "mirrors": mirrors,
        "keys": engines,
        "engines": engines,
        "custom_addons_count": len(get_enabled_custom_addons()),
        "caches": {
            "ffmpeg_sessions": len(TV_SESSIONS),
            "probe_cache": len(PROBE_LRU_CACHE),
        },
    })


@app.route('/api/kop/discover')
def api_kop_discover():
    content_type = request.args.get('type', 'movie').strip()
    catalog = request.args.get('catalog', 'popular').strip()
    genre_id = request.args.get('genre', '').strip()
    provider_id = request.args.get('provider', '').strip()
    year_from = request.args.get('year_from', '').strip()
    year_to = request.args.get('year_to', '').strip()
    min_rating = request.args.get('min_rating', '').strip()
    sort_override = request.args.get('sort', '').strip()
    person_q = request.args.get('person', '').strip()

    today = datetime.date.today()
    today_iso = today.isoformat()
    recent_90d = (today - datetime.timedelta(days=90)).isoformat()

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
        if person_id:
            extra_params.append(f"with_people={urllib.parse.quote(person_id)}")

    # Optional year range & minimum rating filters
    date_field = "primary_release_date" if tmdb_type == "movie" else "first_air_date"
    if year_from.isdigit() and len(year_from) == 4:
        extra_params.append(f"{date_field}.gte={year_from}-01-01")
    if year_to.isdigit() and len(year_to) == 4:
        extra_params.append(f"{date_field}.lte={year_to}-12-31")
    if min_rating:
        try:
            mr = float(min_rating)
            if 0 < mr <= 10:
                extra_params.append(f"vote_average.gte={mr:.1f}")
                extra_params.append("vote_count.gte=40")
        except Exception:
            pass

    if sort_override == 'year_desc':
        extra_params.append(f"sort_by={date_field}.desc&vote_count.gte=15")
    elif sort_override == 'year_asc':
        extra_params.append(f"sort_by={date_field}.asc&vote_count.gte=30")
    elif sort_override == 'rating_desc':
        extra_params.append('sort_by=vote_average.desc&vote_count.gte=120')
    elif catalog == 'top_rated':
        extra_params.append('sort_by=vote_average.desc&vote_count.gte=300')
    elif catalog == 'now_playing':
        if tmdb_type == 'movie':
            extra_params.append(f'with_release_type=2|3&primary_release_date.gte={recent_90d}&primary_release_date.lte={today_iso}&sort_by=popularity.desc')
        else:
            extra_params.append(f'air_date.gte={recent_90d}&air_date.lte={today_iso}&sort_by=popularity.desc')
    elif catalog == 'new':
        if tmdb_type == 'movie':
            extra_params.append(f'primary_release_date.lte={today_iso}&sort_by=primary_release_date.desc&vote_count.gte=15')
        else:
            extra_params.append(f'first_air_date.lte={today_iso}&sort_by=first_air_date.desc&vote_count.gte=15')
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
            extra_params.append(f'primary_release_date.gte={today_iso}&sort_by=popularity.desc')
        else:
            extra_params.append(f'air_date.gte={today_iso}&sort_by=popularity.desc')
    elif catalog == 'trending_day':
        extra_params.append('sort_by=popularity.desc')
    else:
        extra_params.append('sort_by=popularity.desc')

    page_str = request.args.get('page', '1').strip()
    try:
        page_num = max(1, min(100, int(page_str)))
    except Exception:
        page_num = 1

    cache_key = f"kop_disc_{tmdb_type}_{catalog}_{genre_id}_{provider_id}_{content_type}_{year_from}_{year_to}_{min_rating}_{sort_override}_{person_id}_p{page_num}"
    cached = kop_cache_get(cache_key)
    if cached and cached.get('results') and not cached.get('is_backup'):
        return jsonify(cached)

    url = f"https://api.themoviedb.org/3/discover/{tmdb_type}?api_key={TMDB_API_KEY}&language=es-MX&page={page_num}&include_adult=false"
    if extra_params:
        url += "&" + "&".join(extra_params)

    items = []
    total_pages = 1
    tmdb_ok = False
    t0 = time.time()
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
            tmdb_ok = bool(items)
            SOURCE_DIAG.record("TMDB Discover", tmdb_ok, (time.time() - t0) * 1000, len(items))
        else:
            SOURCE_DIAG.record("TMDB Discover", False, (time.time() - t0) * 1000, 0, f"HTTP {r.status_code}")
    except Exception as e:
        SOURCE_DIAG.record("TMDB Discover", False, (time.time() - t0) * 1000, 0, str(e))
        print(f"[Kop Discover Error] {e}")

    used_backup = False
    if not items and page_num == 1 and not person_q and not year_from and not year_to and not min_rating:
        used_backup = True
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
        'total_pages': total_pages,
        'is_backup': used_backup,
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

def _jarvis_tmdb_context(q_str):
    q_clean = re.sub(r"\bs\d+e\d+\b", "", q_str or "", flags=re.I).strip() or (q_str or "Película")
    ck = f"jarvis_ctx_{q_clean.lower()}"
    cached_ctx = kop_cache_get(ck, max_age_seconds=1800)
    if cached_ctx and isinstance(cached_ctx, dict) and cached_ctx.get("_from_tmdb"):
        return cached_ctx

    ctx = {
        "title": q_str, "orig": q_str, "year": str(datetime.date.today().year), "duration": "Por confirmar (aprox. 2h 15m)",
        "director": "No disponible", "cast": "Reparto en actualización", "overview": "",
        "genres": "", "rating": "8.0", "curiosity": "", "similar": [], "saga": [], "_from_tmdb": False
    }
    try:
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

        if mtype == "movie":
            rt = d.get("runtime") or 0
            ctx["duration"] = f"{rt // 60}h {rt % 60}m ({rt} min)" if rt > 0 else "En cartelera / Por confirmar"
        else:
            ns, ne = d.get("number_of_seasons", 1), d.get("number_of_episodes", 1)
            ert = (d.get("episode_run_time") or [45])[0]
            ctx["duration"] = f"{ns} Temp · {ne} Eps (~{ert} min/ep)"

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

        bud, rev = d.get("budget") or 0, d.get("revenue") or 0
        tag = d.get("tagline") or ""
        parts_cur = [f"Título original: '{ctx['orig']}' ({ctx['year']})."]
        if tag: parts_cur.append(f"Lema oficial: «{tag}».")
        if bud > 0: parts_cur.append(f"Presupuesto estimado: ${bud/1e6:.0f}M USD.")
        if rev > 0: parts_cur.append(f"Recaudación mundial: ${rev/1e6:.0f}M USD.")
        if ctx["genres"]: parts_cur.append(f"Géneros: {ctx['genres']} · Valoración TMDB: ⭐ {ctx['rating']}/10.")
        ctx["curiosity"] = " ".join(parts_cur)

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

        col = d.get("belongs_to_collection")
        if col and col.get("id"):
            cr_col = SESSION.get(f"https://api.themoviedb.org/3/collection/{col['id']}?api_key={TMDB_API_KEY}&language=es-MX", headers=HEADERS, timeout=3.5)
            if cr_col.status_code == 200:
                pts = cr_col.json().get("parts", [])
                pts.sort(key=lambda x: x.get("release_date") or "9999")
                ctx["saga"] = [f"{p.get('title')} ({(p.get('release_date') or '')[:4]})" for p in pts if p.get("title")]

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
        msg = d.get('question') or d.get('message') or d.get('prompt') or d.get('text') or q
        if isinstance(msg, list):
            msg = str(msg[-1])
        history = d.get('history') if isinstance(d.get('history'), list) else []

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

    for kind, f in entry.get("futures", []):
        if f.done():
            try:
                res = f.result() or []
            except Exception:
                res = []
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
            still_running.append((kind, f))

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

    cache_key = f"{q.lower().strip()}|{req_type}|{req_id}|{picked}"
    now = time.time()

    with pending_searches_lock:
        expired_keys = [k for k, v in PENDING_SEARCHES.items() if now - v.get("start_time", now) > 90]
        for k in expired_keys:
            PENDING_SEARCHES.pop(k, None)

    cached = None
    with SEARCH_CACHE_LOCK:
        c_mem = SEARCH_CACHE.get(cache_key)
        if c_mem and (now - c_mem.get("time", 0) < 300):
            cached = c_mem
    if cached is None:
        c_disk = disk_cache_get("search", cache_key, max_age=300)
        if c_disk:
            cached = c_disk
            with SEARCH_CACHE_LOCK:
                SEARCH_CACHE[cache_key] = c_disk

    if cached:
        c_meta = cached.get("meta") or {}
        if not req_id and c_meta.get("tmdb_id"):
            season_num, episode_num, next_ep_url, next_ep_label, prev_ep_url, prev_ep_label = _compute_next_episode(
                q, c_meta.get("media_type", req_type), str(c_meta.get("tmdb_id"))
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
    meta = get_movie_metadata(q, req_type, req_id)
    if is_picked and meta.get("media_type") == "person" and meta.get("person_id"):
        return {"redirect_url": f"/actor/{meta['person_id']}"}

    if meta.get("found"):
        target_es = meta.get("title_latino") or q
        orig = meta.get("title_orig") or ""
        target_en = orig if re.search(r"[a-zA-Z]", orig) else target_es
        sub_query = target_en
        if not req_id and meta.get("tmdb_id"):
            season_num, episode_num, next_ep_url, next_ep_label, prev_ep_url, prev_ep_label = _compute_next_episode(
                q, meta.get("media_type", req_type), str(meta.get("tmdb_id"))
            )

    imdb_id = meta.get("imdb_id", "")
    media_type = meta.get("media_type", "movie")
    ep_match = re.search(r"s(\d+)e(\d+)", q, re.I)
    s_num = int(ep_match.group(1)) if ep_match else None
    e_num = int(ep_match.group(2)) if ep_match else None

    # ZERO DUPLICATE SCRAPER CALLS: each enabled source runs ONCE with live diagnostics!
    enabled_custom = get_enabled_custom_addons()
    custom_norm_urls = {scrapers.normalize_stremio_addon_url(c.get("base_url", "")).lower() for c in enabled_custom}
    has_custom_latadd = any("latinobrid" in u or "lat-add" in u for u in custom_norm_urls)
    has_custom_latam = any("addonlatam" in u for u in custom_norm_urls)

    tagged_futures = []
    if is_builtin_addon_enabled("builtin:torrentio_rd"):
        tagged_futures.append(("dmm", GLOBAL_EXECUTOR.submit(
            _timed_source, "DMM / Debrid", search_debrid_media_manager, imdb_id, target_es, media_type, s_num, e_num, meta.get("tmdb_id", ""), False
        )))
    if is_builtin_addon_enabled("builtin:torrentio"):
        tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "Torrentio", search_torrentio, imdb_id, media_type, s_num, e_num)))
    if is_builtin_addon_enabled("builtin:cinecalidad"):
        tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "Cinecalidad", search_cinecalidad, target_es)))
    if is_builtin_addon_enabled("builtin:nyaa"):
        tagged_futures.append(("nyaa", GLOBAL_EXECUTOR.submit(_timed_source, "Nyaa.si", search_nyaa, q, target_en, "EXACT" if not is_picked else "", meta=meta)))

    if not is_picked:
        fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, q, media_type, s_num, e_num)
        if is_builtin_addon_enabled("builtin:tpb"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "ThePirateBay", search_thepiratebay, q, "all")))
        if is_builtin_addon_enabled("builtin:yts"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "YTS", search_yts, q, "")))
    elif media_type == "tv":
        fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, target_en, "tv", s_num, e_num)
        ep_q = f"{target_en} S{s_num:02d}E{e_num:02d}" if (s_num and e_num) else target_en
        if is_builtin_addon_enabled("builtin:tpb"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "ThePirateBay", search_thepiratebay, ep_q, "tv")))
    else:
        fut_subs = GLOBAL_EXECUTOR.submit(fetch_yts_subtitles, imdb_id, target_en)
        if is_builtin_addon_enabled("builtin:tpb"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "ThePirateBay", search_thepiratebay, target_en, "movie")))
        if is_builtin_addon_enabled("builtin:yts"):
            tagged_futures.append(("direct", GLOBAL_EXECUTOR.submit(_timed_source, "YTS", search_yts, target_en, imdb_id)))

    if not has_custom_latadd and is_builtin_addon_enabled("builtin:latinobrid"):
        tagged_futures.append(("latam_shared", GLOBAL_EXECUTOR.submit(search_lat_add, imdb_id, target_es, media_type, s_num, e_num, meta.get("tmdb_id", ""))))
    if not has_custom_latam and is_builtin_addon_enabled("builtin:addon_latam"):
        tagged_futures.append(("latam_shared", GLOBAL_EXECUTOR.submit(search_addon_latam, imdb_id, target_es, media_type, s_num, e_num, meta.get("tmdb_id", ""))))

    for c_addon in enabled_custom:
        fut_ca = GLOBAL_EXECUTOR.submit(
            search_custom_stremio_addon,
            c_addon,
            imdb_id,
            target_es,
            media_type,
            s_num,
            e_num,
            meta.get("tmdb_id", ""),
        )
        c_u = (c_addon.get("base_url") or "").lower()
        kind_ca = "latam_shared" if any(k in c_u for k in ("addonlatam", "latinobrid", "lat-add")) else "direct"
        tagged_futures.append((kind_ca, fut_ca))

    all_futs = [f for _, f in tagged_futures] + [fut_subs]
    concurrent.futures.wait(all_futs, timeout=1.2)

    try:
        subtitles = fut_subs.result(timeout=0.3) or [] if fut_subs.done() else []
    except Exception:
        subtitles = []

    still_pending = []
    for kind, f in tagged_futures:
        if f.done():
            try:
                res = f.result() or []
            except Exception:
                res = []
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
            still_pending.append((kind, f))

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
const KOP_CACHE = 'kop-static-v42';
const KOP_ASSETS = [
  '/static/kop.css?v=42',
  '/static/kop.js?v=42',
  '/kop_series.css?v=42',
  '/kop_series.js?v=42',
  '/kop_player_pro.js?v=42',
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


@app.route("/tv_stop", methods=["GET", "POST"])
def tv_stop():
    from rd_stream import _get_tv_session, _req_sid, _kill_proc
    sess = _get_tv_session(_req_sid())
    with sess["lock"]:
        for k in ("ff_proc", "aud_proc", "dir_sub_proc"):
            _kill_proc(sess.get(k))
            sess[k] = None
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
                const tUrl = `/?q=${encodeURIComponent(fullQ)}&type=tv${tid ? ('&tmdb_id=' + tid) : ''}`;
                const apiUrl = `/api/search?q=${encodeURIComponent(fullQ)}&type=tv${tid ? ('&tmdb_id=' + tid) : ''}`;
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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, threaded=True)
