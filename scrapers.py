import base64
import concurrent.futures
import functools
import hashlib
import io
import json
import os
import re
import threading
import time
import urllib.parse
import zipfile

from bs4 import BeautifulSoup
import requests

import config as _cfg
from config import (
    BASE_DIR,
    BLOCKED_HASHES,
    DMCA_EXECUTOR,
    GLOBAL_EXECUTOR,
    GROQ_API_KEY,
    GROQ_MODEL,
    HEADERS,
    LATAM_ADDONS_CACHE_LOCK,
    MIRROR_BENCH,
    REAL_DEBRID_API_KEY,
    SAFE_HASHES,
    SESSION,
    SOURCE_DIAG,
    STREMIO_HDRS,
    TMDB_API_KEY,
    TRACKERS,
    blob_cache_get,
    blob_cache_set,
    cache_lock,
    disk_cache_get,
    disk_cache_set,
    extract_infohash,
    kop_cache_get,
    kop_cache_set,
    rd_call_lock,
    sanitize_magnet,
    save_cache,
    scraper,
)


def is_hash_or_magnet_infringing(hash_val="", magnet="", save=True):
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
        elapsed = now - _cfg.last_rd_call_time
        if elapsed < 0.35:
            time.sleep(0.35 - elapsed)
        _cfg.last_rd_call_time = time.time()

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

_CODEC_AV1_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])av1(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_CODEC_HEVC_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(hevc|x265|h\.?265)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_CODEC_H264_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(x264|h\.?264|avc)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_DV_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(dv|dovi)(?:$|[\s\.\-_\[\]\(\)/\|,:])|dolby[\s\.\-_]*vision", re.I)
_TAG_HDR10P_RE = re.compile(r"hdr10\+|hdr10plus", re.I)
_TAG_HDR10_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])hdr10(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_HDR_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(hdr|hlg)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_REMUX_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])remux(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_BLURAY_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(blu[\s\.\-_]?ray|bdrip|brrip|bdremux)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_WEBDL_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(web[\s\.\-_]?dl|webdl)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_WEBRIP_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(web[\s\.\-_]?rip|webrip)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)
_TAG_10BIT_RE = re.compile(r"(?:^|[\s\.\-_\[\]\(\)/\|,:])(10[\s\.\-_]?bit|hi10p?)(?:$|[\s\.\-_\[\]\(\)/\|,:])", re.I)


def _detect_codec(title=""):
    t = str(title or "")
    if _CODEC_AV1_RE.search(t):
        return "av1"
    if _CODEC_HEVC_RE.search(t):
        return "hevc"
    if _CODEC_H264_RE.search(t):
        return "h264"
    return ""


def _detect_video_tags(title=""):
    t = str(title or "")
    hdr = ""
    if _TAG_DV_RE.search(t):
        hdr = "DV"
    elif _TAG_HDR10P_RE.search(t):
        hdr = "HDR10+"
    elif _TAG_HDR10_RE.search(t):
        hdr = "HDR10"
    elif _TAG_HDR_RE.search(t):
        hdr = "HDR"

    src = ""
    if _TAG_REMUX_RE.search(t):
        src = "Remux"
    elif _TAG_BLURAY_RE.search(t):
        src = "BluRay"
    elif _TAG_WEBDL_RE.search(t):
        src = "WEB-DL"
    elif _TAG_WEBRIP_RE.search(t):
        src = "WEBRip"

    bit = "10-bit" if _TAG_10BIT_RE.search(t) else ""
    return hdr, src, bit


def _parse_seeds_int(val):
    try:
        s = str(val or '0').replace(',', '').strip()
        if any(k in s.lower() for k in ("instant", "caché", "cache", "en línea", "en linea")):
            return 9999
        m = re.search(r'\d+', s)
        return int(m.group(0)) if m else 0
    except Exception:
        return 0


def filter_clean_results(items, max_to_check=15):
    if not items:
        return []
    clean_items = []
    for raw in items:
        it = dict(raw)
        h = (it.get("hash") or "").lower().strip()
        mag = it.get("magnet") or it.get("detail_url") or ""
        if not h and mag:
            h = extract_infohash(mag)
        if h:
            it["hash"] = h
        with cache_lock:
            known_blocked = bool(h and h in BLOCKED_HASHES)
        if known_blocked:
            continue
        is_4k = _is_excluded_4k_3d(it.get("title", ""), it.get("quality", ""))
        it["is_4k_hdr"] = bool(is_4k)
        it["size_mb"] = round(_parse_size_mb(it.get("size", "")), 1)
        it["seeds_int"] = 9999 if it.get("instant_rd") else _parse_seeds_int(it.get("seeds", 0))
        it["codec"] = it.get("codec") or _detect_codec(it.get("title", ""))
        hdr_t, src_t, bit_t = _detect_video_tags(it.get("title", ""))
        it["hdr_tag"] = it.get("hdr_tag") or hdr_t
        it["source_tag"] = it.get("source_tag") or src_t
        it["bit_tag"] = it.get("bit_tag") or bit_t
        clean_items.append(it)
    return clean_items


def deduplicate_by_infohash(items):
    """Unify duplicate torrents sharing the same 40-char infoHash, merging badges & sources."""
    merged = []
    by_hash = {}
    by_url = set()
    for raw in items:
        it = dict(raw)
        h = (it.get("hash") or "").lower().strip()
        if not h:
            h = extract_infohash(it.get("magnet") or it.get("detail_url") or "")
        if h:
            it["hash"] = h
        if "is_4k_hdr" not in it:
            it["is_4k_hdr"] = bool(_is_excluded_4k_3d(it.get("title", ""), it.get("quality", "")))
        if "size_mb" not in it:
            it["size_mb"] = round(_parse_size_mb(it.get("size", "")), 1)
        if "seeds_int" not in it:
            it["seeds_int"] = 9999 if (it.get("instant_rd") or it.get("is_direct_http")) else _parse_seeds_int(it.get("seeds", 0))
        if "codec" not in it:
            it["codec"] = _detect_codec(it.get("title", ""))
        if "hdr_tag" not in it or "source_tag" not in it or "bit_tag" not in it:
            hdr_t, src_t, bit_t = _detect_video_tags(it.get("title", ""))
            it.setdefault("hdr_tag", hdr_t)
            it.setdefault("source_tag", src_t)
            it.setdefault("bit_tag", bit_t)

        if not h:
            d_url = (it.get("detail_url") or "").strip()
            if d_url and d_url in by_url:
                continue
            if d_url:
                by_url.add(d_url)
            merged.append(it)
            continue

        if h not in by_hash:
            by_hash[h] = it
            merged.append(it)
        else:
            existing = by_hash[h]
            if it.get("instant_rd") and not existing.get("instant_rd"):
                existing["instant_rd"] = True
                existing["seeds_int"] = 9999
                if it.get("detail_url"):
                    existing["detail_url"] = it["detail_url"]
            if it.get("is_latino"):
                existing["is_latino"] = True
            if it.get("is_multi"):
                existing["is_multi"] = True
            if not existing.get("codec") and it.get("codec"):
                existing["codec"] = it["codec"]
            if not existing.get("hdr_tag") and it.get("hdr_tag"):
                existing["hdr_tag"] = it["hdr_tag"]
            if not existing.get("source_tag") and it.get("source_tag"):
                existing["source_tag"] = it["source_tag"]
            if not existing.get("bit_tag") and it.get("bit_tag"):
                existing["bit_tag"] = it["bit_tag"]
            if it.get("priority", 4) < existing.get("priority", 4):
                existing["priority"] = it["priority"]
                if it.get("audio"):
                    existing["audio"] = it["audio"]
            if _parse_seeds_int(it.get("seeds")) > _parse_seeds_int(existing.get("seeds")):
                if not existing.get("instant_rd"):
                    existing["seeds"] = it["seeds"]
                    existing["seeds_int"] = _parse_seeds_int(it.get("seeds"))
            if (not existing.get("size") or existing.get("size") in ("N/A", "?")) and it.get("size"):
                existing["size"] = it["size"]
                existing["size_mb"] = it.get("size_mb", 0.0)
            src_a = str(existing.get("source") or "").strip()
            src_b = str(it.get("source") or "").strip()
            if src_b and src_b.lower() not in src_a.lower():
                existing["source"] = f"{src_a} · {src_b}" if src_a else src_b
    return merged


_VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".webm")


def _select_rd_file_ids(files, ep_hint="", f_idx=-1):
    """Select only the target episode (or largest video) in Real-Debrid packs instead of 'all'."""
    if not files or not isinstance(files, list):
        return "all"
    try:
        f_idx = int(f_idx)
    except (TypeError, ValueError):
        f_idx = -1
    vid_files = [
        f for f in files
        if str(f.get("path", "")).lower().endswith(_VIDEO_EXTS)
        and "sample" not in str(f.get("path", "")).lower()
    ]
    if not vid_files:
        return "all"
    if len(vid_files) == 1:
        fid = vid_files[0].get("id")
        return str(fid) if fid is not None else "all"
    if 0 <= f_idx < len(vid_files):
        fid = vid_files[f_idx].get("id")
        return str(fid) if fid is not None else "all"
    m = re.search(r"s0*(\d+)[\.\s_-]*e0*(\d+)", ep_hint or "", re.I)
    if m:
        sn, en = int(m.group(1)), int(m.group(2))
        pat = re.compile(rf"(?:s0*{sn}[\.\s_-]*e0*{en}\b|\b0*{sn}x0*{en}\b|\be0*{en}\b)", re.I)
        matches = [f for f in vid_files if pat.search(str(f.get("path", "")))]
        if matches:
            best = max(matches, key=lambda x: x.get("bytes", 0))
            if best.get("id") is not None:
                return str(best["id"])
    # For single-movie torrents with extras/samples, pick the main largest video file
    if not m and len(vid_files) <= 4:
        best = max(vid_files, key=lambda x: x.get("bytes", 0))
        if best.get("id") is not None:
            return str(best["id"])
    return "all"


def _pick_rd_link(info, ep_hint="", idx=-1):
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        idx = -1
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
    meta = {'found':False,'tmdb_id':'','title_latino':q_lower,'title_orig':q_lower,'year':'','overview':'','poster_url':'','backdrop_url':'','runtime_text':'','imdb_rating':'','rating_source':'','genres':[],'imdb_id':'','media_type':'movie','person_id':None,'trailer_key':'','alt_type':'','alt_id':'','alt_title':'','alt_list':[]}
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
            meta['poster_url'] = f"https://image.tmdb.org/t/p/w780{item['poster_path']}" if item.get('poster_path') else ''
            meta['backdrop_url'] = f"https://image.tmdb.org/t/p/w780{item['backdrop_path']}" if item.get('backdrop_path') else ''
            meta['runtime_text'] = ''
            meta['imdb_rating'] = ''
            meta['rating_source'] = ''
            meta['genres'] = []
            try:
                va_base = float(item.get('vote_average') or 0)
                if va_base > 0:
                    meta['imdb_rating'] = f"{va_base:.1f}"
                    meta['rating_source'] = 'TMDB'
            except Exception:
                pass
            if tid:
                dr = SESSION.get(f"https://api.themoviedb.org/3/{ct}/{tid}?api_key={TMDB_API_KEY}&language=es-MX&append_to_response=credits,external_ids,videos,translations,alternative_titles&include_video_language=es,en,null", headers=HEADERS, timeout=4.5)
                if dr.status_code == 200:
                    dj = dr.json()
                    if not meta['overview'] and dj.get('overview'): meta['overview'] = dj.get('overview')
                    if not meta['poster_url'] and dj.get('poster_path'):
                        meta['poster_url'] = f"https://image.tmdb.org/t/p/w780{dj['poster_path']}"
                    if not meta['backdrop_url'] and dj.get('backdrop_path'):
                        meta['backdrop_url'] = f"https://image.tmdb.org/t/p/w780{dj['backdrop_path']}"
                    meta["imdb_id"] = dj.get("imdb_id") or dj.get("external_ids", {}).get("imdb_id", "")
                    meta["genres"] = [g.get("name", "").strip() for g in (dj.get("genres") or []) if g.get("name")][:2]
                    try:
                        va_det = float(dj.get("vote_average") or 0)
                        if va_det > 0:
                            meta["imdb_rating"] = f"{va_det:.1f}"
                            meta["rating_source"] = "TMDB"
                    except Exception:
                        pass
                    try:
                        if ct == "movie":
                            rt = int(dj.get("runtime") or 0)
                            if rt >= 60:
                                meta["runtime_text"] = f"{rt // 60}h {rt % 60}m" if (rt % 60) else f"{rt // 60}h"
                            elif rt > 0:
                                meta["runtime_text"] = f"{rt}m"
                        else:
                            ep_rts = dj.get("episode_run_time") or []
                            ep_rt = int(ep_rts[0]) if ep_rts else int((dj.get("last_episode_to_air") or {}).get("runtime") or 0)
                            ns = int(dj.get("number_of_seasons") or 0)
                            parts = []
                            if ep_rt > 0: parts.append(f"{ep_rt}m/ep")
                            if ns > 0: parts.append(f"{ns} Temp.")
                            meta["runtime_text"] = " · ".join(parts)
                    except Exception:
                        pass
                    # Puntuación real de IMDb (vía Stremio Cinemeta, gratis y rápida)
                    if meta.get("imdb_id"):
                        try:
                            cm_type = "series" if ct == "tv" else "movie"
                            cm_r = SESSION.get(f"https://v3-cinemeta.strem.io/meta/{cm_type}/{meta['imdb_id']}.json", headers=HEADERS, timeout=2.2)
                            if cm_r.status_code == 200:
                                cm_m = (cm_r.json() or {}).get("meta") or {}
                                ir = cm_m.get("imdbRating")
                                if ir is not None and str(ir).strip() not in ("", "0", "0.0", "N/A"):
                                    ir_f = float(str(ir).strip())
                                    if 0 < ir_f <= 10:
                                        meta["imdb_rating"] = f"{ir_f:.1f}"
                                        meta["rating_source"] = "IMDb"
                                if not meta["runtime_text"] and cm_m.get("runtime"):
                                    rm = re.search(r"(\d+)", str(cm_m.get("runtime")))
                                    if rm:
                                        rt2 = int(rm.group(1))
                                        if rt2 >= 60:
                                            meta["runtime_text"] = f"{rt2 // 60}h {rt2 % 60}m" if (rt2 % 60) else f"{rt2 // 60}h"
                                        elif rt2 > 0:
                                            meta["runtime_text"] = f"{rt2}m"
                        except Exception:
                            pass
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

TMDB_META_LOCK = threading.Lock()
def get_movie_metadata(query, media_type="", tmdb_id=""):
    key = f"{query.lower().strip()}|{media_type}|{tmdb_id}"
    now = time.time()
    with TMDB_META_LOCK:
        cached = TMDB_META_CACHE.get(key)
        if cached and (now - cached['t'] < 3600):
            return cached['d']
    disk_val = disk_cache_get("tmdb", key, max_age=21600)
    if disk_val is not None:
        with TMDB_META_LOCK:
            TMDB_META_CACHE[key] = {'t': now, 'd': disk_val}
        return disk_val
    res = _fetch_tmdb_metadata_uncached(query, media_type, tmdb_id)
    with TMDB_META_LOCK:
        if len(TMDB_META_CACHE) > 250:
            oldest = min(TMDB_META_CACHE.items(), key=lambda kv: kv[1]['t'])[0]
            TMDB_META_CACHE.pop(oldest, None)
        TMDB_META_CACHE[key] = {'t': now, 'd': res}
    if res and res.get('found'):
        disk_cache_set("tmdb", key, res, max_entries=300)
    return res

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

def search_debrid_media_manager(imdb_id, title_display="", media_type="movie", season=None, episode=None, tmdb_id="", include_latam=True):
    results = []
    fut_la = GLOBAL_EXECUTOR.submit(search_lat_add, imdb_id, title_display, media_type, season, episode, tmdb_id) if include_latam else None
    fut_al = GLOBAL_EXECUTOR.submit(search_addon_latam, imdb_id, title_display, media_type, season, episode, tmdb_id) if include_latam else None

    s_n = int(season) if season else 1
    e_n = int(episode) if episode else 1
    st_type = "series" if media_type == "tv" else "movie"
    q_id = f"{imdb_id}:{s_n}:{e_n}" if (imdb_id and media_type == "tv") else imdb_id

    tio_items = []
    if REAL_DEBRID_API_KEY and q_id:
        t_url = f"https://torrentio.strem.fun/realdebrid={REAL_DEBRID_API_KEY}/stream/{st_type}/{q_id}.json"
        try:
            r = SESSION.get(t_url, headers=HEADERS, timeout=4.5)
            if r.status_code == 200:
                for st in (r.json().get("streams") or []):
                    raw_title = st.get("title") or ""
                    name_tag = st.get("name") or ""
                    blob = f"{name_tag} {raw_title}".lower()
                    if "[rd+]" not in blob and "rd+" not in blob and not st.get("url"):
                        continue
                    lines = [ln.strip() for ln in raw_title.split("\n") if ln.strip()]
                    t_name = " | ".join(lines[:2]) if lines else title_display
                    ih = (st.get("infoHash") or "").lower().strip()
                    s_url = (st.get("url") or "").strip()
                    target = s_url if s_url else (f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(t_name)}{TRACKERS}" if ih else "")
                    if not target:
                        continue
                    m_size = re.search(r"💾\s*([\d\.]+\s*(?:GB|MB|GiB|MiB))", raw_title, re.I)
                    size_str = m_size.group(1) if m_size else "1080p"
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
                    is_4k_flag = _is_excluded_4k_3d(t_name, qual)
                    tio_items.append({
                        "title": t_name,
                        "detail_url": target,
                        "hash": ih,
                        "size": size_str,
                        "seeds": "En Caché [RD+]",
                        "source": "Torrentio RD",
                        "quality": qual,
                        "audio": audio,
                        "is_multi": is_mul,
                        "is_latino": is_lat,
                        "instant_rd": True,
                        "is_4k_hdr": bool(is_4k_flag),
                        "size_mb": round(_parse_size_mb(size_str), 1),
                        "priority": prio
                    })
        except Exception as e:
            print(f"[Torrentio RD Error] {e}")

    lat_futs = [f for f in (fut_la, fut_al) if f is not None]
    if lat_futs:
        concurrent.futures.wait(lat_futs, timeout=6.5)
    for fut in lat_futs:
        if fut.done():
            try:
                for item in (fut.result() or []):
                    c_it = dict(item)
                    c_it["instant_rd"] = True
                    c_it["priority"] = 0
                    results.append(c_it)
            except Exception:
                pass

    tio_items.sort(key=lambda x: (
        x.get("priority", 4),
        0 if re.search(r"\b(bluray|blu-ray|bdremux|remux|truehd)\b", x.get("title", ""), re.I) else 1,
        -_parse_size_mb(x.get("size", ""))
    ))
    results.extend(tio_items)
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
    for d in MIRROR_BENCH.rank(DONTORRENT_MIRRORS):
        t0 = time.time()
        try:
            r = SESSION.get(d, headers=HEADERS, timeout=2.2, verify=False)
            if r.status_code in (200, 301, 302):
                MIRROR_BENCH.record_ok(d, (time.time() - t0) * 1000.0)
                _active_dontorrent["domain"] = d
                break
            MIRROR_BENCH.record_fail(d)
        except Exception:
            MIRROR_BENCH.record_fail(d)
            continue
    _active_dontorrent["checked"] = now

def get_active_dontorrent():
    now = time.time()
    if now - _active_dontorrent["checked"] >= 300:
        _active_dontorrent["checked"] = now
        DMCA_EXECUTOR.submit(_refresh_dontorrent_bg)
    return _active_dontorrent["domain"]



LAT_ADD_BASE = "https://panal.lat-add.com/7HXUx2Nb0XQQpj0REIGDO31qHYQzBD1A"
ADDON_LATAM_BASE = "https://addonlatam.duckdns.org/2pVCG0WYMwYP0mPbhtB_zHia"
KOP_ADDONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_addons.json")

def _load_custom_addons():
    global LAT_ADD_BASE, ADDON_LATAM_BASE
    try:
        if os.path.exists(KOP_ADDONS_FILE):
            with open(KOP_ADDONS_FILE, "r", encoding="utf-8") as _af:
                d = json.load(_af)
            if d.get("lat_add"): LAT_ADD_BASE = d["lat_add"].rstrip("/")
            if d.get("addon_latam"): ADDON_LATAM_BASE = d["addon_latam"].rstrip("/")
    except Exception:
        pass
_load_custom_addons()
LATAM_ADDONS_CACHE = {}
STREMIO_HDRS = {
    'User-Agent': 'Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/126.0.0.0 Mobile Safari/537.36',
    'Origin': 'https://web.stremio.com',
    'Referer': 'https://web.stremio.com/',
    'Accept': 'application/json, text/plain, */*',
    'Accept-Language': 'es-MX,es;q=0.9,en;q=0.8'
}

def _parse_size_mb(text):
    m = re.search(r"([\d\.]+)\s*(GB|GiB|MB|MiB)", str(text or ""), re.I)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2).upper()
    return val * 1024.0 if ("G" in unit) else val

def search_lat_add(imdb_id, title_display="", media_type="movie", season=None, episode=None, tmdb_id=""):
    t0 = time.time()
    s_n, e_n = (int(season) if season else 1), (int(episode) if episode else 1)
    ck = f"latadd|{imdb_id}|{tmdb_id}|{media_type}|{s_n}|{e_n}"
    now = time.time()
    with LATAM_ADDONS_CACHE_LOCK:
        cached_entry = LATAM_ADDONS_CACHE.get(ck)
        if cached_entry and (now - cached_entry[0] < 180):
            return [dict(x) for x in cached_entry[1]]

    results = []
    endpoint_type = "series" if media_type == "tv" else "movie"
    ep_tag = f" S{s_n:02d}E{e_n:02d}" if media_type == "tv" else ""

    id_candidates = []
    if imdb_id:
        id_candidates.append(f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else str(imdb_id))
    if tmdb_id:
        id_candidates.append(f"tmdb:{tmdb_id}:{s_n}:{e_n}" if media_type == "tv" else f"tmdb:{tmdb_id}")

    for q_id in id_candidates:
        safe_id = urllib.parse.quote(str(q_id), safe=":")
        _lat_tok = LAT_ADD_BASE.rstrip("/").split("/")[-1]
        for base_u in dict.fromkeys((
            f"{LAT_ADD_BASE}/stream/{endpoint_type}/{safe_id}.json",
            f"https://panal.lat-add.com/{_lat_tok}/stream/{endpoint_type}/{safe_id}.json",
            f"https://lat-add.lzid.me/{_lat_tok}/stream/{endpoint_type}/{safe_id}.json",
            f"https://panal.lat-add.com/1mgpZVfBxAtZkeGzXkVBcVMkawBkRXCS/stream/{endpoint_type}/{safe_id}.json"
        )):
            try:
                resp = SESSION.get(base_u, headers=STREMIO_HDRS, timeout=6.5)
                if resp.status_code != 200:
                    resp = scraper.get(base_u, headers=STREMIO_HDRS, timeout=6.5)
                if resp.status_code == 200:
                    streams = resp.json().get("streams") or []
                    for st in streams:
                        bh = st.get("behaviorHints") or {}
                        s_url = (st.get("url") or st.get("externalUrl") or "").strip()
                        ih = (st.get("infoHash") or "").strip().lower()
                        name_raw = (st.get("name") or "").replace("\n", " ").strip()
                        desc_raw = (st.get("title") or st.get("description") or bh.get("filename") or "").replace("\n", " | ").strip()
                        blob = f"{name_raw} {desc_raw}".lower()

                        quality = "4K" if ("2160" in blob or "4k" in blob) else ("1080p" if "1080" in blob else ("720p" if "720" in blob else "1080p"))
                        if s_url and s_url.startswith(("http://", "https://")):
                            target = s_url
                        elif ih:
                            target = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(title_display + ep_tag)}{TRACKERS}"
                        else:
                            continue

                        m_sz = re.search(r"([\d\.]+\s*(?:GB|MB|GiB|MiB))", f"{name_raw} {desc_raw}", re.I)
                        sz_str = m_sz.group(1) if m_sz else (f"{bh.get('videoSize',0)/(1024**3):.2f} GB" if bh.get("videoSize") else "BluRay / Directo")
                        sz_mb = _parse_size_mb(sz_str)
                        card_title = f"[Latino Debrid] {desc_raw}" if desc_raw else f"[Latino Debrid] {title_display}{ep_tag} [{quality}]"

                        results.append({
                            'title': card_title,
                            'detail_url': target,
                            'hash': ih,
                            'size': sz_str,
                            'size_mb': sz_mb,
                            'seeds': 'En Caché [TB ⚡]',
                            'source': 'Latinobrid | TB',
                            'quality': quality,
                            'audio': '🇲🇽 Latino (Original)',
                            'is_multi': ('multi' in blob or 'dual' in blob),
                            'is_latino': True,
                            'instant_rd': True,
                            'is_direct_http': bool(s_url and s_url.startswith(("http://", "https://"))),
                            'priority': 0,
                            'addon_rank': 900
                        })
                    if results:
                        break
            except Exception as e:
                print(f"[Lat-Add Error] {e}")
        if results:
            break

    results.sort(key=lambda x: -x.get('size_mb', 0))
    if results:
        with LATAM_ADDONS_CACHE_LOCK:
            if len(LATAM_ADDONS_CACHE) > 120:
                oldest = min(LATAM_ADDONS_CACHE.items(), key=lambda kv: kv[1][0])[0]
                LATAM_ADDONS_CACHE.pop(oldest, None)
            LATAM_ADDONS_CACHE[ck] = (now, results)
    SOURCE_DIAG.record("Lat-Add", bool(results), (time.time() - t0) * 1000, len(results))
    return [dict(x) for x in results]

def search_addon_latam(imdb_id, title_display="", media_type="movie", season=None, episode=None, tmdb_id=""):
    t0 = time.time()
    s_n, e_n = (int(season) if season else 1), (int(episode) if episode else 1)
    ck = f"addonlatam|{imdb_id}|{tmdb_id}|{media_type}|{s_n}|{e_n}"
    now = time.time()
    with LATAM_ADDONS_CACHE_LOCK:
        cached_entry = LATAM_ADDONS_CACHE.get(ck)
        if cached_entry and (now - cached_entry[0] < 180):
            return [dict(x) for x in cached_entry[1]]

    results = []
    endpoint_type = "series" if media_type == "tv" else "movie"
    ep_tag = f" S{s_n:02d}E{e_n:02d}" if media_type == "tv" else ""

    id_candidates = []
    if imdb_id:
        id_candidates.append(f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else str(imdb_id))
    if tmdb_id:
        id_candidates.append(f"tmdb:{tmdb_id}:{s_n}:{e_n}" if media_type == "tv" else f"tmdb:{tmdb_id}")

    for query_id in id_candidates:
        url = f"{ADDON_LATAM_BASE}/stream/{endpoint_type}/{urllib.parse.quote(str(query_id), safe=':')}.json"
        try:
            resp = SESSION.get(url, headers=STREMIO_HDRS, timeout=7.5, verify=False)
            if resp.status_code != 200:
                resp = scraper.get(url, headers=STREMIO_HDRS, timeout=7.5)
            if resp.status_code == 200:
                for st in (resp.json().get("streams") or []):
                    bh = st.get("behaviorHints") or {}
                    s_url = (st.get("url") or st.get("externalUrl") or "").strip()
                    ih = (st.get("infoHash") or "").strip().lower()
                    name_s = (st.get("name") or "").replace("\n", " ").strip()
                    desc_lines = [ln.strip() for ln in (st.get("title") or st.get("description") or bh.get("filename") or "").split("\n") if ln.strip()]
                    desc_s = " | ".join(desc_lines)
                    blob = f"{name_s} {desc_s}".lower()
                    quality = "4K" if ("2160" in blob or "4k" in blob) else ("1080p" if "1080" in blob else ("720p" if "720" in blob else "1080p"))
                    if s_url and s_url.startswith(("http://", "https://")):
                        target = s_url
                    elif ih:
                        target = f"magnet:?xt=urn:btih:{ih}&dn={urllib.parse.quote(title_display + ep_tag)}{TRACKERS}"
                    else:
                        continue
                    m_sz = re.search(r"([\d\.]+\s*(?:GB|MB|GiB|MiB))", blob, re.I)
                    sz_str = m_sz.group(1).upper() if m_sz else "Stream Directo"
                    card_title = f"[Addon Latam] {desc_s}" if desc_s else f"[Addon Latam] {title_display}{ep_tag} ({quality})"
                    results.append({
                        'title': card_title,
                        'detail_url': target,
                        'hash': ih,
                        'size': sz_str,
                        'seeds': 'En Línea [Latam]',
                        'source': 'Addon Latam',
                        'quality': quality,
                        'audio': '🇲🇽 Latino',
                        'is_multi': ('dual' in blob or 'multi' in blob),
                        'is_latino': True,
                        'instant_rd': True,
                        'is_direct_http': bool(s_url and s_url.startswith(("http://", "https://"))),
                        'priority': 0,
                        'addon_rank': 901
                    })
                if results:
                    break
        except Exception as e:
            print(f"[Addon Latam Error] {e}")

    if results:
        with LATAM_ADDONS_CACHE_LOCK:
            if len(LATAM_ADDONS_CACHE) > 120:
                oldest = min(LATAM_ADDONS_CACHE.items(), key=lambda kv: kv[1][0])[0]
                LATAM_ADDONS_CACHE.pop(oldest, None)
            LATAM_ADDONS_CACHE[ck] = (now, results)
    SOURCE_DIAG.record("Addon Latam", bool(results), (time.time() - t0) * 1000, len(results))
    return [dict(x) for x in results]


# ---------------------------------------------------------------------------
# Universal Custom Stremio Addons Manager (TorBox / Debrid / P2P unlimited)
# ---------------------------------------------------------------------------
CUSTOM_ADDONS_LOCK = threading.Lock()


def normalize_stremio_addon_url(raw_url):
    """Normalize Stremio manifest/configure URL to clean base URL without /manifest.json."""
    u = str(raw_url or "").strip()
    if not u:
        return ""
    u = re.sub(r"^stremio://", "https://", u, flags=re.I)
    u = re.sub(r"/manifest\.json(?:\?.*)?$", "", u, flags=re.I)
    u = re.sub(r"/configure/?(?:\?.*)?$", "", u, flags=re.I)
    u = u.rstrip("/")
    if not re.match(r"^https?://[^/\s]+", u, re.I):
        return ""
    return u


def mask_addon_url(base_url):
    """Mask private config/API path segments for safe UI display while keeping hostname clear."""
    try:
        p = urllib.parse.urlparse(base_url)
        host = p.netloc or base_url
        path = (p.path or "").strip("/")
        if not path:
            return host
        segs = path.split("/")
        if len(segs) == 1 and len(segs[0]) <= 14:
            return f"{host}/{segs[0]}"
        return f"{host}/••• ({len(path)} chars)"
    except Exception:
        return "addon-stremio"


def _default_name_from_url(base_url):
    try:
        host = urllib.parse.urlparse(base_url).netloc.lower()
        host = re.sub(r"^www\.", "", host)
        label = host.split(".")[0] if "." in host else host
        return label.replace("-", " ").title() or "Stremio Addon"
    except Exception:
        return "Stremio Addon"


BUILTIN_ADDONS = [
    {"id": "builtin:latinobrid", "name": "Latinobrid | TB", "desc": "Latino Debrid integrado", "match": ["latinobrid", "lat-add"]},
    {"id": "builtin:addon_latam", "name": "Addon Latam", "desc": "Streams Latino integrado", "match": ["addon latam"]},
    {"id": "builtin:torrentio_rd", "name": "Torrentio RD", "desc": "Real-Debrid / DMM", "match": ["torrentio rd", "debrid media manager"]},
    {"id": "builtin:torrentio", "name": "Torrentio", "desc": "Torrents Stremio integrado", "match": ["torrentio"]},
    {"id": "builtin:yts", "name": "YTS Oficial", "desc": "Películas HD / 1080p", "match": ["yts oficial", "yts"]},
    {"id": "builtin:tpb", "name": "ThePirateBay", "desc": "Torrents generales", "match": ["thepiratebay", "tpb"]},
    {"id": "builtin:cinecalidad", "name": "Cinecalidad", "desc": "Portal Latino", "match": ["cinecalidad"]},
    {"id": "builtin:nyaa", "name": "Nyaa Anime", "desc": "Torrents de Anime", "match": ["nyaa anime", "nyaa"]},
]


def _normalize_addon_key(name):
    s = re.sub(r"\s*[·•|]\s*TB\b", "", str(name or ""), flags=re.I)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _read_addons_file_unlocked():
    data = {}
    if os.path.exists(KOP_ADDONS_FILE):
        try:
            with open(KOP_ADDONS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data = raw
        except Exception:
            data = {}
    items = data.get("custom_addons")
    if not isinstance(items, list):
        items = []
    clean = []
    seen = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        bu = normalize_stremio_addon_url(it.get("base_url") or it.get("url") or "")
        if not bu or bu in seen:
            continue
        seen.add(bu)
        aid = str(it.get("id") or hashlib.md5(bu.encode("utf-8")).hexdigest()[:10]).strip()
        clean.append({
            "id": aid,
            "name": str(it.get("name") or _default_name_from_url(bu)).strip()[:60],
            "base_url": bu,
            "enabled": bool(it.get("enabled", True)),
            "added_at": float(it.get("added_at") or time.time()),
        })
    data["custom_addons"] = clean
    u_ord = data.get("unified_order")
    data["unified_order"] = [str(x).strip() for x in u_ord if str(x or "").strip()] if isinstance(u_ord, list) else []
    dis_b = data.get("disabled_builtins")
    data["disabled_builtins"] = [str(x).strip() for x in dis_b if str(x or "").strip()] if isinstance(dis_b, list) else []
    return data


def _write_addons_file_unlocked(data):
    tmp = KOP_ADDONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, KOP_ADDONS_FILE)


def _build_all_addons_unlocked(data, include_urls=False):
    custom_items = list(data.get("custom_addons", []))
    disabled_builtins = set(data.get("disabled_builtins", []))
    unified_order = list(data.get("unified_order", []))

    enabled_custom_urls = {it["base_url"].lower() for it in custom_items if it.get("enabled", True)}
    has_custom_latadd = any("latinobrid" in u or "lat-add" in u for u in enabled_custom_urls)
    has_custom_latam = any("addonlatam" in u for u in enabled_custom_urls)

    pool = {}
    custom_ids = []
    for it in custom_items:
        mk = list(dict.fromkeys([k for k in (_normalize_addon_key(it["name"]), str(it["name"]).strip().lower()) if k]))
        row = {
            "id": it["id"],
            "name": it["name"],
            "is_builtin": False,
            "group": "Personalizado",
            "masked_url": mask_addon_url(it["base_url"]),
            "enabled": bool(it.get("enabled", True)),
            "added_at": it.get("added_at", 0),
            "match_keys": mk,
        }
        if include_urls:
            row["base_url"] = it["base_url"]
        pool[it["id"]] = row
        custom_ids.append(it["id"])

    builtin_ids = []
    for b in BUILTIN_ADDONS:
        bid = b["id"]
        if bid == "builtin:latinobrid" and has_custom_latadd:
            continue
        if bid == "builtin:addon_latam" and has_custom_latam:
            continue
        pool[bid] = {
            "id": bid,
            "name": b["name"],
            "is_builtin": True,
            "group": "Página",
            "masked_url": b["desc"],
            "enabled": bid not in disabled_builtins,
            "added_at": 0,
            "match_keys": list(b["match"]),
        }
        builtin_ids.append(bid)

    ordered = []
    seen = set()
    for aid in unified_order:
        if aid in pool and aid not in seen:
            ordered.append(pool[aid])
            seen.add(aid)
    for cid in custom_ids:
        if cid not in seen:
            ordered.append(pool[cid])
            seen.add(cid)
    for bid in builtin_ids:
        if bid not in seen:
            ordered.append(pool[bid])
            seen.add(bid)

    for idx, row in enumerate(ordered):
        row["priority"] = idx + 1
        row["addon_rank"] = idx
    return ordered


def get_all_addons(include_urls=False):
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        return _build_all_addons_unlocked(data, include_urls=include_urls)


def is_builtin_addon_enabled(builtin_id):
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        return str(builtin_id) not in set(data.get("disabled_builtins", []))


def get_unified_addon_rank(source_name, addon_id="", all_addons=None):
    items = all_addons if all_addons is not None else get_all_addons(include_urls=False)
    aid = str(addon_id or "").strip()
    if aid:
        for it in items:
            if it["id"] == aid:
                return int(it.get("addon_rank", 950))
    raw = str(source_name or "").strip().lower()
    norm = _normalize_addon_key(source_name)
    if not raw and not norm:
        return 950
    best_rank = None
    best_score = -1
    for it in items:
        rank = int(it.get("addon_rank", 950))
        keys = it.get("match_keys") or [_normalize_addon_key(it.get("name", ""))]
        for k in keys:
            if not k:
                continue
            if norm == k or raw == k:
                score = 1000 + len(k)
            elif norm.startswith(k + " ") or norm.startswith(k + "(") or raw.startswith(k + " ") or raw.startswith(k + "("):
                score = 500 + len(k)
            elif len(k) >= 4 and (k in norm or k in raw):
                score = 100 + len(k)
            else:
                continue
            if score > best_score:
                best_score = score
                best_rank = rank
    if best_rank is not None:
        return best_rank
    if "latinobrid" in raw or raw == "lat-add":
        return 900
    if "addon latam" in raw:
        return 901
    return 950


def apply_unified_ranks(items):
    if not items:
        return items
    all_a = get_all_addons(include_urls=False)
    for it in items:
        if isinstance(it, dict):
            it["addon_rank"] = get_unified_addon_rank(it.get("source", ""), it.get("addon_id", ""), all_addons=all_a)
    return items


def get_custom_addons(include_urls=False):
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        all_a = _build_all_addons_unlocked(data, include_urls=include_urls)
        rank_by_id = {it["id"]: it["addon_rank"] for it in all_a}
        out = []
        for idx, it in enumerate(data.get("custom_addons", [])):
            row = {
                "id": it["id"],
                "name": it["name"],
                "masked_url": mask_addon_url(it["base_url"]),
                "enabled": bool(it.get("enabled", True)),
                "added_at": it.get("added_at", 0),
                "priority": rank_by_id.get(it["id"], idx) + 1,
                "addon_rank": rank_by_id.get(it["id"], idx),
            }
            if include_urls:
                row["base_url"] = it["base_url"]
            out.append(row)
        return out


def get_enabled_custom_addons():
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        all_a = _build_all_addons_unlocked(data, include_urls=False)
        rank_by_id = {it["id"]: it["addon_rank"] for it in all_a}
        out = []
        for idx, it in enumerate(data.get("custom_addons", [])):
            if it.get("enabled", True):
                row = dict(it)
                row["addon_rank"] = rank_by_id.get(it["id"], idx)
                out.append(row)
        return out


def probe_stremio_addon(base_url, timeout=5.5):
    bu = normalize_stremio_addon_url(base_url)
    if not bu:
        return {"ok": False, "name": "", "latency_ms": 0.0, "error": "URL inválida"}
    manifest_url = f"{bu}/manifest.json"
    t0 = time.time()
    try:
        resp = SESSION.get(manifest_url, headers=STREMIO_HDRS, timeout=timeout)
        if resp.status_code != 200:
            resp = scraper.get(manifest_url, headers=STREMIO_HDRS, timeout=timeout)
        ms = round((time.time() - t0) * 1000, 1)
        if resp.status_code == 200:
            mf = resp.json()
            name = str(mf.get("name") or _default_name_from_url(bu)).strip()[:60]
            ver = str(mf.get("version") or "").strip()[:24]
            desc = str(mf.get("description") or "").strip()[:140]
            return {"ok": True, "name": name, "version": ver, "description": desc, "latency_ms": ms, "error": ""}
        return {"ok": False, "name": _default_name_from_url(bu), "latency_ms": ms, "error": f"HTTP {resp.status_code}"}
    except Exception as e:
        ms = round((time.time() - t0) * 1000, 1)
        return {"ok": False, "name": _default_name_from_url(bu), "latency_ms": ms, "error": str(e)[:120]}


def add_custom_addons_bulk(raw_urls, custom_name=""):
    """Accept newline/comma separated URLs or list of URLs; probe manifests in parallel and persist."""
    if isinstance(raw_urls, str):
        lines = [ln.strip() for ln in re.split(r"[\r\n]+", raw_urls) if ln.strip()]
    elif isinstance(raw_urls, list):
        lines = [str(x or "").strip() for x in raw_urls if str(x or "").strip()]
    else:
        lines = []

    norm_urls = []
    invalid = []
    for raw in lines:
        u = normalize_stremio_addon_url(raw)
        if u:
            if u not in norm_urls:
                norm_urls.append(u)
        else:
            invalid.append(raw[:60])

    if not norm_urls:
        return {"ok": False, "msg": "Pega al menos un enlace válido (https://.../manifest.json o stremio://...)", "added": [], "skipped": invalid}

    # Probe manifests in parallel for fast auto-naming (capped at 4s so mobile UX stays snappy)
    probed = {}
    if len(norm_urls) == 1 and custom_name and custom_name.strip():
        probed[norm_urls[0]] = {"ok": True, "name": custom_name.strip()[:60], "latency_ms": 0.0}
    else:
        futs = {u: GLOBAL_EXECUTOR.submit(probe_stremio_addon, u, 4.0) for u in norm_urls}
        for u, f in futs.items():
            try:
                probed[u] = f.result(timeout=4.5)
            except Exception:
                probed[u] = {"ok": False, "name": _default_name_from_url(u), "latency_ms": 0.0}

    added = []
    skipped = list(invalid)
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        existing = data["custom_addons"]
        existing_urls = {it["base_url"] for it in existing}
        new_ids = []
        for u in norm_urls:
            if u in existing_urls:
                skipped.append(mask_addon_url(u))
                continue
            info = probed.get(u) or {}
            name = (custom_name.strip()[:60] if (len(norm_urls) == 1 and custom_name and custom_name.strip()) else (info.get("name") or _default_name_from_url(u)))
            aid = hashlib.md5(u.encode("utf-8")).hexdigest()[:10]
            item = {
                "id": aid,
                "name": name,
                "base_url": u,
                "enabled": True,
                "added_at": round(time.time(), 1),
            }
            existing.append(item)
            existing_urls.add(u)
            new_ids.append(aid)
            added.append({"id": aid, "name": name, "masked_url": mask_addon_url(u), "probe_ok": bool(info.get("ok")), "latency_ms": info.get("latency_ms", 0.0)})
        data["custom_addons"] = existing
        if new_ids and data.get("unified_order"):
            u_ord = [x for x in data["unified_order"] if x not in new_ids]
            insert_at = 0
            for i, x in enumerate(u_ord):
                if not str(x).startswith("builtin:"):
                    insert_at = i + 1
            data["unified_order"] = u_ord[:insert_at] + new_ids + u_ord[insert_at:]
        _write_addons_file_unlocked(data)

    with LATAM_ADDONS_CACHE_LOCK:
        LATAM_ADDONS_CACHE.clear()
    return {"ok": True, "added": added, "skipped": skipped, "addons": get_custom_addons(), "all_addons": get_all_addons()}


def toggle_custom_addon(addon_id, enabled=None):
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        found = None
        for it in data["custom_addons"]:
            if it["id"] == str(addon_id):
                it["enabled"] = (not it["enabled"]) if enabled is None else bool(enabled)
                found = dict(it)
                break
        if found is None:
            return None
        _write_addons_file_unlocked(data)
    with LATAM_ADDONS_CACHE_LOCK:
        LATAM_ADDONS_CACHE.clear()
    return found


def toggle_any_addon(addon_id, enabled=None):
    sid = str(addon_id or "").strip()
    if sid.startswith("builtin:"):
        valid_ids = {b["id"] for b in BUILTIN_ADDONS}
        if sid not in valid_ids:
            return None
        with CUSTOM_ADDONS_LOCK:
            data = _read_addons_file_unlocked()
            dis = set(data.get("disabled_builtins", []))
            currently_on = sid not in dis
            next_on = (not currently_on) if enabled is None else bool(enabled)
            if next_on:
                dis.discard(sid)
            else:
                dis.add(sid)
            data["disabled_builtins"] = sorted(dis)
            _write_addons_file_unlocked(data)
        with LATAM_ADDONS_CACHE_LOCK:
            LATAM_ADDONS_CACHE.clear()
        return {"id": sid, "enabled": next_on, "is_builtin": True}
    return toggle_custom_addon(sid, enabled)


def rename_custom_addon(addon_id, new_name):
    nm = str(new_name or "").strip()[:60]
    if not nm:
        return None
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        found = None
        for it in data["custom_addons"]:
            if it["id"] == str(addon_id):
                it["name"] = nm
                found = dict(it)
                break
        if found is None:
            return None
        _write_addons_file_unlocked(data)
    return found


def delete_custom_addon(addon_id):
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        before = len(data["custom_addons"])
        data["custom_addons"] = [it for it in data["custom_addons"] if it["id"] != str(addon_id)]
        if len(data["custom_addons"]) == before:
            return False
        data["unified_order"] = [x for x in data.get("unified_order", []) if x != str(addon_id)]
        _write_addons_file_unlocked(data)
    with LATAM_ADDONS_CACHE_LOCK:
        LATAM_ADDONS_CACHE.clear()
    return True


def reorder_all_addons(order_ids=None, addon_id=None, direction=None):
    """Reorder ALL addons (custom + built-in page sources) in kop_addons.json."""
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        all_items = _build_all_addons_unlocked(data, include_urls=False)
        cur_ids = [it["id"] for it in all_items]
        if not cur_ids:
            return []

        if isinstance(order_ids, list) and order_ids:
            seen = set()
            new_ids = []
            valid_set = set(cur_ids)
            for raw_id in order_ids:
                sid = str(raw_id or "").strip()
                if sid in valid_set and sid not in seen:
                    new_ids.append(sid)
                    seen.add(sid)
            for cid in cur_ids:
                if cid not in seen:
                    new_ids.append(cid)
        elif addon_id and direction:
            sid = str(addon_id).strip()
            if sid not in cur_ids:
                return None
            new_ids = list(cur_ids)
            idx = new_ids.index(sid)
            d = str(direction).strip().lower()
            if d == "up" and idx > 0:
                new_ids[idx - 1], new_ids[idx] = new_ids[idx], new_ids[idx - 1]
            elif d == "down" and idx < len(new_ids) - 1:
                new_ids[idx + 1], new_ids[idx] = new_ids[idx], new_ids[idx + 1]
            elif d == "top" and idx > 0:
                new_ids.insert(0, new_ids.pop(idx))
            elif d == "bottom" and idx < len(new_ids) - 1:
                new_ids.append(new_ids.pop(idx))
        else:
            return None

        data["unified_order"] = new_ids
        by_cid = {it["id"]: it for it in data["custom_addons"]}
        reordered_custom = [by_cid[x] for x in new_ids if x in by_cid]
        for it in data["custom_addons"]:
            if it["id"] not in {c["id"] for c in reordered_custom}:
                reordered_custom.append(it)
        data["custom_addons"] = reordered_custom
        _write_addons_file_unlocked(data)

    with LATAM_ADDONS_CACHE_LOCK:
        LATAM_ADDONS_CACHE.clear()
    return get_all_addons(include_urls=False)


def reset_addon_order():
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        data["unified_order"] = []
        _write_addons_file_unlocked(data)
    with LATAM_ADDONS_CACHE_LOCK:
        LATAM_ADDONS_CACHE.clear()
    return get_all_addons(include_urls=False)


def reorder_custom_addons(order_ids=None, addon_id=None, direction=None):
    """Backward-compatible alias delegating to unified addon ordering."""
    res = reorder_all_addons(order_ids=order_ids, addon_id=addon_id, direction=direction)
    if res is None:
        return None
    return get_custom_addons(include_urls=False)


def import_custom_addons(items):
    """Merge imported custom_addons into kop_addons.json without wiping existing ones."""
    if not isinstance(items, list):
        return 0
    count = 0
    with CUSTOM_ADDONS_LOCK:
        data = _read_addons_file_unlocked()
        existing = data["custom_addons"]
        by_url = {it["base_url"]: it for it in existing}
        for raw in items:
            if not isinstance(raw, dict):
                continue
            bu = normalize_stremio_addon_url(raw.get("base_url") or raw.get("url") or "")
            if not bu:
                continue
            if bu in by_url:
                if raw.get("name"):
                    by_url[bu]["name"] = str(raw["name"]).strip()[:60]
                if "enabled" in raw:
                    by_url[bu]["enabled"] = bool(raw["enabled"])
            else:
                aid = str(raw.get("id") or hashlib.md5(bu.encode("utf-8")).hexdigest()[:10]).strip()
                item = {
                    "id": aid,
                    "name": str(raw.get("name") or _default_name_from_url(bu)).strip()[:60],
                    "base_url": bu,
                    "enabled": bool(raw.get("enabled", True)),
                    "added_at": float(raw.get("added_at") or time.time()),
                }
                existing.append(item)
                by_url[bu] = item
                count += 1
        data["custom_addons"] = existing
        _write_addons_file_unlocked(data)
    return count


def _parse_stremio_stream_item(st, addon_name, title_display="", ep_tag="", addon_rank=500, addon_id=""):
    """Convert any Stremio protocol stream JSON object into KopStream's normalized card dict."""
    if not isinstance(st, dict):
        return None
    bh = st.get("behaviorHints") or {}
    s_url = (st.get("url") or st.get("externalUrl") or "").strip()
    ih = (st.get("infoHash") or "").strip().lower()
    if not ih and s_url:
        ih = extract_infohash(s_url)

    if s_url and s_url.startswith(("http://", "https://")):
        target = s_url
        is_direct = True
    elif ih:
        f_idx = st.get("fileIdx")
        dn_q = urllib.parse.quote(f"{title_display}{ep_tag}".strip() or addon_name)
        target = f"magnet:?xt=urn:btih:{ih}&dn={dn_q}{TRACKERS}"
        if f_idx is not None:
            target += f"&so={f_idx}"
        is_direct = False
    else:
        return None

    name_raw = (st.get("name") or "").replace("\n", " ").strip()
    desc_raw = (st.get("title") or st.get("description") or bh.get("filename") or "").replace("\n", " | ").strip()
    blob = f"{addon_name} {name_raw} {desc_raw}".lower()

    if "2160" in blob or "4k" in blob or "uhd" in blob:
        quality = "4K"
    elif "1080" in blob:
        quality = "1080p"
    elif "720" in blob:
        quality = "720p"
    elif "480" in blob:
        quality = "480p"
    else:
        quality = "1080p"

    m_sz = re.search(r"([\d\.]+\s*(?:GB|MB|GiB|MiB))", f"{name_raw} {desc_raw}", re.I)
    if m_sz:
        sz_str = m_sz.group(1)
        sz_mb = _parse_size_mb(sz_str)
    elif bh.get("videoSize"):
        sz_mb = round(float(bh["videoSize"]) / (1024 * 1024), 1)
        sz_str = f"{sz_mb / 1024:.2f} GB" if sz_mb >= 1024 else f"{sz_mb:.0f} MB"
    else:
        sz_str = "Directo" if is_direct else "N/A"
        sz_mb = 0.0

    is_latino = bool(re.search(r"latino|latam|🇲🇽|es-mx|es-419|latinobrid|lat-add", blob, re.I))
    is_castellano = bool(re.search(r"castellano|🇪🇸|español\s*esp|es-es", blob, re.I))
    is_multi = bool(re.search(r"multi|dual|spa.*eng|eng.*spa", blob, re.I))

    if is_latino and is_multi:
        audio_lbl = "🇲🇽 Latino / Dual"
    elif is_latino:
        audio_lbl = "🇲🇽 Latino"
    elif is_castellano:
        audio_lbl = "🇪🇸 Castellano"
    elif is_multi:
        audio_lbl = "🌐 Multi / Dual"
    else:
        audio_lbl = "🇺🇸 Original / Sub"

    is_torbox = bool(re.search(r"\btb\b|torbox|tb\+|tb⚡|⚡\s*tb", blob, re.I) or "torbox" in s_url.lower())
    is_instant = is_direct or bool(re.search(r"⚡|instant|cached|\[tb\+?\]|\[rd\+?\]|\[ad\+?\]|\[pm\+?\]|debrid", f"{name_raw} {desc_raw}", re.I))

    m_seeds = re.search(r"(?:👤|🌱|seeds?[:\s]*)\s*(\d+)", f"{name_raw} {desc_raw}", re.I)
    if is_direct and is_torbox:
        seeds_lbl = "⚡ TorBox Directo"
        seeds_int = 9999
    elif is_direct:
        seeds_lbl = "⚡ Stream Directo"
        seeds_int = 9999
    elif m_seeds:
        seeds_int = int(m_seeds.group(1))
        seeds_lbl = str(seeds_int)
    else:
        seeds_int = 9999 if is_instant else 0
        seeds_lbl = "⚡ Instant" if is_instant else "0"

    codec = _detect_codec(f"{name_raw} {desc_raw}")
    card_title = desc_raw if desc_raw else f"{title_display}{ep_tag} [{quality}]"
    if name_raw and name_raw.lower() not in card_title.lower():
        card_title = f"[{name_raw}] {card_title}"

    source_badge = addon_name
    if is_torbox and "tb" not in source_badge.lower() and "torbox" not in source_badge.lower():
        source_badge = f"{addon_name} · TB"

    return {
        "title": card_title[:240],
        "detail_url": target,
        "hash": ih,
        "size": sz_str,
        "size_mb": round(sz_mb, 1),
        "seeds": seeds_lbl,
        "seeds_int": seeds_int,
        "source": source_badge,
        "quality": quality,
        "codec": codec,
        "audio": audio_lbl,
        "is_multi": is_multi,
        "is_latino": is_latino,
        "instant_rd": is_instant,
        "is_direct_http": is_direct,
        "is_torbox": is_torbox,
        "is_4k_hdr": bool(_is_excluded_4k_3d(card_title, quality)),
        "priority": 0 if (is_direct and is_latino) else (1 if is_direct else (2 if is_latino else 3)),
        "addon_rank": int(addon_rank),
        "addon_id": str(addon_id or ""),
    }


def search_custom_stremio_addon(addon, imdb_id, title_display="", media_type="movie", season=None, episode=None, tmdb_id=""):
    """Query one user-configured Stremio addon (/stream/{type}/{id}.json) with caching and diagnostics."""
    t0 = time.time()
    addon_name = str(addon.get("name") or "Stremio Addon").strip()
    addon_rank = int(addon.get("addon_rank", 500))
    addon_id = str(addon.get("id") or "")
    base_url = normalize_stremio_addon_url(addon.get("base_url") or "")
    if not base_url or (not imdb_id and not tmdb_id):
        return []

    s_n, e_n = (int(season) if season else 1), (int(episode) if episode else 1)
    ck = f"caddon|{addon.get('id', base_url)}|{imdb_id}|{tmdb_id}|{media_type}|{s_n}|{e_n}"
    now = time.time()
    with LATAM_ADDONS_CACHE_LOCK:
        cached_entry = LATAM_ADDONS_CACHE.get(ck)
        if cached_entry and (now - cached_entry[0] < 180):
            out_cached = []
            for x in cached_entry[1]:
                d_it = dict(x)
                d_it["addon_rank"] = addon_rank
                out_cached.append(d_it)
            return out_cached

    endpoint_type = "series" if media_type == "tv" else "movie"
    ep_tag = f" S{s_n:02d}E{e_n:02d}" if media_type == "tv" else ""
    id_candidates = []
    if imdb_id:
        id_candidates.append(f"{imdb_id}:{s_n}:{e_n}" if media_type == "tv" else str(imdb_id))
    if tmdb_id:
        id_candidates.append(f"tmdb:{tmdb_id}:{s_n}:{e_n}" if media_type == "tv" else f"tmdb:{tmdb_id}")

    results = []
    last_err = ""
    ok_http = False
    for q_id in id_candidates:
        safe_id = urllib.parse.quote(str(q_id), safe=":")
        stream_url = f"{base_url}/stream/{endpoint_type}/{safe_id}.json"
        try:
            resp = SESSION.get(stream_url, headers=STREMIO_HDRS, timeout=6.0)
            if resp.status_code != 200:
                resp = scraper.get(stream_url, headers=STREMIO_HDRS, timeout=6.0)
            if resp.status_code == 200:
                ok_http = True
                streams = (resp.json() or {}).get("streams") or []
                for st in streams[:40]:
                    parsed = _parse_stremio_stream_item(st, addon_name, title_display, ep_tag, addon_rank=addon_rank, addon_id=addon_id)
                    if parsed:
                        results.append(parsed)
                if results:
                    break
            else:
                last_err = f"HTTP {resp.status_code}"
        except Exception as e:
            last_err = str(e)[:100]

    if results:
        with LATAM_ADDONS_CACHE_LOCK:
            if len(LATAM_ADDONS_CACHE) > 180:
                oldest = min(LATAM_ADDONS_CACHE.items(), key=lambda kv: kv[1][0])[0]
                LATAM_ADDONS_CACHE.pop(oldest, None)
            LATAM_ADDONS_CACHE[ck] = (now, results)

    SOURCE_DIAG.record(f"🧩 {addon_name}", ok_http or bool(results), (time.time() - t0) * 1000, len(results), "" if (ok_http or results) else last_err)
    return [dict(x) for x in results]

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

def _nyaa_fetch_one(domain, q_enc):
    url = f"{domain}/?page=rss&q={q_enc}&c=1_0&f=0&s=seeders&o=desc"
    t0 = time.time()
    try:
        getter = scraper.get if "nyaa.media" in domain else SESSION.get
        resp = getter(url, headers=HEADERS, timeout=3.0)
        if resp.status_code == 200 and "<item>" in resp.text:
            MIRROR_BENCH.record_ok(domain, (time.time() - t0) * 1000.0)
            return re.findall(r'<item>(.*?)</item>', resp.text, re.DOTALL)
        MIRROR_BENCH.record_fail(domain)
    except Exception:
        MIRROR_BENCH.record_fail(domain)
    return []

def _nyaa_fetch_rss(q_str):
    q_enc = urllib.parse.quote(q_str)
    ranked = MIRROR_BENCH.rank(NYAA_MIRRORS)
    futs = [GLOBAL_EXECUTOR.submit(_nyaa_fetch_one, d, q_enc) for d in ranked[:3]]
    try:
        for fut in concurrent.futures.as_completed(futs, timeout=3.6):
            try:
                items = fut.result()
                if items:
                    return items
            except Exception:
                pass
    except Exception:
        pass
    if len(ranked) > 3:
        return _nyaa_fetch_one(ranked[3], q_enc)
    return []

def search_nyaa(query_en, *args, meta=None):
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
        m_info = meta if (isinstance(meta, dict) and meta.get('found')) else get_movie_metadata(base_q)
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
    if req_s is not None and req_e is not None:
        ep_query = f"{search_title} {req_e:02d}" if req_s == 1 else f"{search_title} {req_s} {req_e:02d}"
        f_base = GLOBAL_EXECUTOR.submit(_nyaa_fetch_rss, search_title)
        f_ep = GLOBAL_EXECUTOR.submit(_nyaa_fetch_rss, ep_query)
        for f_n in (f_base, f_ep):
            try:
                raw_items.extend(f_n.result(timeout=4.2) or [])
            except Exception:
                pass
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
            pass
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

def _fetch_tmdb_suggest_cached(q_lower):
    _ck = f"tmdb_suggest:{q_lower}"
    _c = kop_cache_get(_ck, max_age_seconds=1800)
    if _c is not None:
        return tuple(_c)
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

        _out = (movies_series + actors)[:9]
        if _out:
            kop_cache_set(_ck, _out)
        return tuple(_out)

    except Exception as e:
        print(f"[Suggest error] {e}")
    return tuple()

def _fetch_actor_data_cached(person_id):
    _ck = f"tmdb_actor:{person_id}"
    _c = kop_cache_get(_ck, max_age_seconds=3600)
    if _c and isinstance(_c, dict) and _c.get("person"):
        return _c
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
        
        _res = {
            "person": {
                "name": name,
                "avatar": avatar,
                "department": department
            },
            "items": items[:90]
        }
        if items:
            kop_cache_set(_ck, _res)
        return _res
    except Exception as e:
        print(f"[Actor error] {e}")
        return {"person": {"name": "Actor", "avatar": "", "department": "Actuación"}, "items": tuple()}


def _fetch_actor_filmography_cached(person_id):
    return list(_fetch_actor_data_cached(person_id).get("items", tuple()))


VAULT_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kop_vault_cache_full.json")
VAULT_SEEDS_FILE = os.path.expanduser("~/kop_vault_seeds.json")
VAULT_MEM_LIST = []

def _init_vault_mem():
 global VAULT_MEM_LIST
 if os.path.exists(VAULT_CACHE_FILE):
  try:
   with open(VAULT_CACHE_FILE, "r", encoding="utf-8") as _vf:
     VAULT_MEM_LIST = json.load(_vf)
   if len(VAULT_MEM_LIST) > 200: return
  except Exception: pass
 if os.path.exists(VAULT_SEEDS_FILE):
  with open(VAULT_SEEDS_FILE, "r", encoding="utf-8") as _sf:
    seeds = json.load(_sf)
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
 with open(VAULT_SEEDS_FILE, "r", encoding="utf-8") as _sf:
    seeds = json.load(_sf)
 list(GLOBAL_EXECUTOR.map(_resolve_one_vault, enumerate(seeds)))
 try:
  with open(VAULT_CACHE_FILE, "w", encoding="utf-8") as _vf:
     json.dump(VAULT_MEM_LIST, _vf, ensure_ascii=False)
 except Exception: pass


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



def fetch_cached_subtitle_bytes(sub_path):
    """Download and extract .srt subtitle bytes with persistent SQLite blob cache."""
    cache_k = f"sub:{sub_path}"
    cached_blob = blob_cache_get(cache_k, max_age=86400 * 7)
    if cached_blob:
        try:
            meta_len = int.from_bytes(cached_blob[:4], "big")
            fname = cached_blob[4:4 + meta_len].decode("utf-8", errors="ignore") or "subtitulo_es.srt"
            return fname, cached_blob[4 + meta_len:]
        except Exception:
            pass

    if sub_path.startswith(("http://", "https://")) and not sub_path.lower().endswith(".zip"):
        sr = SESSION.get(sub_path, headers=HEADERS, timeout=8)
        if sr.status_code == 200 and sr.content:
            fname = "subtitulo_es.srt"
            fb = fname.encode("utf-8")
            blob_cache_set(cache_k, len(fb).to_bytes(4, "big") + fb + sr.content)
            return fname, sr.content
        return None, None

    full_url = urllib.parse.urljoin("https://yts-subs.com/", sub_path)
    resp = SESSION.get(full_url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=6)
    if resp.status_code == 200:
        m = re.search(r'data-link=[\'"]([^\'"]+)[\'"]', resp.text)
        if m:
            dl_url = base64.b64decode(m.group(1)).decode("utf-8")
            zip_resp = SESSION.get(dl_url, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=10)
            if zip_resp.status_code == 200:
                zf = zipfile.ZipFile(io.BytesIO(zip_resp.content))
                srt_names = [n for n in zf.namelist() if n.lower().endswith(".srt")]
                if srt_names:
                    chosen = next(
                        (n for n in srt_names if any(w in n.lower() for w in ("spa", "esp", "spanish", "castellano"))),
                        srt_names[0],
                    )
                    srt_bytes = zf.read(chosen)
                    out_filename = os.path.basename(chosen)
                    if not out_filename.lower().endswith(".srt"):
                        out_filename += ".srt"
                    fb = out_filename.encode("utf-8")
                    blob_cache_set(cache_k, len(fb).to_bytes(4, "big") + fb + srt_bytes)
                    return out_filename, srt_bytes
    return None, None
