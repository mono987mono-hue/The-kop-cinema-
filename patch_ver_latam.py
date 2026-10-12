import os, re

FILE = os.path.expanduser("~/kopstream/app.py")
with open(FILE, "r", encoding="utf-8") as f:
    content = f.read()

# 1. Permitir que el menu acepte enlaces HTTP directos
content = content.replace(
    "if (!m || !m.startsWith('magnet:')) { alert('Sin magnet'); return; }",
    "if (!m) { alert('Sin enlace'); return; }"
)

# 2. Soporte instantaneo para VLC, Just Player y MX con URLs directas
old_st = "const st = document.getElementById('stream-modal-status');\n  st.textContent = streamUseRD ?"
new_st = """const st = document.getElementById('stream-modal-status');
  if (streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://')) {
    st.textContent = 'Abriendo en ' + player.toUpperCase() + '...';
    st.style.color = '#34d399';
    const isHttps = streamMagnet.startsWith('https://');
    const scheme = isHttps ? 'https' : 'http';
    const u = streamMagnet.replace(/^https?:\\/\\//, '');
    let it = '';
    if (player === 'vlc') {
      it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;package=org.videolan.vlc;end';
    } else if (player === 'just') {
      it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';package=com.brouken.player;end';
    } else if (player === 'mx') {
      it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=video/*;package=com.mxtech.videoplayer.ad;end';
    }
    setTimeout(function() {
      try { window.location.href = it; } catch(e) { window.location.href = streamMagnet; }
    }, 200);
    return;
  }
  st.textContent = streamUseRD ?"""
content = content.replace(old_st, new_st)

# 3. Detectar las URLs de Addon Latam para inyectarles el boton rojo "Ver"
old_card_m = """      const rd = card.querySelector('a[href^="/rd_download"]');
      if (rd) { try { m = new URLSearchParams(new URL(rd.href, location.origin).search).get('magnet') || ''; } catch(e){} }
    }
    if (!m) return;"""

new_card_m = """      const rd = card.querySelector('a[href^="/rd_download"]');
      if (rd) { try { m = new URLSearchParams(new URL(rd.href, location.origin).search).get('magnet') || ''; } catch(e){} }
    }
    if (!m) {
      const pl = card.querySelector('a[href*="/play?url="]');
      if (pl) {
        try {
          const uParam = new URL(pl.href, location.origin).searchParams.get('url');
          if (uParam) m = uParam;
        } catch(e){}
      }
    }
    if (!m) return;"""
content = content.replace(old_card_m, new_card_m)

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("✅ Botón 'Ver' activado para Addon Latam con VLC, Just y MX.")
