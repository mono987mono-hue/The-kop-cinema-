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
    
    const cleanUrl = streamMagnet.replace(/#/g, '%23').replace(/;/g, '%3B');
    const isHttps = cleanUrl.startsWith('https://');
    const scheme = isHttps ? 'https' : 'http';
    const u = cleanUrl.replace(/^https?:\/\//, '');
    
    let mime = 'video/*';
    const lowerUrl = cleanUrl.toLowerCase();
    if (lowerUrl.includes('.m3u8')) {
        mime = 'application/x-mpegURL';
    } else if (lowerUrl.includes('.mkv')) {
        mime = 'video/x-matroska';
    } else if (lowerUrl.includes('.mp4')) {
        mime = 'video/mp4';
    }
    
    let it = '';
    if (player === 'vlc') {
      it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=' + mime + ';S.title=' + safeTitle + ';package=org.videolan.vlc;end';
    } else if (player === 'just') {
      it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=' + mime + ';S.title=' + safeTitle + ';package=com.brouken.player;end';
    } else if (player === 'mx') {
      it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=' + scheme + ';type=' + mime + ';S.title=' + safeTitle + ';package=com.mxtech.videoplayer.ad;end';
    }
    
    setTimeout(function() {
      try { window.location.href = it; } catch(e) { window.location.href = streamMagnet; }
    }, 200);
    return;
  }"""

content = re.sub(old_pattern, new_block, content, flags=re.DOTALL)

with open(FILE, "w", encoding="utf-8") as f:
    f.write(content)

print("✅ Parche HLS aplicado. Just Player recibira los decodificadores exactos.")
