import os, re

FILE = os.path.expanduser("~/kopstream/app.py")
with open(FILE, "r", encoding="utf-8") as f:
    content = f.read()

old_pattern = r"if \(streamMagnet\.startsWith\('http://'\) \|\| streamMagnet\.startsWith\('https://'\)\) \{.*?return;[ \t\n]+\}"

new_block = r"""if (streamMagnet.startsWith('http://') || streamMagnet.startsWith('https://')) {
    st.textContent = 'Abriendo en ' + player.toUpperCase() + '...';
    st.style.color = '#34d399';
    
    const titleObj = document.getElementById('stream-modal-movie');
    const safeTitle = titleObj ? encodeURIComponent(titleObj.textContent) : 'Video';
    
    // Usamos data= para pasar la URL completa y cruda, evitando que Just Player reciba un enlace roto
    const intentPrefix = 'intent:#Intent;action=android.intent.action.VIEW;data=' + streamMagnet + ';type=video/*;S.title=' + safeTitle + ';';
    
    let it = '';
    if (player === 'vlc') {
      it = intentPrefix + 'package=org.videolan.vlc;end';
    } else if (player === 'just') {
      it = intentPrefix + 'package=com.brouken.player;end';
    } else if (player === 'mx') {
      it = intentPrefix + 'package=com.mxtech.videoplayer.ad;end';
    }
    
    setTimeout(function() {
      try { window.location.href = it; } catch(e) { window.location.href = streamMagnet; }
    }, 200);
    return;
  }"""

content = re.sub(old_pattern, new_block, content, flags=re.DOTALL)

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("✅ Intents actualizados al formato 'data=' para Just Player, VLC y MX.")
