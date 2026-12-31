from collections import OrderedDict
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse

from flask import Response, jsonify, redirect, render_template, request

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
            for chunk in r.iter_content(chunk_size=65536):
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


def _probe_cache_set(url, data):
    if not url or not isinstance(data, dict):
        return
    if not data.get("tracks") and not data.get("duration") and not data.get("mkv_subs"):
        return
    with PROBE_CACHE_LOCK:
        PROBE_LRU_CACHE[url] = {"ts": time.time(), "data": dict(data)}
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
        # Evict very old idle sessions (> 3h)
        for k in list(TV_SESSIONS.keys()):
            if k != key and (now - TV_SESSIONS[k]["updated_at"]) > 10800:
                old = TV_SESSIONS.pop(k, None)
                if old:
                    _kill_proc(old.get("ff_proc"))
                    _kill_proc(old.get("aud_proc"))
                    _kill_proc(old.get("dir_sub_proc"))
        sess = TV_SESSIONS.get(key)
        if not sess:
            sess = {
                "sid": key,
                "lock": threading.Lock(),
                "gen": 0,
                "ff_proc": None,
                "aud_proc": None,
                "dir_sub_proc": None,
                "vtt_lines": ["WEBVTT\n\n"],
                "probe": {
                    "url": "",
                    "duration": 0,
                    "audios": 1,
                    "tracks": [],
                    "mkv_subs": [],
                    "active_s": -1,
                    "sub_ss": 0,
                },
                "updated_at": now,
            }
            TV_SESSIONS[key] = sess
            while len(TV_SESSIONS) > MAX_TV_SESSIONS:
                _, evicted = TV_SESSIONS.popitem(last=False)
                _kill_proc(evicted.get("ff_proc"))
                _kill_proc(evicted.get("aud_proc"))
                _kill_proc(evicted.get("dir_sub_proc"))
        else:
            sess["updated_at"] = now
            TV_SESSIONS.move_to_end(key)
        return sess


def _req_sid():
    return request.args.get("sid", "").strip() or "default"


def _resolve_mkv_url(u):
    if not u:
        return ""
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


def _read_sub_pipe(fd_r, sess):
    try:
        with os.fdopen(fd_r, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                with sess["lock"]:
                    sess["vtt_lines"].append(ln)
    except Exception:
        pass


def _parse_ffmpeg_stderr(proc, u, s_idx, sess):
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
                    dur = round(int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3))) if dm else 0

                    chunks = re.split(r"Stream #0:", info)[1:]
                    tracks, mkv_subs, ai, si = [], [], 0, 0
                    for chunk in chunks:
                        first_line = chunk.splitlines()[0]
                        if "Audio:" in first_line or "Audio:" in chunk:
                            lang_m = re.search(r"^\d+(?:\[[^\]]+\])?\(([^)]+)\)", first_line)
                            lang = lang_m.group(1).upper() if lang_m else ""
                            if not lang:
                                meta_lang = re.search(r"language\s*:\s*([a-zA-Z]+)", chunk, re.I)
                                if meta_lang:
                                    lang = meta_lang.group(1).upper()
                            tm = re.search(r"title\s*:\s*([^\r\n]+)", chunk, re.I)
                            t_meta = tm.group(1).strip() if tm else ""

                            full_t = (t_meta + " " + lang).lower()
                            if any(w in full_t for w in ("lat", "419", "mex", "latino")):
                                lbl = "🇲🇽 Español Latino"
                            elif any(w in full_t for w in ("spa", "es", "esp", "castellano", "spanish")):
                                lbl = "🇪🇸 Español"
                            elif any(w in full_t for w in ("eng", "en", "english")):
                                lbl = "🇬🇧 Inglés"
                            elif lang:
                                lbl = f"🌐 {lang}"
                            else:
                                lbl = f"Audio {ai+1}"

                            if t_meta and lbl not in t_meta:
                                lbl += f" ({t_meta[:12]})"

                            tracks.append({"idx": ai, "lang": lbl, "is_latino": bool("Español" in lbl or "Latino" in lbl)})
                            ai += 1
                        elif "Subtitle:" in first_line or "Subtitle:" in chunk:
                            if not any(b in chunk.lower() for b in ("pgs", "dvd_subtitle", "dvb_subtitle", "xsub")):
                                mkv_subs.append({"idx": si, "lang": "SUB", "label": f"Sub {si+1}", "prio": 1})
                            si += 1

                    with sess["lock"]:
                        if dur > 0:
                            sess["probe"]["duration"] = dur
                        if tracks:
                            sess["probe"]["tracks"] = tracks
                            sess["probe"]["audios"] = len(tracks)
                        if mkv_subs:
                            sess["probe"]["mkv_subs"] = mkv_subs
                        sess["probe"]["url"] = u
                        probe_snap = dict(sess["probe"])
                    _probe_cache_set(u, probe_snap)
    except Exception as e:
        print("[Parse FFmpeg Error]", e)


def tv_probe():
    sess = _get_tv_session(_req_sid())
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u) if raw_u else sess["probe"].get("url", "")
    if u:
        cached = _probe_cache_get(u)
        if cached:
            with sess["lock"]:
                sess["probe"].update({
                    "url": u,
                    "duration": cached.get("duration", 0),
                    "audios": cached.get("audios", 1),
                    "tracks": cached.get("tracks", []),
                    "mkv_subs": cached.get("mkv_subs", []),
                })
                out = dict(sess["probe"])
                out["cached"] = True
            return jsonify(out)

        try:
            cmd = [
                "ffprobe", "-v", "quiet",
                "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
                "-headers", "User-Agent: " + HEADERS["User-Agent"] + "\r\nReferer: https://web.stremio.com/\r\nOrigin: https://web.stremio.com\r\n",
                "-analyzeduration", "3000000", "-probesize", "2500000",
                "-print_format", "json", "-show_format", "-show_streams", u,
            ]
            pr = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
            if pr.returncode == 0 and pr.stdout:
                jd = json.loads(pr.stdout)
                dur = float((jd.get("format") or {}).get("duration") or 0)
                tracks = []
                mkv_subs = []
                ai = 0
                si = 0
                for st in jd.get("streams") or []:
                    ctype = st.get("codec_type")
                    tags = st.get("tags") or {}
                    lang = (tags.get("language") or tags.get("LANGUAGE") or "und").upper()
                    title_m = (tags.get("title") or tags.get("TITLE") or "").strip()
                    codec_n = (st.get("codec_name") or "").upper()
                    channels = st.get("channels") or 2
                    ch_layout = (st.get("channel_layout") or "").strip()
                    ch_lbl = "5.1" if channels == 6 or "5.1" in ch_layout else ("7.1" if channels == 8 or "7.1" in ch_layout else "2.0")

                    if ctype == "audio":
                        lang_name = lang
                        if any(w in lang for w in ("SPA", "ESN", "ESP", "ES")):
                            lang_name = "Español Latino" if any(w in (title_m + " " + lang).lower() for w in ("lat", "419", "mx")) else "Español"
                        elif any(w in lang for w in ("ENG", "EN")):
                            lang_name = "Inglés"
                        elif any(w in lang for w in ("JAP", "JPN", "JA")):
                            lang_name = "Japonés"
                        elif any(w in lang for w in ("POR", "PT")):
                            lang_name = "Portugués"
                        elif any(w in lang for w in ("FRA", "FRE", "FR")):
                            lang_name = "Francés"
                        elif any(w in lang for w in ("ITA", "IT")):
                            lang_name = "Italiano"
                        elif any(w in lang for w in ("GER", "DEU", "DE")):
                            lang_name = "Alemán"

                        if title_m:
                            lbl = f"{title_m[:16]} ({ch_lbl})"
                        elif lang_name != "UND":
                            lbl = f"{lang_name} ({ch_lbl})"
                        else:
                            lbl = f"Audio {ai+1} ({codec_n} {ch_lbl})"

                        tracks.append({
                            "idx": ai,
                            "lang": lbl,
                            "is_latino": bool("Español" in lbl or "Latino" in lbl),
                        })
                        ai += 1
                    elif ctype == "subtitle":
                        if codec_n.lower() not in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"):
                            mkv_subs.append({
                                "idx": si,
                                "lang": lang,
                                "label": f"{title_m[:18] or lang} #{si+1}",
                                "prio": 1 if "SPA" in lang or "ES" in lang else 3,
                            })
                        si += 1

                with sess["lock"]:
                    if dur > 0:
                        sess["probe"]["duration"] = round(dur)
                    if tracks:
                        sess["probe"]["tracks"] = tracks
                        sess["probe"]["audios"] = len(tracks)
                    if mkv_subs:
                        sess["probe"]["mkv_subs"] = mkv_subs
                    sess["probe"]["url"] = u
                    probe_snap = dict(sess["probe"])
                _probe_cache_set(u, probe_snap)
        except Exception as e:
            print("[ffprobe warn]", e)

    with sess["lock"]:
        return jsonify(dict(sess["probe"]))


def tv_live_state():
    sess = _get_tv_session(_req_sid())
    with sess["lock"]:
        p = sess["probe"]
        return jsonify({
            "sid": sess["sid"],
            "duration": p.get("duration", 0),
            "audios": p.get("audios", 1),
            "tracks": p.get("tracks", []),
            "mkv_subs": p.get("mkv_subs", []),
            "active_s": p.get("active_s", -1),
            "sub_ss": p.get("sub_ss", 0),
            "vtt": "".join(list(sess["vtt_lines"])) if len(sess["vtt_lines"]) > 1 else "",
        })


def tv_direct_sub():
    sess = _get_tv_session(_req_sid())
    u = _resolve_mkv_url(request.args.get("u", "").strip())
    if ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u:
        return jsonify({"ok": True, "skipped_p2p": True})
    s_idx = int(request.args.get("s", 0))
    ss = float(request.args.get("ss", 0))
    if not u:
        return jsonify({"ok": False})
    with sess["lock"]:
        _kill_proc(sess.get("dir_sub_proc"))
        sess["vtt_lines"].clear()
        sess["vtt_lines"].append("WEBVTT\n\n")
        sess["probe"]["active_s"] = s_idx
        sess["probe"]["sub_ss"] = ss
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "info",
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4",
        "-analyzeduration", "4M", "-probesize", "5M",
    ]
    if ss > 0:
        cmd += ["-noaccurate_seek", "-ss", f"{ss:.2f}"]
    cmd += ["-i", u]
    if s_idx >= 0:
        sub_r, sub_w = os.pipe()
        cmd += [
            "-vn", "-an", "-map", f"0:s:{s_idx}", "-c:s", "webvtt",
            "-avoid_negative_ts", "disabled", "-muxdelay", "0", "-muxpreload", "0",
            "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, pass_fds=(sub_w,))
        os.close(sub_w)
        threading.Thread(target=_read_sub_pipe, args=(sub_r, sess), daemon=True).start()
    else:
        cmd += ["-vn", "-an", "-f", "null", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    with sess["lock"]:
        sess["dir_sub_proc"] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx, sess), daemon=True).start()
    return jsonify({"ok": True, "sid": sess["sid"]})


def tv_audio():
    sess = _get_tv_session(_req_sid())
    u = _resolve_mkv_url(request.args.get("u", "").strip())
    a_idx = int(request.args.get("a", 0))
    ss = float(request.args.get("ss", 0))
    if not u:
        return "Falta URL", 400
    with sess["lock"]:
        _kill_proc(sess.get("aud_proc"))
    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-user_agent", HEADERS["User-Agent"]]
    if is_local_p2p and ss <= 0:
        cmd += ["-seekable", "0"]
    else:
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4"]
    cmd += ["-analyzeduration", "1000000", "-probesize", "1500000", "-fflags", "+genpts+discardcorrupt+nobuffer"]
    if ss > 0:
        cmd += ["-ss", f"{ss:.3f}"]
    cmd += ["-i", u, "-vn", "-map", f"0:a:{a_idx}?", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k", "-af", "volume=1.6", "-f", "adts", "pipe:1"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=65536)
        with sess["lock"]:
            sess["aud_proc"] = proc
        first_chunk = proc.stdout.read(8192)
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

    return Response(gen(), mimetype="audio/aac", headers={"Cache-Control": "no-store"}, direct_passthrough=True)


def tv_remux():
    sess = _get_tv_session(_req_sid())
    raw_u = request.args.get("u", "").strip()
    u = _resolve_mkv_url(raw_u)
    a_idx = int(request.args.get("a", 0))
    s_idx = int(request.args.get("s", -1))
    ss = float(request.args.get("ss", 0))
    if not u:
        return "Falta URL", 400
    with sess["lock"]:
        sess["gen"] += 1
        _kill_proc(sess.get("ff_proc"))
        if sess["probe"].get("url") != u:
            sess["vtt_lines"].clear()
            sess["vtt_lines"].append("WEBVTT\n\n")
            cached_p = _probe_cache_get(u)
            if cached_p:
                sess["probe"].update({
                    "url": u,
                    "duration": cached_p.get("duration", 0),
                    "audios": cached_p.get("audios", 1),
                    "tracks": cached_p.get("tracks", []),
                    "mkv_subs": cached_p.get("mkv_subs", []),
                    "active_s": s_idx,
                    "sub_ss": ss,
                })
            else:
                sess["probe"].update({
                    "url": u,
                    "duration": 0,
                    "audios": 1,
                    "tracks": [],
                    "mkv_subs": [],
                    "active_s": s_idx,
                    "sub_ss": ss,
                })
        elif s_idx >= 0:
            sess["vtt_lines"].clear()
            sess["vtt_lines"].append("WEBVTT\n\n")
            sess["probe"]["active_s"] = s_idx
            sess["probe"]["sub_ss"] = ss

    is_local_p2p = ("127.0.0.1:" in u or "localhost:" in u) and ":5000" not in u
    base = [
        "ffmpeg", "-hide_banner", "-loglevel", "info",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-headers", "User-Agent: " + HEADERS["User-Agent"] + "\r\nReferer: https://web.stremio.com/\r\nOrigin: https://web.stremio.com\r\n",
    ]
    if is_local_p2p and ss <= 0:
        base += ["-seekable", "0"]
    else:
        base += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "4"]
    base += ["-analyzeduration", "1200000", "-probesize", "1500000", "-fflags", "+genpts+discardcorrupt+nobuffer"]
    if ss > 0:
        base += ["-noaccurate_seek", "-ss", f"{ss:.2f}"]
    base += ["-i", u]
    va = [
        "-map", "0:V:0", "-map", f"0:a:{a_idx}?", "-c:v", "copy",
        "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k",
        "-af", "volume=1.6,aresample=async=1", "-avoid_negative_ts", "make_zero",
        "-max_muxing_queue_size", "4096", "-f", "matroska", "-flush_packets", "1", "pipe:1",
    ]

    if s_idx >= 0:
        sub_r, sub_w = os.pipe()
        sub = [
            "-map", f"0:s:{s_idx}?", "-c:s", "webvtt",
            "-avoid_negative_ts", "disabled", "-muxdelay", "0", "-muxpreload", "0",
            "-flush_packets", "1", "-f", "webvtt", f"pipe:{sub_w}",
        ]
        proc = subprocess.Popen(base + va + sub, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(sub_w,), bufsize=65536)
        os.close(sub_w)
        threading.Thread(target=_read_sub_pipe, args=(sub_r, sess), daemon=True).start()
    else:
        proc = subprocess.Popen(base + va, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=65536)

    with sess["lock"]:
        sess["ff_proc"] = proc
    threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, s_idx, sess), daemon=True).start()
    first_chunk = proc.stdout.read(8192)
    out_mime = "video/x-matroska"

    if not first_chunk:
        _kill_proc(proc)
        with sess["lock"]:
            sess["probe"]["active_s"] = -1
        va_mkv = [
            "-map", "0:V:0", "-map", f"0:a:{a_idx}?", "-c:v", "copy",
            "-c:a", "aac", "-ac", "2", "-ar", "48000", "-b:a", "192k",
            "-f", "matroska", "-flush_packets", "1", "pipe:1",
        ]
        proc = subprocess.Popen(base + va_mkv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=65536)
        with sess["lock"]:
            sess["ff_proc"] = proc
        threading.Thread(target=_parse_ffmpeg_stderr, args=(proc, u, -1, sess), daemon=True).start()
        first_chunk = proc.stdout.read(8192)
        out_mime = "video/x-matroska"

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

    return Response(gen(), mimetype=out_mime, headers={"Cache-Control": "no-store"}, direct_passthrough=True)
