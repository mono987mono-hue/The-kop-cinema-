import os, re, glob, time, requests
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, APIC
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover

def encontrar_carpeta():
    candidatas = glob.glob("/storage/*-*/Mp3") + glob.glob("/storage/*-*/mp3") + ["/sdcard/Mp3"]
    for c in candidatas:
        if os.path.exists(c):
            return c
    return None

def limpiar_texto(texto):
    texto = re.sub(r'\[.*?\]|\(.*?\)', ' ', texto)
    texto = re.sub(r'[^\w\s&@#\'-]', ' ', texto)
    texto = re.sub(r'(?i)\b(con letra|letra|official|oficial|video|audio|lyrics|hd|hq|4k|music|sessions|ft|feat|prod)\b', ' ', texto)
    texto = texto.replace('_', ' ').replace('-', ' ').replace('@', '#')
    return ' '.join(texto.split())

def buscar_portada_hd(consulta):
    try:
        url = "https://itunes.apple.com/search"
        params = {"term": consulta, "media": "music", "entity": "song", "limit": 1}
        r = requests.get(url, params=params, timeout=10)
        datos = r.json()
        if datos.get("resultCount", 0) > 0:
            art_url = datos["results"][0].get("artworkUrl100", "")
            if art_url:
                url_hd = art_url.replace("100x100bb", "1000x1000bb")
                img_resp = requests.get(url_hd, timeout=10)
                if img_resp.status_code == 200:
                    return img_resp.content
    except Exception:
        pass
    return None

def procesar_m4a(ruta, consulta):
    audio = MP4(ruta)
    if audio.tags is None:
        audio.add_tags()
    img = buscar_portada_hd(consulta)
    if img:
        audio.tags['covr'] = [MP4Cover(img, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
        return "OK"
    return "NO_ENCONTRADO"

def procesar_mp3(ruta, consulta):
    audio = MP3(ruta, ID3=ID3)
    if audio.tags is None:
        audio.add_tags()
    img = buscar_portada_hd(consulta)
    if img:
        audio.tags.delall('APIC')
        audio.tags.add(APIC(encoding=3, mime='image/jpeg', type=3, desc='Cover', data=img))
        audio.save(v2_version=3)
        return "OK"
    return "NO_ENCONTRADO"

def main():
    carpeta = encontrar_carpeta()
    if not carpeta:
        print("No se detectó la carpeta Mp3 automáticamente.")
        return
    print(f"Carpeta detectada: {carpeta}\n")
    archivos = []
    for raiz, _, files in os.walk(carpeta):
        if "ringtone" in raiz.lower():
            continue
        for f in sorted(files):
            if f.lower().endswith(('.m4a', '.mp3', '.flac')):
                archivos.append(os.path.join(raiz, f))
    total = len(archivos)
    print(f"Procesando {total} canciones...\n")
    ok, fallidos = 0, 0
    for i, ruta in enumerate(archivos, 1):
        nombre = os.path.splitext(os.path.basename(ruta))[0]
        ext = os.path.splitext(ruta)[1].lower()
        consulta = limpiar_texto(nombre)
        try:
            if ext == '.m4a': res = procesar_m4a(ruta, consulta)
            elif ext == '.mp3': res = procesar_mp3(ruta, consulta)
            else: continue
            if res == "OK":
                ok += 1
                print(f"[{i}/{total}] Portada HD -> {nombre} (Buscado: '{consulta}')")
            else:
                fallidos += 1
                print(f"[{i}/{total}] Sin resultado -> {nombre} (Buscado: '{consulta}')")
            time.sleep(0.35)
        except PermissionError:
            print("\n[!] BLOQUEO DE ANDROID EN TARJETA SD DETECTADO.")
            print("Android no deja que Termux modifique archivos directo en la MicroSD.")
            print("Solución: Mueve temporalmente la carpeta 'Mp3' a tu Memoria Interna,")
            print("ejecuta este comando de nuevo y luego devuélvela a la Tarjeta SD.")
            return
        except Exception as e:
            fallidos += 1
            print(f"[{i}/{total}] Error en {nombre}: {e}")
    print(f"\nListo: {ok} canciones actualizadas en HD | {fallidos} no encontradas.")

if __name__ == "__main__":
    main()
