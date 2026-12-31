import glob
import json
import os
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KEYS_OUT = os.path.join(BASE_DIR, "kop_keys.json")
KEY_NAMES = ("TMDB_API_KEY", "REAL_DEBRID_API_KEY", "GROQ_API_KEY", "GROQ_MODEL")


def find_candidate_sources():
    cands = []
    baks = sorted(glob.glob(os.path.join(BASE_DIR, "backups", "app.py.bak.*")), reverse=True)
    cands.extend(baks)
    for p in (
        os.path.join(BASE_DIR, "app.py"),
        os.path.expanduser("~/kop-repo/app.py"),
    ):
        if os.path.exists(p):
            cands.append(p)
    return cands


def migrate():
    if os.path.exists(KEYS_OUT):
        try:
            with open(KEYS_OUT, "r", encoding="utf-8") as f:
                existing = json.load(f)
            if existing.get("REAL_DEBRID_API_KEY") and existing.get("TMDB_API_KEY"):
                print("✅ kop_keys.json ya existe y contiene tus claves.")
                return
        except Exception:
            pass

    found = {}
    for src in find_candidate_sources():
        try:
            with open(src, "r", encoding="utf-8", errors="ignore") as f:
                txt = f.read()
        except Exception:
            continue
        for name in KEY_NAMES:
            if name in found:
                continue
            m = re.search(
                rf'^{name}\s*=\s*(?:os\.environ\.get\([^,]+,\s*)?["\']([^"\']+)["\']',
                txt,
                re.M,
            )
            if m and m.group(1) and not m.group(1).startswith("MY_"):
                found[name] = m.group(1)
        if "TMDB_API_KEY" in found and "REAL_DEBRID_API_KEY" in found:
            break

    if found:
        with open(KEYS_OUT, "w", encoding="utf-8") as f:
            json.dump(found, f, indent=2)
        print(f"🔑 Claves migradas a {KEYS_OUT}: {', '.join(found.keys())}")
    else:
        print("⚠️ No se encontraron claves previas; agrega tus claves en kop_keys.json si hace falta.")


if __name__ == "__main__":
    migrate()
