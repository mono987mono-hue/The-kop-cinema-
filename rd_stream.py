from collections import OrderedDict
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse

from flask import Response, jsonify, redirect, render_template, request, send_from_directory

from config import (
    BLOCKED_HASHES,
    HEADERS,
    RD_STREAMS,
    RD_STREAMS_LOCK,
    REAL_DEBRID_API_KEY,
    SAFE_HASHES,
    SESSION,
    STREAM_LOCK,
    STREAM_SESSIONS,
    TRACKERS,
    _find_free_port,
    cache_lock,
    get_node_script_path,
    normalize_p2p_magnet,
    sanitize_magnet,
    save_cache,
)
from scrapers import (
    _pick_rd_link,
    _select_rd_file_ids,
    extract_magnet_from_detail,
    is_hash_or_magnet_infringing,
)


def _rd_get_stream(key):
    with RD_STREAMS_LOCK:
        return RD_STREAMS.get(key)


def _rd_set_stream(key, val):
    with RD_STREAMS_LOCK:
        if key in RD_STREAMS:
            RD_STREAMS.pop(key, None)
        elif len(RD_STREAMS) >= 120:
            RD_STREAMS.pop(next(iter(RD_STREAMS)), None)
        RD_STREAMS[key] = val


def rd_download():
    hash_val = request.args.get("hash", "").lower().strip()
    mag = request.args.get("magnet", "").strip()
    if not hash_val and not mag:
        return "Falta parámetro hash o magnet", 400

    target_magnet = mag or f"magnet:?xt=urn:btih:{hash_val}{TRACKERS}"

    if is_hash_or_magnet_infringing(hash_val, target_magnet):
        return render_template("blocked.html")

    ep_hint = request.args.get("ep", "").strip() or target_magnet
    headers = {"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"}

    try:
        add_resp = SESSION.post(
            "https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
            headers=headers,
            data={"magnet": target_magnet},
            timeout=8,
        )

        if add_resp.status_code in (403, 451, 400):
            try:
                err_data = add_resp.json()
                if err_data.get("error") == "infringing_file" or err_data.get("error_code") == 35:
                    if hash_val:
                        with cache_lock:
                            BLOCKED_HASHES.add(hash_val)
                        save_cache()
                    return render_template("blocked.html")
            except Exception:
                pass

        if add_resp.status_code in (200, 201):
            t_id = add_resp.json().get("id")
            pre_info = {}
            try:
                pi_r = SESSION.get(
                    f"https://api.real-debrid.com/rest/1.0/torrents/info/{t_id}",
                    headers=headers,
                    timeout=6,
                )
                if pi_r.status_code == 200:
                    pre_info = pi_r.json()
            except Exception:
                pass
            sel_ids = _select_rd_file_ids(pre_info.get("files", []), ep_hint, -1)
            sel_r = SESSION.post(
                f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{t_id}",
                headers=headers,
                data={"files": sel_ids},
                timeout=8,
            )
            if sel_r.status_code not in (200, 202, 204) and sel_ids != "all":
                SESSION.post(
                    f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{t_id}",
                    headers=headers,
                    data={"files": "all"},
                    timeout=8,
                )
            info_resp = SESSION.get(
                f"https://api.real-debrid.com/rest/1.0/torrents/info/{t_id}",
                headers=headers,
                timeout=8,
            )
            if info_resp.status_code == 200:
                info_data = info_resp.json()
                links = info_data.get("links", [])
                if info_data.get("status") == "downloaded" and links:
                    unres_resp = SESSION.post(
                        "https://api.real-debrid.com/rest/1.0/unrestrict/link",
                        headers=headers,
                        data={"link": _pick_rd_link(info_data, ep_hint)},
                        timeout=8,
                    )
                    if unres_resp.status_code in (403, 451):
                        return render_template("blocked.html")
                    if unres_resp.status_code == 200:
                        dl = unres_resp.json().get("download")
                        if dl:
                            return redirect(dl)
    except Exception as e:
        print(f"[RD Download Error] {e}")

    return redirect(target_magnet)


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
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            text=True,
            bufsize=1,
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
        STREAM_SESSIONS[sid] = {
            "process": proc,
            "magnet": magnet,
            "started": time.time(),
            "file_url": file_url,
        }

    def _pw(u_loc):
        try:
            with SESSION.get(u_loc, headers={"Range": "bytes=0-524287"}, stream=True, timeout=6) as r:
                for _ in r.iter_content(chunk_size=65536):
                    break
        except Exception:
            pass

    threading.Thread(target=_pw, args=(file_url.replace(host_ip, "127.0.0.1"),), daemon=True).start()
    return jsonify({"session_id": sid, "url": file_url})


def rd_stream():
    magnet = request.args.get("magnet", "").strip()
    hv = request.args.get("hash", "").lower().strip()
    if not magnet and not hv:
        return jsonify({"error": "Falta enlace magnet"}), 400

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
        if em:
            ep = em.group(1).lower()
    rk = f"{h}_f{f_idx}" if f_idx >= 0 else (f"{h}_{ep}" if ep else h)
    host_base = f"http://{request.host}" if request.host else "http://127.0.0.1:5000"

    if not list_only:
        cached_stream = _rd_get_stream(rk)
        if cached_stream:
            return jsonify(
                {"url": f"{host_base}/rd_proxy/{rk}.mkv", "direct_url": cached_stream["url"]}
            )

    headers = {"Authorization": f"Bearer {REAL_DEBRID_API_KEY}"}

    add_r = SESSION.post(
        "https://api.real-debrid.com/rest/1.0/torrents/addMagnet",
        headers=headers,
        data={"magnet": tm},
        timeout=6,
    )
    if add_r.status_code in (401, 403):
        return jsonify({"error": "Token de Real-Debrid inválido o expirado. Revisa tu cuenta."}), 403
    if add_r.status_code not in (200, 201):
        return jsonify({"error": f"Error Real-Debrid al añadir ({add_r.status_code})"}), 500

    tid = add_r.json().get("id")
    if not tid:
        return jsonify({"error": "No se obtuvo ID del torrent en Real-Debrid"}), 500

    deadline = time.time() + 18
    selected = False
    fu = ""

    while time.time() < deadline:
        try:
            info_r = SESSION.get(
                f"https://api.real-debrid.com/rest/1.0/torrents/info/{tid}",
                headers=headers,
                timeout=8,
            )
            if info_r.status_code == 200:
                info = info_r.json()
                st = info.get("status")

                if st == "waiting_files_selection" and not selected:
                    if list_only:
                        # Return file list directly without even forcing RD to download all episodes
                        all_files = [
                            f for f in info.get("files", [])
                            if str(f.get("path", "")).lower().endswith((".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".webm"))
                        ] or info.get("files", [])
                        return jsonify(
                            {
                                "files": [
                                    {
                                        "idx": i,
                                        "name": os.path.basename(f.get("path", f"Video {i+1}")),
                                        "size": f"{f.get('bytes', 0) / (1024 ** 2):.0f} MB",
                                    }
                                    for i, f in enumerate(all_files[:60])
                                ]
                            }
                        )
                    sel_ids = _select_rd_file_ids(info.get("files", []), ep or tm, f_idx)
                    sel_resp = SESSION.post(
                        f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{tid}",
                        headers=headers,
                        data={"files": sel_ids},
                        timeout=8,
                    )
                    if sel_resp.status_code not in (200, 202, 204) and sel_ids != "all":
                        SESSION.post(
                            f"https://api.real-debrid.com/rest/1.0/torrents/selectFiles/{tid}",
                            headers=headers,
                            data={"files": "all"},
                            timeout=8,
                        )
                    selected = True

                links = info.get("links", [])
                if st == "downloaded" and links:
                    if list_only:
                        sel = [f for f in info.get("files", []) if f.get("selected")]
                        return jsonify(
                            {
                                "files": [
                                    {
                                        "idx": i,
                                        "name": os.path.basename(f.get("path", f"Video {i+1}")),
                                        "size": f"{f.get('bytes', 0) / (1024 ** 2):.0f} MB",
                                    }
                                    for i, f in enumerate(sel[:60])
                                ]
                            }
                        )

                    chosen = _pick_rd_link(info, ep or tm, f_idx)
                    unres = SESSION.post(
                        "https://api.real-debrid.com/rest/1.0/unrestrict/link",
                        headers=headers,
                        data={"link": chosen},
                        timeout=6,
                    )
                    if unres.status_code == 200:
                        fu = unres.json().get("download", "")
                        break
                elif st in ("magnet_error", "error", "virus", "dead"):
                    return jsonify({"error": f"Real-Debrid reportó error en el torrent: {st}"}), 500
                elif st == "downloading" and not info.get("progress"):
                    time.sleep(0.8)
        except Exception:
            pass
        time.sleep(0.55)

    if not fu:
        return (
            jsonify(
                {
                    "error": "Este archivo específico no está en caché instantáneo de Real-Debrid. Elige otra opción de la lista."
                }
            ),
            504,
        )

    _rd_set_stream(rk, {"url": fu, "started": time.time()})
    return jsonify({"url": f"{host_base}/rd_proxy/{rk}.mkv", "direct_url": fu})


def rd_proxy(filename):
    low = filename.lower()
    if low.endswith((".srt", ".ass", ".vtt", ".ssa")):
        return "Subtitle no soportado", 404
    m = re.search(r"([a-z0-9]{32,40})", low)
    if not m:
        return "Hash invalido", 404
    h = m.group(1)
    base_k = low[:-4] if low.endswith(".mkv") else h
    e = _rd_get_stream(base_k) or _rd_get_stream(h)
    if not e:
        return "No encontrado", 404
    ru = e["url"]
    h_req = {
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "*/*",
    }
    rng = request.headers.get("Range")
    if rng:
        h_req["Range"] = rng
    try:
        r = SESSION.get(ru, headers=h_req, stream=True, timeout=30, allow_redirects=True)
    except Exception as ex:
        return "Error RD: " + str(ex), 500

    def gen():
        try:
            for chunk in r.iter_content(chunk_size=262144):
                if chunk:
                    yield chunk
        except Exception:
            pass
        finally:
            try:
                r.close()
            except Exception:
                pass

    hdrs = {"Content-Type": r.headers.get("Content-Type", "video/x-matroska"), "Accept-Ranges": "bytes"}
    if "Content-Length" in r.headers:
        hdrs["Content-Length"] = r.headers["Content-Length"]
    if "Content-Range" in r.headers:
        hdrs["Content-Range"] = r.headers["Content-Range"]
    return Response(gen(), status=r.status_code, headers=hdrs, direct_passthrough=True)


# ---------------------------------------------------------------------------
# Per-session FFmpeg state + LRU probe cache (supports multi-tab safely)
# ---------------------------------------------------------------------------
TV_SESSIONS_LOCK = threading.Lock()
TV_SESSIONS = OrderedDict()
MAX_TV_SESSIONS = 6

PROBE_CACHE_LOCK = threading.Lock()
PROBE_LRU_CACHE = OrderedDict()
MAX_PROBE_CACHE = 40
PROBE_CACHE_TTL = 1800


IMAGE_SUB_CODECS = ("hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvb_subtitle", "xsub", "vobsub")
NATIVE_AUDIO_CODECS = ("aac", "mp3", "opus", "vorbis", "flac", "mp4a")
MP4_UNSUPPORTED_VCODECS = ("vp8", "theora", "wmv1", "wmv2", "wmv3", "vc1", "mpeg2video", "msmpeg4v3", "rv40")
CINEMA_AUDIO_FILTER = "aformat=channel_layouts=stereo,acompressor=threshold=0.125:ratio=2.4:attack=15:release=180:makeup=1.45:knee=3,alimiter=limit=0.95:attack=5:release=50:level=0"


def _classify_lang(lang_code, title_meta=""):
    lc = re.sub(r"[^a-z0-9\-_]", "", str(lang_code or "").lower())
    tm = str(title_meta or "").lower()
    blob_raw = f" {lc} {tm} "
    # Normalize hyphens/underscores/dots/slashes so es_419, es-mx, es-la, es_es, en_us match cleanly
    blob = re.sub(r"[\-_./()\[\],:|]+", " ", blob_raw)

    is_commentary = bool(re.search(
        r"\b(commentary|comentarios?|director'?s?\s+commentary|audio\s+description|descripcion\s+de\s+audio|descripción\s+de\s+audio|visually\s+impaired|descriptive)\b",
        blob,
    ))
    pen = 10 if is_commentary else 0

    has_lat = bool(re.search(
        r"\b(lat|latino|latam|latinoamerica|latinoamérica|latinoamericano|latin\s+america|latin|419|mx|mex|mexico|méxico|es\s+419|es\s+mx|es\s+la|es\s+lat|es\s+ar|es\s+co|es\s+cl|es\s+pe|es\s+us|spa\s+lat|spa\s+mx|spa\s+419|spanish\s+latin|espanol\s+latino|español\s+latino|hispano)\b",
        blob,
    ))
    has_cast = bool(re.search(
        r"\b(castellano|castilian|cast|espana|españa|spain|iberico|ibérico|european\s+spanish|es\s+es|spa\s+es)\b",
        blob,
    ))
    has_spa = has_cast or bool(re.search(
        r"\b(spa|esn|esp|es|spanish|espanol|español)\b",
        blob,
    ))
    has_eng = bool(re.search(
        r"\b(eng|en|english|ingles|inglés|en\s+us|en\s+gb|us\s+english|uk\s+english)\b",
        blob,
    ))
    has_jpn = bool(re.search(r"\b(jpn|jap|ja|japanese|japones|japonés)\b", blob))
    has_por = bool(re.search(r"\b(por|pt|pt\s+br|portuguese|portugues|portugués|brazilian|brasil)\b", blob))
    has_fra = bool(re.search(r"\b(fra|fre|fr|french|frances|francés)\b", blob))
    has_ita = bool(re.search(r"\b(ita|it|italian|italiano)\b", blob))
    has_ger = bool(re.search(r"\b(ger|deu|de|german|aleman|alemán)\b", blob))
    has_kor = bool(re.search(r"\b(kor|ko|korean|coreano)\b", blob))
    has_rus = bool(re.search(r"\b(rus|ru|russian|ruso)\b", blob))

    suf = " (Com.)" if is_commentary else ""
    if has_lat and not has_cast:
        return "🇲🇽 Español Latino" + suf, (not is_commentary), 0 + pen
    if has_cast:
        return "🇪🇸 Castellano" + suf, (not is_commentary), 1 + pen
    if has_spa:
        return "🇪🇸 Español" + suf, (not is_commentary), 2 + pen
    if has_eng:
        return "🇬🇧 Inglés" + suf, False, 3 + pen
    if has_jpn:
        return "🇯🇵 Japonés" + suf, False, 4 + pen
    if has_por:
        return "🇧🇷 Portugués" + suf, False, 4 + pen
    if has_fra:
        return "🇫🇷 Francés" + suf, False, 4 + pen
    if has_ita:
        return "🇮🇹 Italiano" + suf, False, 4 + pen
    if has_ger:
        return "🇩🇪 Alemán" + suf, False, 4 + pen
    if has_kor:
        return "🇰🇷 Coreano" + suf, False, 4 + pen
    if has_rus:
        return "🇷🇺 Ruso" + suf, False, 4 + pen
    if lc and lc not in ("und", "unk", "unknown"):
        return f"🌐 {lc.upper()}{suf}", False, 5 + pen
    return ("" if not is_commentary else "🎙️ Comentarios"), False, 6 + pen


def _format_sub_codec(codec_name):
    cn = str(codec_name or "").strip().lower()
    if any(k in cn for k in ("pgs",)):
        return "PGS", True
    if any(k in cn for k in ("dvd", "vobsub")):
        return "DVD", True
    if any(k in cn for k in ("dvb", "xsub")):
        return "IMG", True
    if cn in ("subrip", "srt"):
        return "SRT", False
    if cn in ("ass", "ssa"):
        return "ASS", False
    if cn == "webvtt":
        return "VTT", False
    if cn in ("mov_text", "tx3g"):
        return "TX3G", False
    if cn:
        return cn.upper()[:6], False
    return "TXT", False


def _compute_direct_compat(vcodec, format_name, tracks):
    vc = str(vcodec or "").strip().lower()
    fm = str(format_name or "").strip().lower()
    v_ok = (not vc) or (vc in ("h264", "avc", "avc1", "hevc", "h265", "vp8", "vp9", "av1"))
    f_ok = (not fm) or any(k in fm for k in ("mp4", "mov", "webm", "matroska"))
    return bool(v_ok and f_ok)


def _probe_cache_get(url):
    if not url:
        return None
    now = time.time()
    with PROBE_CACHE_LOCK:
        entry = PROBE_LRU_CACHE.get(url)
        if not entry:
            return None
        if (now - entry.get("ts", 0)) > PROBE_CACHE_TTL:
            PROBE_LRU_CACHE.pop(url, None)
            return None
        PROBE_LRU_CACHE.move_to_end(url)
        return dict(entry["data"])


def _probe_cache_set(url, data, source_tag="ffmpeg"):
    if not url or not isinstance(data, dict):
        return
    if not data.get("tracks") and not data.get("duration") and not data.get("mkv_subs"):
        return
    with PROBE_CACHE_LOCK:
        existing = (PROBE_LRU_CACHE.get(url) or {}).get("data") or {}
        if existing.get("probed_by") == "ffprobe" and source_tag != "ffprobe":
            # Never overwrite a full ffprobe scan with a partial ffmpeg stderr parse
            if len(data.get("tracks") or []) <= len(existing.get("tracks") or []) and len(data.get("mkv_subs") or []) <= len(existing.get("mkv_subs") or []):
                return
        snap = dict(data)
        snap["probed_by"] = source_tag
        PROBE_LRU_CACHE[url] = {"ts": time.time(), "data": snap}
        PROBE_LRU_CACHE.move_to_end(url)
        while len(PROBE_LRU_CACHE) > MAX_PROBE_CACHE:
            PROBE_LRU_CACHE.popitem(last=False)


def _kill_proc(p):
    if p and p.poll() is None:
        try:
            p.kill()
            p.wait(timeout=1)
        except Exception:
            pass


def _get_tv_session(sid=None):
    key = re.sub(r"[^a-zA-Z0-9_-]", "", str(sid or "default"))[:32] or "default"
    now = time.time()
    with TV_SESSIONS_LOCK:
        for k in list(TV_SESSIONS.keys()):
            if k != key and (now - TV_SESSIONS[k]["updated_at"]) > 10800:
                old = TV_SESSIONS.pop(k, None)
                if old:
                    _kill_proc(old.get("ff_proc"))
                    _kill_proc(old.get("aud_proc"))
                    _kill_proc(old.get("dir_sub_proc"))
                    tv_hls_cleanup(old)
        sess = TV_SESSIONS.get(key)
        if not sess:
            sess = {
                "sid": key,
                "lock": threading.Lock(),
                "gen": 0,
                "sub_gen": 0,
                "ff_proc": None,
                "aud_proc": None,
                "dir_sub_proc": None,
                "vtt_lines": ["WEBVTT\n\n"],
                "probe": {
                    "url": "",
                    "ext_url": "",
                    "duration": 0,
                    "audios": 1,
                    "tracks": [],
                    "mkv_subs": [],
                    "vcodec": "",
                    "hdr_type": "",
                    "bit_depth": 8,
                    "format_name": "",
                    "direct_compat": True,
                    "probed_by": "",
                    "active_s": -1,
                    "sub_ss": 0,
                    "sub_abs": True,
                    "remux_ss": 0.0,
                    "remux_gen": 0,
                },
                "updated_at": now,
            }
            TV_SESSIONS[key] = sess
            while len(TV_SESSIONS) > MAX_TV_SESSIONS:
                _, evicted = TV_SESSIONS.popitem(last=False)
                _kill_proc(evicted.get("ff_proc"))
                _kill_proc(evicted.get("aud_proc"))
                _kill_proc(evicted.get("dir_sub_proc"))
                tv_hls_cleanup(evicted)
        else:
            sess["updated_at"] = now
            TV_SESSIONS.move_to_end(key)
        return sess


def _req_sid():
    return request.args.get("sid", "").strip() or "default"


def _resolve_mkv_url(u):
    if not u:
        return ""
    if "/tv_direct?" in u and "u=" in u:
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
            if qs.get("u"):
                u = qs["u"][0]
        except Exception:
            pass
    if "/latam_stream/video.mp4?u=" in u:
        try:
            return urllib.parse.unquote(u.split("?u=", 1)[1].split("&")[0])
        except Exception:
            pass
    m = re.search(r"/rd_proxy/([a-z0-9_]+)\.mkv", u, re.I)
    if m:
        rk = m.group(1).lower()
        e = _rd_get_stream(rk) or _rd_get_stream(rk.split("_")[0])
        if e and e.get("url"):
            return e["url"]
    elif u.startswith("http://") and ":5000/" not in u:
        return re.sub(r"^http://[^:/]+:", "http://127.0.0.1:", u)
    return u


def _read_sub_pipe(fd_r, sess, expected_sub_gen):
    try:
        with os.fdopen(fd_r, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                with sess["lock"]:
                    if sess.get("sub_gen") != expected_sub_gen:
                        break
                    sess["vtt_lines"].append(ln)
    except Exception:
        pass


def _merge_probe_into_session(
    sess, u, dur=0, tracks=None, mkv_subs=None, vcodec="", format_name="",
    source_tag="ffmpeg", hdr_type="", bit_depth=0, intro=None, outro=None,
):
    with sess["lock"]:
        p = sess["probe"]
        same_url = (p.get("url") == u)
        already_ffprobe = same_url and (p.get("probed_by") == "ffprobe")

        if not same_url:
            p["url"] = u
            p["ext_url"] = u
            p["duration"] = 0
            p["tracks"] = []
            p["audios"] = 1
            p["mkv_subs"] = []
            p["vcodec"] = ""
            p["hdr_type"] = ""
            p["bit_depth"] = 8
            p["format_name"] = ""
            p["probed_by"] = ""
            p["intro"] = None
            p["outro"] = None
        elif u and not p.get("ext_url"):
            p["ext_url"] = u

        if dur and dur > 0:
            p["duration"] = round(dur)
        if vcodec and (not p.get("vcodec") or source_tag == "ffprobe"):
            p["vcodec"] = vcodec.lower()
        if hdr_type and (not p.get("hdr_type") or source_tag == "ffprobe"):
            p["hdr_type"] = hdr_type
        if bit_depth and (not p.get("bit_depth") or p.get("bit_depth", 8) <= 8 or source_tag == "ffprobe"):
            p["bit_depth"] = int(bit_depth)
        if format_name and (not p.get("format_name") or source_tag == "ffprobe"):
            p["format_name"] = format_name.lower()

        if tracks:
            if not already_ffprobe or source_tag == "ffprobe" or len(tracks) > len(p.get("tracks") or []):
                p["tracks"] = tracks
                p["audios"] = len(tracks)

        if mkv_subs is not None:
            if not already_ffprobe or source_tag == "ffprobe" or len(mkv_subs) > len(p.get("mkv_subs") or []):
                p["mkv_subs"] = mkv_subs

        if intro is not None and (not p.get("intro") or source_tag == "ffprobe"):
            p["intro"] = intro
        if outro is not None and (not p.get("outro") or source_tag == "ffprobe"):
            p["outro"] = outro

        if source_tag == "ffprobe" or not p.get("probed_by"):
            p["probed_by"] = source_tag

        p["direct_compat"] = _compute_direct_compat(p.get("vcodec", ""), p.get("format_name", ""), p.get("tracks") or [])
        probe_snap = dict(p)

    _probe_cache_set(u, probe_snap, source_tag=source_tag)
    return probe_snap


def _parse_ffmpeg_stderr(proc, u, s_idx, sess):
    buf = []
    parsed = False
    try:
        for line in iter(proc.stderr.readline, b""):
            if not parsed:
                txt = line.decode("utf-8", errors="replace")
                buf.append(txt)
                if "Output #0" in txt or "Stream mapping:" in txt or "Press [q]" in txt or len(buf) > 4000:
                    parsed = True
                    info = "".join(buf)
                    dm = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info)
                    dur = round(int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3))) if dm else 0

                    vcodec = ""
                    hdr_type = ""
                    bit_depth = 8
                    fmt_name = ""
                    fm = re.search(r"Input #0,\s*([^,\r\n]+)", info)
                    if fm:
                        fmt_name = fm.group(1).strip().lower()

                    chunks = re.split(r"Stream #0:", info)[1:]
                    tracks, mkv_subs, ai, si = [], [], 0, 0
                    for chunk in chunks:
                        first_line = chunk.splitlines()[0] if chunk.splitlines() else ""
                        if "Video:" in first_line and not vcodec:
                            vm = re.search(r"Video:\s*([a-zA-Z0-9_]+)", first_line)
                            if vm:
                                vcodec = vm.group(1).lower()
                            fl_low = chunk.lower()
                            if "dovi" in fl_low or "dolby vision" in fl_low:
                                hdr_type = "DV"
                            elif "smpte2084" in fl_low or "pq" in fl_low:
                                hdr_type = "HDR10"
                            elif "arib-std-b67" in fl_low or "hlg" in fl_low:
                                hdr_type = "HLG"
                            elif "bt2020" in fl_low:
                                hdr_type = "HDR"
                            if re.search(r"10le|10be|p010|main 10", fl_low):
                                bit_depth = 10
                        elif "Audio:" in first_line:
                            lang_m = re.search(r"^\d+(?:\[[^\]]+\])?\(([^)]+)\)", first_line)
                            lang_raw = lang_m.group(1) if lang_m else ""
                            if not lang_raw:
                                meta_lang = re.search(r"language\s*:\s*([a-zA-Z0-9\-]+)", chunk, re.I)
                                if meta_lang:
                                    lang_raw = meta_lang.group(1)
                            tm = re.search(r"title\s*:\s*([^\r\n]+)", chunk, re.I)
                            t_meta = tm.group(1).strip() if tm else ""

                            cm = re.search(r"Audio:\s*([a-zA-Z0-9_]+)", first_line)
                            acodec = cm.group(1).lower() if cm else ""
                            ch_lbl = "7.1" if "7.1" in first_line else ("5.1" if "5.1" in first_line else ("2.0" if "stereo" in first_line else ""))

                            lang_lbl, is_lat, prio = _classify_lang(lang_raw, t_meta)
                            if not lang_lbl:
                                lang_lbl = t_meta[:20] if t_meta else f"Audio {ai + 1}"
                            elif t_meta and t_meta.lower() not in lang_lbl.lower():
                                lang_lbl = f"{lang_lbl} · {t_meta[:16]}"
                            tech = " ".join(x for x in (acodec.upper(), ch_lbl) if x)
                            full_lbl = f"{lang_lbl} ({tech})" if tech else lang_lbl

                            tracks.append({
                                "idx": ai,
                                "lang": full_lbl,
                                "codec": acodec,
                                "channels": ch_lbl or "2.0",
                                "native_ok": acodec in NATIVE_AUDIO_CODECS,
                                "title": t_meta[:30],
                                "is_latino": is_lat,
                                "prio": prio,
                            })
                            ai += 1
                        elif "Subtitle:" in first_line:
                            lang_m = re.search(r"^\d+(?:\[[^\]]+\])?\(([^)]+)\)", first_line)
                            lang_raw = lang_m.group(1) if lang_m else ""
                            if not lang_raw:
                                meta_lang = re.search(r"language\s*:\s*([a-zA-Z0-9\-]+)", chunk, re.I)
                                if meta_lang:
                                    lang_raw = meta_lang.group(1)
                            tm = re.search(r"title\s*:\s*([^\r\n]+)", chunk, re.I)
                            t_meta = tm.group(1).strip() if tm else ""
                            sm = re.search(r"Subtitle:\s*([a-zA-Z0-9_]+)", first_line)
                            scodec = sm.group(1).lower() if sm else ""
                            c_lbl, is_img = _format_sub_codec(scodec)
                            lang_lbl, _, prio = _classify_lang(lang_raw, t_meta)
                            base_lbl = lang_lbl or (t_meta[:22] if t_meta else f"Subtítulo #{si + 1}")
                            if lang_lbl and t_meta and t_meta.lower() not in lang_lbl.lower():
                                base_lbl = f"{lang_lbl} · {t_meta[:18]}"
                            mkv_subs.append({
                                "idx": si,
                                "lang": lang_raw.upper() or "UND",
                                "title": t_meta[:30],
                                "codec": scodec,
                                "codec_label": c_lbl,
                                "is_image": is_img,
                                "label": f"{base_lbl} [{c_lbl}]",
                                "prio": prio + (10 if is_img else 0),
                            })
                            si += 1

                    mkv_subs.sort(key=lambda x: (x.get("prio", 9), x.get("idx", 0)))
                    _merge_probe_into_session(
                        sess, u, dur=dur, tracks=tracks, mkv_subs=mkv_subs,
                        vcodec=vcodec, format_name=fmt_name, source_tag="ffmpeg",
                        hdr_type=hdr_type, bit_depth=bit_depth,
                    )
    except Exception as e:
        print("[Parse FFmpeg Error]", e)


def _extract_intro_from_chapters(chapters, dur=0):
    intro = None
    outro = None
    if not isinstance(chapters, list):
        return intro, outro
    intro_re = re.compile(r"\b(intro|opening|op|op\s*\d+|recap|previously|title\s*seq|opening\s*credits|cr[eé]ditos\s*iniciales|pr[oó]logo|tema\s*inicial|cabecera)\b", re.I)
    outro_re = re.compile(r"\b(outro|ending|ed|ed\s*\d+|credits|end\s*credits|cr[eé]ditos|cierre)\b", re.I)
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        tags = ch.get("tags") or {}
        title = str(tags.get("title") or tags.get("TITLE") or "").strip()
        if not title:
            continue
        try:
            st = float(ch.get("start_time") or 0)
            en = float(ch.get("end_time") or 0)
        except Exception:
            continue
        span = en - st
        if span < 12 or span > 260:
            continue
        if not intro and st < 600 and intro_re.search(title):
            intro = {"start": round(st, 1), "end": round(en, 1), "source": "mkv", "label": title[:28]}
        elif not outro and (not dur or st > dur * 0.65) and outro_re.search(title):
            outro = {"start": round(st, 1), "end": round(en, 1), "source": "mkv", "label": title[:28]}
    return intro, outro


def _run_ffprobe_json(u, timeout=12):
    cmd = [
        "ffprobe", "-v", "quiet",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-user_agent", HEADERS["User-Agent"],
        "-rw_timeout", "10000000",
        "-analyzeduration", "2500000", "-probesize", "4000000",
        "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", u,
    ]
    pr = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if pr.returncode == 0 and pr.stdout:
        return json.loads(pr.stdout)
    return None


def tv_probe():
    sess = _get_tv_session(_req_sid())
    raw_u = request.args.get("u", "").strip()
    force = request.args.get("force", "") in ("1", "true", "yes")
    u = _resolve_mkv_url(raw_u) if raw_u else sess["probe"].get("url", "")
    if u:
        cached = None if force else _probe_cache_get(u)
        if cached and cached.get("probed_by") == "ffprobe":
            with sess["lock"]:
                sess["probe"].update({
                    "url": u,
                    "ext_url": u,
                    "duration": cached.get("duration", 0),
                    "audios": cached.get("audios", 1),
                    "tracks": cached.get("tracks", []),
                    "mkv_subs": cached.get("mkv_subs", []),
                    "vcodec": cached.get("vcodec", ""),
                    "hdr_type": cached.get("hdr_type", ""),
                    "bit_depth": cached.get("bit_depth", 8),
                    "format_name": cached.get("format_name", ""),
                    "direct_compat": cached.get("direct_compat", True),
                    "intro": cached.get("intro"),
                    "outro": cached.get("outro"),
                    "probed_by": "ffprobe",
                })
                out = dict(sess["probe"])
                out["cached"] = True
            return jsonify(out)

        try:
            jd = _run_ffprobe_json(u, timeout=12)
            if jd:
                fmt = jd.get("format") or {}
                dur = float(fmt.get("duration") or 0)
                fmt_name = str(fmt.get("format_name") or "").lower()
                vcodec = ""
                hdr_type = ""
                bit_depth = 8
                tracks = []
                mkv_subs = []
                ai = 0
                si = 0
                for st in jd.get("streams") or []:
                    ctype = st.get("codec_type")
                    tags = st.get("tags") or {}
                    disp = st.get("disposition") or {}
                    lang_raw = (tags.get("language") or tags.get("LANGUAGE") or "").strip()
                    title_m = (tags.get("title") or tags.get("TITLE") or "").strip()
                    codec_n = (st.get("codec_name") or "").lower()

                    if ctype == "video" and not vcodec and not disp.get("attached_pic"):
                        vcodec = codec_n
                        ct = str(st.get("color_transfer") or "").lower()
                        cp = str(st.get("color_primaries") or "").lower()
                        pf = str(st.get("pix_fmt") or "").lower()
                        sd_str = " ".join(
                            str(sd.get("side_data_type") or "")
                            for sd in (st.get("side_data_list") or [])
                            if isinstance(sd, dict)
                        ).lower()
                        if "dovi" in sd_str or "dolby vision" in sd_str:
                            hdr_type = "DV"
                        elif "smpte2084" in ct:
                            hdr_type = "HDR10"
                        elif "arib-std-b67" in ct:
                            hdr_type = "HLG"
                        elif "bt2020" in cp:
                            hdr_type = "HDR"
                        if re.search(r"10|12|p010", pf) or str(st.get("bits_per_raw_sample") or "") in ("10", "12"):
                            bit_depth = 10
                    elif ctype == "audio":
                        channels = st.get("channels") or 2
                        ch_layout = (st.get("channel_layout") or "").strip()
                        ch_lbl = "7.1" if (channels >= 8 or "7.1" in ch_layout) else ("5.1" if (channels == 6 or "5.1" in ch_layout) else "2.0")
                        lang_lbl, is_lat, prio = _classify_lang(lang_raw, title_m)
                        if not lang_lbl:
                            lang_lbl = title_m[:22] if title_m else f"Audio {ai + 1}"
                        elif title_m and title_m.lower() not in lang_lbl.lower():
                            lang_lbl = f"{lang_lbl} · {title_m[:18]}"
                        tech = " ".join(x for x in (codec_n.upper(), ch_lbl) if x)
                        full_lbl = f"{lang_lbl} ({tech})" if tech else lang_lbl
                        tracks.append({
                            "idx": ai,
                            "lang": full_lbl,
                            "codec": codec_n,
                            "channels": ch_lbl,
                            "native_ok": codec_n in NATIVE_AUDIO_CODECS,
                            "title": title_m[:30],
                            "is_latino": is_lat,
                            "is_default": bool(disp.get("default")),
                            "prio": prio,
                        })
                        ai += 1
                    elif ctype == "subtitle":
                        c_lbl, is_img = _format_sub_codec(codec_n)
                        lang_lbl, _, prio = _classify_lang(lang_raw, title_m)
                        base_lbl = lang_lbl or (title_m[:22] if title_m else f"Subtítulo #{si + 1}")
                        if lang_lbl and title_m and title_m.lower() not in lang_lbl.lower():
                            base_lbl = f"{lang_lbl} · {title_m[:18]}"
                        forced_tag = " Forz." if disp.get("forced") else ""
                        mkv_subs.append({
                            "idx": si,
                            "lang": (lang_raw or "und").upper(),
                            "title": title_m[:30],
                            "codec": codec_n,
                            "codec_label": c_lbl,
                            "is_image": is_img,
                            "is_forced": bool(disp.get("forced")),
                            "label": f"{base_lbl}{forced_tag} [{c_lbl}]",
                            "prio": prio + (10 if is_img else 0) + (2 if disp.get("forced") else 0),
                        })
                        si += 1

                mkv_subs.sort(key=lambda x: (x.get("prio", 9), x.get("idx", 0)))
                ch_intro, ch_outro = _extract_intro_from_chapters(jd.get("chapters") or [], dur=dur)
                _merge_probe_into_session(
                    sess, u, dur=dur, tracks=tracks, mkv_subs=mkv_subs,
                    vcodec=vcodec, format_name=fmt_name, source_tag="ffprobe",
                    hdr_type=hdr_type, bit_depth=bit_depth,
                    intro=ch_intro, outro=ch_outro,
                )
        except Exception as e:
            print("[ffprobe warn]", e)

    with sess["lock"]:
        if u and not sess["probe"].get("ext_url"):
            sess["probe"]["ext_url"] = u
        return jsonify(dict(sess["probe"]))


def tv_live_state():
    sess = _get_tv_session(_req_sid())
    with sess["lock"]:
        p = sess["probe"]
        return jsonify({
            "sid": sess["sid"],
            "ext_url": p.get("ext_url", ""),
            "duration": p.get("duration", 0),
            "audios": p.get("audios", 1),
            "tracks": p.get("tracks", []),
            "mkv_subs": p.get("mkv_subs", []),
            "vcodec": p.get("vcodec", ""),
            "hdr_type": p.get("hdr_type", ""),
            "bit_depth": p.get("bit_depth", 8),
            "format_name": p.get("format_name", ""),
            "direct_compat": p.get("direct_compat", True),
            "probed_by": p.get("probed_by", ""),
            "active_s": p.get("active_s", -1),
            "sub_ss": p.get("sub_ss", 0),
            "sub_abs": bool(p.get("sub_abs", True)),
            "remux_ss": round(float(p.get("remux_ss", 0.0) or 0.0), 3),
            "remux_gen": int(p.get("remux_gen", 0) or 0),
            "vtt": "".join(list(sess["vtt_lines"])) if len(sess["vtt_lines"]) > 1 else "",
        })


def tv_direct():
    """Clean HTTP Range proxy for Direct mode (handles redirects, headers, and byte-range seeking)."""
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u)
    if not u:
        return "Falta URL", 400
    h_req = {
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "*/*",
    }
    rng = request.headers.get("Range")
    if rng:
        h_req["Range"] = rng

    if request.method == "HEAD":
        try:
            r = SESSION.head(u, headers=h_req, timeout=(8, 12), allow_redirects=True)
            if r.status_code >= 400:
                r = SESSION.get(u, headers={**h_req, "Range": "bytes=0-0"}, stream=True, timeout=(8, 12), allow_redirects=True)
                r.close()
            ctype = r.headers.get("Content-Type", "video/mp4" if ".mp4" in u.lower() else "video/x-matroska")
            hdrs = {"Content-Type": ctype, "Accept-Ranges": "bytes", "Cache-Control": "no-store"}
            if "Content-Length" in r.headers and r.status_code == 200:
                hdrs["Content-Length"] = r.headers["Content-Length"]
            elif "Content-Range" in r.headers and "/" in r.headers["Content-Range"]:
                tot = r.headers["Content-Range"].split("/")[-1].strip()
                if tot.isdigit():
                    hdrs["Content-Length"] = tot
            return Response(b"", status=200, headers=hdrs)
        except Exception as ex:
            return "Error Direct HEAD: " + str(ex), 502

    try:
        r = SESSION.get(u, headers=h_req, stream=True, timeout=(10, 30), allow_redirects=True)
    except Exception as ex:
        return "Error Direct: " + str(ex), 502

    def gen():
        try:
            for chunk in r.iter_content(chunk_size=262144):
                if chunk:
                    yield chunk
        except Exception:
            pass
        finally:
            try:
                r.close()
            except Exception:
                pass

    default_mime = "video/mp4" if ".mp4" in u.lower() else ("video/webm" if ".webm" in u.lower() else "video/x-matroska")
    ctype = r.headers.get("Content-Type", default_mime)
    if "octet-stream" in ctype.lower():
        ctype = default_mime
    hdrs = {"Content-Type": ctype, "Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    if "Content-Length" in r.headers:
        hdrs["Content-Length"] = r.headers["Content-Length"]
    if "Content-Range" in r.headers:
        hdrs["Content-Range"] = r.headers["Content-Range"]
    return Response(gen(), status=r.status_code, headers=hdrs, direct_passthrough=True)


def tv_direct_sub():
    sess = _get_tv_session(_req_sid())
    u = _resolve_mkv_url(request.args.get("u", "").strip())
    s_idx = int(request.args.get("s", 0))
    ss = max(0.0, float(request.args.get("ss", 0)))
    if not u:
        return jsonify({"ok": False})

    # Reject image-based subtitles cleanly with helpful metadata
    with sess["lock"]:
        for sub_it in sess["probe"].get("mkv_subs") or []:
            if sub_it.get("idx") == s_idx and sub_it.get("is_image"):
                return jsonify({"ok": False, "is_image": True, "msg": f"Pista en formato imagen ({sub_it.get('codec_label', 'PGS')}): ábrelo en VLC / Just Player o elige un .SRT"})
        _kill_proc(sess.get("dir_sub_proc"))
        sess["dir_sub_proc"] = None
        sess["sub_gen"] = sess.get("sub_gen", 0) + 1
        my_sub_gen = sess["sub_gen"]
        sess["vtt_lines"].clear()
        sess["vtt_lines"].append("WEBVTT\n\n")
        sess["probe"]["active_s"] = s_idx
        sess["probe"]["sub_ss"] = ss
        sess["probe"]["sub_abs"] = True

    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "info",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-user_agent", HEADERS["User-Agent"],
    ]
    if not is_local_p2p:
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "3", "-rw_timeout", "15000000"]
    cmd += ["-analyzeduration", "2500000", "-probesize", "4000000"]
    if not is_local_p2p:
        cmd += ["-re"]
    if ss > 0:
        cmd += ["-ss", f"{ss:.2f}", "-copyts"]
    cmd += ["-i", u]
    if s_idx >= 0:
        sub_r, sub_w = os.pipe()
        cmd += [
            "-vn", "-an", "-map", f"0:s:{s_idx}", "-c:s", "webvtt",
            "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, pass_fds=(sub_w,))
        os.close(sub_w)
        threading.Thread(target=_read_sub_pipe, args=(sub_r, sess, my_sub_gen), daemon=True).start()
    else:
        cmd += ["-vn", "-an", "-f", "null", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    with sess["lock"]:
        sess["dir_sub_proc"] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx, sess), daemon=True).start()
    return jsonify({"ok": True, "sid": sess["sid"], "sub_abs": True})


def tv_audio():
    req_fmt = request.args.get("fmt", "").strip().lower()
    out_mime = "audio/mpeg" if req_fmt == "mp3" else "audio/aac"
    if request.method == "HEAD":
        return Response(b"", status=200, mimetype=out_mime, headers={"Cache-Control": "no-store", "Accept-Ranges": "none"})
    sess = _get_tv_session(_req_sid())
    u = _resolve_mkv_url(request.args.get("u", "").strip())
    a_idx = int(request.args.get("a", 0))
    ss = max(0.0, float(request.args.get("ss", 0)))
    if not u:
        return "Falta URL", 400
    with sess["lock"]:
        _kill_proc(sess.get("aud_proc"))
        sess["aud_proc"] = None
    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-user_agent", HEADERS["User-Agent"],
    ]
    if is_local_p2p and ss <= 0:
        cmd += ["-seekable", "0"]
    elif not is_local_p2p:
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "3", "-rw_timeout", "15000000"]
    cmd += ["-analyzeduration", "1500000", "-probesize", "2000000", "-fflags", "+discardcorrupt"]
    if ss > 0:
        cmd += ["-ss", f"{ss:.3f}"]
    if req_fmt == "mp3":
        cmd_mp3 = cmd + ["-i", u, "-vn", "-sn", "-map", f"0:a:{a_idx}?", "-c:a", "libmp3lame", "-ac", "2", "-ar", "44100", "-b:a", "192k", "-f", "mp3", "pipe:1"]
        cmd_aac = cmd + ["-i", u, "-vn", "-sn", "-map", f"0:a:{a_idx}?", "-c:a", "aac", "-profile:a", "aac_low", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-f", "adts", "pipe:1"]
        try:
            proc = subprocess.Popen(cmd_mp3, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
            with sess["lock"]:
                sess["aud_proc"] = proc
            first_chunk = proc.stdout.read(4096)
            if not first_chunk:
                _kill_proc(proc)
                out_mime = "audio/aac"
                proc = subprocess.Popen(cmd_aac, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
                with sess["lock"]:
                    sess["aud_proc"] = proc
                first_chunk = proc.stdout.read(4096)
        except Exception as ex:
            return "Err: " + str(ex), 500
    else:
        cmd += ["-i", u, "-vn", "-sn", "-map", f"0:a:{a_idx}?", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-af", CINEMA_AUDIO_FILTER, "-f", "adts", "pipe:1"]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
            with sess["lock"]:
                sess["aud_proc"] = proc
            first_chunk = proc.stdout.read(4096)
        except Exception as ex:
            return "Err: " + str(ex), 500

    def gen():
        try:
            if first_chunk:
                yield first_chunk
            while True:
                c = proc.stdout.read(65536)
                if not c:
                    break
                yield c
        finally:
            _kill_proc(proc)
            with sess["lock"]:
                if sess.get("aud_proc") is proc:
                    sess["aud_proc"] = None

    return Response(gen(), mimetype=out_mime, headers={"Cache-Control": "no-store", "Accept-Ranges": "none"}, direct_passthrough=True)


def _read_pts_pipe(fd_r, sess, expected_gen, fallback_ss, done_ev):
    tb_num, tb_den = 1.0, 1000.0
    actual_ss = None
    try:
        with os.fdopen(fd_r, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                s = ln.strip()
                if not s:
                    continue
                if s.startswith("#tb 0:"):
                    m_tb = re.search(r"#tb\s+0:\s*(\d+)\s*/\s*(\d+)", s)
                    if m_tb:
                        tb_num = float(m_tb.group(1))
                        tb_den = max(1.0, float(m_tb.group(2)))
                elif not s.startswith("#"):
                    parts = [p.strip() for p in s.split(",")]
                    if len(parts) >= 3:
                        try:
                            pts_val = int(parts[2])
                            cand = pts_val * (tb_num / tb_den)
                            if cand >= 0 and (fallback_ss <= 0 or abs(cand - fallback_ss) <= 30.0):
                                actual_ss = round(cand, 3)
                        except Exception:
                            pass
                    break
    except Exception:
        pass
    finally:
        if actual_ss is not None:
            with sess["lock"]:
                if sess.get("gen") == expected_gen:
                    sess["probe"]["remux_ss"] = actual_ss
                    sess["probe"]["remux_gen"] = expected_gen
        done_ev.set()


def tv_remux():
    if request.method == "HEAD":
        return Response(b"", status=200, mimetype="video/mp4", headers={"Cache-Control": "no-store", "Accept-Ranges": "none"})

    sess = _get_tv_session(_req_sid())
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u)
    a_idx = int(request.args.get("a", 0))
    s_idx = int(request.args.get("s", -1))
    ss = max(0.0, float(request.args.get("ss", 0)))
    req_fmt = request.args.get("fmt", "").strip().lower()
    req_vtrans = request.args.get("vtrans", "").strip().lower()
    req_tv_profile = request.args.get("tv_profile", "").strip() == "1"
    req_acodec = request.args.get("acodec", "").strip().lower()
    if not u:
        return "Falta URL", 400

    known_vcodec = ""
    sub_is_image = False
    with sess["lock"]:
        sess["gen"] = sess.get("gen", 0) + 1
        my_gen = sess["gen"]
        _kill_proc(sess.get("ff_proc"))
        sess["ff_proc"] = None
        if sess["probe"].get("url") != u:
            sess["sub_gen"] = sess.get("sub_gen", 0) + 1
            sess["vtt_lines"].clear()
            sess["vtt_lines"].append("WEBVTT\n\n")
            cached_p = _probe_cache_get(u)
            if cached_p:
                sess["probe"].update({
                    "url": u,
                    "ext_url": u,
                    "duration": cached_p.get("duration", 0),
                    "audios": cached_p.get("audios", 1),
                    "tracks": cached_p.get("tracks", []),
                    "mkv_subs": cached_p.get("mkv_subs", []),
                    "vcodec": cached_p.get("vcodec", ""),
                    "hdr_type": cached_p.get("hdr_type", ""),
                    "bit_depth": cached_p.get("bit_depth", 8),
                    "format_name": cached_p.get("format_name", ""),
                    "direct_compat": cached_p.get("direct_compat", True),
                    "probed_by": cached_p.get("probed_by", ""),
                    "active_s": s_idx,
                    "sub_ss": ss,
                    "sub_abs": True,
                })
            else:
                sess["probe"].update({
                    "url": u,
                    "ext_url": u,
                    "duration": 0,
                    "audios": 1,
                    "tracks": [],
                    "mkv_subs": [],
                    "vcodec": "",
                    "hdr_type": "",
                    "bit_depth": 8,
                    "format_name": "",
                    "direct_compat": True,
                    "probed_by": "",
                    "active_s": s_idx,
                    "sub_ss": ss,
                    "sub_abs": True,
                })
        sess["probe"]["remux_ss"] = round(ss, 3)
        sess["probe"]["remux_gen"] = my_gen
        known_vcodec = (sess["probe"].get("vcodec") or "").lower()
        if s_idx >= 0:
            for sub_it in sess["probe"].get("mkv_subs") or []:
                if sub_it.get("idx") == s_idx and sub_it.get("is_image"):
                    sub_is_image = True
                    break
            if sub_is_image:
                s_idx = -1
            else:
                _kill_proc(sess.get("dir_sub_proc"))
                sess["dir_sub_proc"] = None
                sess["sub_gen"] = sess.get("sub_gen", 0) + 1
                sess["vtt_lines"].clear()
                sess["vtt_lines"].append("WEBVTT\n\n")
                sess["probe"]["active_s"] = s_idx
                sess["probe"]["sub_ss"] = ss
                sess["probe"]["sub_abs"] = (not req_tv_profile)
        my_sub_gen = sess.get("sub_gen", 0)

    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    base = [
        "ffmpeg", "-hide_banner", "-loglevel", "info",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-user_agent", HEADERS["User-Agent"],
    ]
    if is_local_p2p and ss <= 0:
        base += ["-seekable", "0"]
    elif not is_local_p2p:
        base += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "3", "-rw_timeout", "15000000"]
    if req_tv_profile:
        base += ["-analyzeduration", "2000000", "-probesize", "3000000", "-fflags", "+genpts+discardcorrupt"]
        if ss > 0:
            base += ["-ss", f"{ss:.2f}"]
        base += ["-i", u]
    else:
        base += ["-thread_queue_size", "1024", "-analyzeduration", "2500000", "-probesize", "3500000", "-fflags", "+discardcorrupt"]
        if ss > 0:
            base += ["-noaccurate_seek", "-ss", f"{ss:.2f}", "-copyts"]
        base += ["-i", u]

    ua_str = request.headers.get("User-Agent", "")
    is_chromium_mobile_or_desktop = bool(
        re.search(r"Chrome|Chromium|Edg|SamsungBrowser", ua_str, re.I)
        and not re.search(r"iPhone|iPad|iPod|CriOS|Firefox", ua_str, re.I)
    )
    if req_tv_profile:
        use_mp4 = (req_fmt != "mkv") and (req_vtrans == "h264" or (known_vcodec not in MP4_UNSUPPORTED_VCODECS))
    elif req_fmt == "mp4":
        use_mp4 = True
    elif req_fmt == "mkv":
        use_mp4 = False
    elif is_chromium_mobile_or_desktop:
        # Chromium plays native Matroska clusters frame-by-frame without 20-60MB fMP4 GOP stalls or 1/16000 fps mangling
        use_mp4 = False
    else:
        use_mp4 = (req_vtrans == "h264" or (known_vcodec not in MP4_UNSUPPORTED_VCODECS))

    is_hevc_hint = (known_vcodec in ("hevc", "h265")) or bool(
        not known_vcodec and re.search(r"(?:^|[^a-z0-9])(hevc|h\.?265|x265)(?:$|[^a-z0-9])", u, re.I)
    )

    def _build_va(as_mp4):
        if req_vtrans == "h264":
            va_args = [
                "-map", "0:V:0", "-map", f"0:a:{a_idx}?",
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-crf", "24", "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
                "-vf", "scale='min(1280,trunc(iw/2)*2)':-2",
            ]
        else:
            va_args = [
                "-map", "0:V:0", "-map", f"0:a:{a_idx}?", "-c:v", "copy",
            ]
            if as_mp4 and is_hevc_hint:
                va_args += ["-tag:v", "hvc1"]
        if req_tv_profile:
            # Tizen 4.0 (Chromium M56) isolated audio profile
            if req_acodec == "none":
                va_args = [x for x in va_args if not str(x).startswith("0:a:")]
                # remove the '-map' preceding '0:a:...'
                cleaned = []
                i = 0
                while i < len(va_args):
                    if va_args[i] == "-map" and (i + 1 >= len(va_args) or str(va_args[i + 1]).startswith("-")):
                        i += 1
                        continue
                    cleaned.append(va_args[i])
                    i += 1
                va_args = cleaned + ["-an", "-avoid_negative_ts", "make_zero", "-max_muxing_queue_size", "4096"]
            elif req_acodec == "mp3":
                va_args += [
                    "-c:a", "libmp3lame", "-ac", "2", "-ar", "44100", "-b:a", "192k",
                    "-avoid_negative_ts", "make_zero",
                    "-max_muxing_queue_size", "4096",
                ]
            else:
                va_args += [
                    "-c:a", "aac", "-profile:a", "aac_low", "-ac", "2", "-ar", "48000", "-b:a", "192k",
                    "-avoid_negative_ts", "make_zero",
                    "-max_muxing_queue_size", "4096",
                ]
            if req_fmt == "mpegts":
                va_args += ["-f", "mpegts", "-flush_packets", "1", "pipe:1"]
            elif as_mp4:
                va_args += [
                    "-f", "mp4",
                    "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                    "-flush_packets", "1", "pipe:1",
                ]
            else:
                va_args += ["-f", "matroska", "-flush_packets", "1", "pipe:1"]
            return va_args
        can_audio_copy = False
        sel_acodec = ""
        for tr in (sess["probe"].get("tracks") or []):
            if tr.get("idx") == a_idx:
                sel_acodec = str(tr.get("codec") or "").lower()
                sel_ch = str(tr.get("channels") or "").lower()
                if sel_acodec in ("aac", "mp4a", "opus") and sel_ch in ("2.0", "1.0", "mono", "stereo"):
                    if (not as_mp4) or (sel_acodec != "opus"):
                        can_audio_copy = True
                break
        if can_audio_copy:
            va_args += ["-c:a", "copy"]
        else:
            va_args += [
                "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k",
                "-af", CINEMA_AUDIO_FILTER,
            ]
        if ss > 0:
            va_args += ["-start_at_zero"]
        va_args += [
            "-avoid_negative_ts", "make_zero",
            "-max_muxing_queue_size", "4096",
        ]
        if as_mp4:
            va_args += [
                "-f", "mp4",
                "-movflags", "frag_keyframe+empty_moov+default_base_moof+omit_tfhd_offset",
                "pipe:1",
            ]
        else:
            va_args += [
                "-f", "matroska",
                "-live", "1",
                "-cluster_time_limit", "2000",
                "-cluster_size_limit", "4194304",
                "pipe:1",
            ]
        return va_args

    def _spawn(as_mp4, with_sub, with_pts=True):
        va = _build_va(as_mp4)
        extra_args = []
        pass_fds = []
        pts_ev = threading.Event()
        sub_r_fd = None
        pts_r_fd = None
        close_after = []

        if with_sub and s_idx >= 0:
            sub_r_fd, sub_w = os.pipe()
            pass_fds.append(sub_w)
            close_after.append(sub_w)
            extra_args += ["-map", f"0:s:{s_idx}?", "-c:s", "webvtt", "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}"]

        if with_pts:
            pts_r_fd, pts_w = os.pipe()
            pass_fds.append(pts_w)
            close_after.append(pts_w)
            extra_args += ["-map", "0:V:0", "-c:v", "copy", "-frames:v", "1", "-f", "framecrc", f"pipe:{pts_w}"]
        else:
            pts_ev.set()

        p = subprocess.Popen(
            base + va + extra_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=tuple(pass_fds),
            bufsize=0,
        )
        for fd in close_after:
            os.close(fd)
        if sub_r_fd is not None:
            threading.Thread(target=_read_sub_pipe, args=(sub_r_fd, sess, my_sub_gen), daemon=True).start()
        if pts_r_fd is not None:
            threading.Thread(target=_read_pts_pipe, args=(pts_r_fd, sess, my_gen, ss, pts_ev), daemon=True).start()
        return p, pts_ev

    need_pts_probe = (not req_tv_profile) and (ss > 0)
    proc, pts_ev = _spawn(use_mp4, s_idx >= 0, with_pts=need_pts_probe)
    with sess["lock"]:
        sess["ff_proc"] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx, sess), daemon=True).start()
    first_chunk = proc.stdout.read(16384)
    out_mime = "video/mp2t" if (req_tv_profile and req_fmt == "mpegts") else ("video/mp4" if use_mp4 else "video/x-matroska")

    if not first_chunk:
        _kill_proc(proc)
        with sess["lock"]:
            if sess.get("ff_proc") is proc:
                sess["ff_proc"] = None
            sess["probe"]["active_s"] = -1
        alt_mp4 = (not use_mp4) if not req_tv_profile else False
        proc, pts_ev = _spawn(alt_mp4, False, with_pts=need_pts_probe)
        with sess["lock"]:
            sess["ff_proc"] = proc
        threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, -1, sess), daemon=True).start()
        first_chunk = proc.stdout.read(16384)
        out_mime = "video/mp4" if alt_mp4 else "video/x-matroska"

    pts_ev.wait(timeout=0.15)
    with sess["lock"]:
        actual_ss = round(float(sess["probe"].get("remux_ss", ss) or 0.0), 3)

    # Decoupled 24 MB read-ahead pump so high-bitrate (>10 GB) Real-Debrid bursts never stall FFmpeg or Chrome
    chunk_q = queue.Queue(maxsize=96)
    stop_ev = threading.Event()

    def _pump_stdout():
        try:
            while not stop_ev.is_set():
                c = proc.stdout.read(262144)
                if not c:
                    break
                while not stop_ev.is_set():
                    try:
                        chunk_q.put(c, timeout=0.25)
                        break
                    except queue.Full:
                        continue
        except Exception:
            pass
        finally:
            try:
                chunk_q.put_nowait(None)
            except Exception:
                pass

    threading.Thread(target=_pump_stdout, daemon=True).start()

    def gen():
        try:
            if first_chunk:
                yield first_chunk
            while True:
                c = chunk_q.get()
                if c is None:
                    break
                yield c
        finally:
            stop_ev.set()
            _kill_proc(proc)
            with sess["lock"]:
                if sess.get("ff_proc") is proc:
                    sess["ff_proc"] = None
            while not chunk_q.empty():
                try:
                    chunk_q.get_nowait()
                except Exception:
                    break

    return Response(
        gen(),
        mimetype=out_mime,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Accept-Ranges": "none",
            "X-Accel-Buffering": "no",
            "X-Kop-Actual-SS": f"{actual_ss:.3f}",
        },
        direct_passthrough=True,
    )


# ==============================================================================
# ISOLATED SAMSUNG TV NATIVE HLS (.m3u8 + .ts) ENGINE (ZERO IMPACT ON MOBILE)
# ==============================================================================
HLS_ROOT_DIR = os.path.join(tempfile.gettempdir(), "kop_tv_hls")
HLS_DIRS = {}
HLS_DIRS_LOCK = threading.Lock()


def _purge_stale_hls_dirs():
    """Remove leftover HLS segment directories from prior server runs."""
    if os.path.isdir(HLS_ROOT_DIR):
        try:
            shutil.rmtree(HLS_ROOT_DIR, ignore_errors=True)
        except Exception:
            pass


_purge_stale_hls_dirs()


def tv_hls_cleanup(sess):
    """Stop any running TV HLS FFmpeg process and remove its temp segments."""
    old_proc = sess.get("hls_proc")
    old_dir = sess.get("hls_dir")
    old_hid = sess.get("hls_id")
    sess["hls_proc"] = None
    sess["hls_dir"] = None
    sess["hls_id"] = None
    if old_proc:
        _kill_proc(old_proc)
    if old_hid:
        with HLS_DIRS_LOCK:
            HLS_DIRS.pop(old_hid, None)
    if old_dir and os.path.isdir(old_dir):
        try:
            shutil.rmtree(old_dir, ignore_errors=True)
        except Exception:
            pass


def tv_hls_start():
    """Start an isolated HLS (.m3u8 + .ts) stream for Samsung Tizen 4.0 native decoder."""
    sess = _get_tv_session(_req_sid())
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u)
    a_idx = int(request.args.get("a", 0))
    s_idx = int(request.args.get("s", -1))
    ss = max(0.0, float(request.args.get("ss", 0)))
    req_vtrans = request.args.get("vtrans", "").strip().lower()
    if not u:
        return jsonify({"ok": False, "error": "Falta URL"}), 400

    hid = f"h_{int(time.time() * 1000)}_{os.getpid()}"
    out_dir = os.path.join(HLS_ROOT_DIR, hid)
    os.makedirs(out_dir, exist_ok=True)
    m3u8_path = os.path.join(out_dir, "index.m3u8")
    seg_pattern = os.path.join(out_dir, "seg_%05d.ts")

    with sess["lock"]:
        _kill_proc(sess.get("ff_proc"))
        sess["ff_proc"] = None
        _kill_proc(sess.get("aud_proc"))
        sess["aud_proc"] = None
        tv_hls_cleanup(sess)
        sess["gen"] = sess.get("gen", 0) + 1
        sess["probe"]["remux_ss"] = round(ss, 3)
        sub_is_image = False
        if s_idx >= 0:
            for sub_it in sess["probe"].get("mkv_subs") or []:
                if sub_it.get("idx") == s_idx and sub_it.get("is_image"):
                    sub_is_image = True
                    break
            if sub_is_image:
                s_idx = -1
            else:
                sess["sub_gen"] = sess.get("sub_gen", 0) + 1
                sess["vtt_lines"].clear()
                sess["vtt_lines"].append("WEBVTT\n\n")
                sess["probe"]["active_s"] = s_idx
                sess["probe"]["sub_ss"] = round(ss, 3)
                sess["probe"]["sub_abs"] = False
        my_sub_gen = sess.get("sub_gen", 0)

    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-user_agent", HEADERS["User-Agent"],
    ]
    if is_local_p2p and ss <= 0:
        cmd += ["-seekable", "0"]
    elif not is_local_p2p:
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "3", "-rw_timeout", "15000000"]
    cmd += ["-analyzeduration", "2000000", "-probesize", "3000000", "-fflags", "+genpts+discardcorrupt"]
    if ss > 0:
        cmd += ["-ss", f"{ss:.2f}"]
    cmd += ["-i", u, "-map", "0:V:0", "-map", f"0:a:{a_idx}?"]

    if req_vtrans == "h264":
        cmd += [
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-crf", "24", "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
            "-vf", "scale='min(1280,trunc(iw/2)*2)':-2",
            "-g", "48", "-sc_threshold", "0",
        ]
    else:
        cmd += ["-c:v", "copy"]

    cmd += [
        "-c:a", "aac", "-profile:a", "aac_low", "-ac", "2", "-ar", "48000", "-b:a", "192k",
        "-max_muxing_queue_size", "4096",
        "-f", "hls",
        "-hls_playlist_type", "event",
        "-start_number", "0",
        "-hls_init_time", "2",
        "-hls_time", "4",
        "-hls_list_size", "0",
        "-hls_flags", "independent_segments+temp_file",
        "-hls_segment_filename", seg_pattern,
        m3u8_path,
    ]

    pass_fds = []
    sub_r_fd = None
    sub_w = None
    if s_idx >= 0:
        sub_r_fd, sub_w = os.pipe()
        pass_fds.append(sub_w)
        cmd += ["-map", f"0:s:{s_idx}?", "-c:s", "webvtt", "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}"]

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=tuple(pass_fds),
        )
    except Exception as ex:
        if sub_w is not None:
            try: os.close(sub_w)
            except Exception: pass
        if sub_r_fd is not None:
            try: os.close(sub_r_fd)
            except Exception: pass
        shutil.rmtree(out_dir, ignore_errors=True)
        return jsonify({"ok": False, "error": str(ex)}), 500

    if sub_w is not None:
        try: os.close(sub_w)
        except Exception: pass
    if sub_r_fd is not None:
        threading.Thread(target=_read_sub_pipe, args=(sub_r_fd, sess, my_sub_gen), daemon=True).start()

    with sess["lock"]:
        sess["hls_proc"] = proc
        sess["hls_dir"] = out_dir
        sess["hls_id"] = hid
    with HLS_DIRS_LOCK:
        HLS_DIRS[hid] = out_dir

    # Wait up to 14s for FFmpeg to produce 2 playable .ts segments (or 1 after 4.5s)
    t_start = time.time()
    deadline = t_start + 14.0
    ready = False
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        if os.path.exists(m3u8_path):
            try:
                with open(m3u8_path, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                ts_cnt = txt.count(".ts")
                if ts_cnt >= 2 or (ts_cnt >= 1 and (time.time() - t_start) > 4.5):
                    ready = True
                    break
            except Exception:
                pass
        time.sleep(0.25)

    if not ready:
        err_txt = ""
        try:
            if proc.poll() is not None and proc.stderr:
                err_txt = proc.stderr.read().decode("utf-8", errors="ignore")[-240:]
        except Exception:
            pass
        with sess["lock"]:
            if sess.get("hls_proc") is proc:
                tv_hls_cleanup(sess)
        return jsonify({"ok": False, "error": err_txt or "Timeout iniciando HLS"}), 500

    return jsonify({"ok": True, "hid": hid, "m3u8": f"/tv_hls/{hid}/index.m3u8", "ss": round(ss, 2)})


def tv_hls_file(hid, fname):
    """Serve HLS .m3u8 playlist and .ts segments for Samsung TV."""
    if not re.match(r"^[a-zA-Z0-9_\-]+$", hid or "") or not re.match(r"^[a-zA-Z0-9_\-\.]+$", fname or ""):
        return "Bad request", 400
    with HLS_DIRS_LOCK:
        out_dir = HLS_DIRS.get(hid)
    if not out_dir or not os.path.isdir(out_dir):
        return "Not found", 404
    mime = "application/vnd.apple.mpegurl" if fname.endswith(".m3u8") else ("video/mp2t" if fname.endswith(".ts") else "application/octet-stream")
    resp = send_from_directory(out_dir, fname, mimetype=mime)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp

