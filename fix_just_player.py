with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# 1. Quitar la etiqueta genérica que confunde al motor de Just Player
old_intent = "it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=http;type=video/*;package=com.brouken.player;end';"
new_intent = "it = 'intent://' + u + '#Intent;action=android.intent.action.VIEW;scheme=http;package=com.brouken.player;end';"
if old_intent in c:
    c = c.replace(old_intent, new_intent)

# 2. Darle a Just Player 18 segundos de espera para que se llene el búfer P2P
old_timeout = "streamUseRD ? 500 : 8000"
new_timeout = "streamUseRD ? 500 : (player === 'just' ? 18000 : 8000)"
if old_timeout in c:
    c = c.replace(old_timeout, new_timeout)

# 3. Informar visualmente del tiempo extra en la interfaz
old_msg = "st.textContent = 'Abriendo ' + player + '...';"
new_msg = "st.textContent = (player === 'just' && !streamUseRD) ? 'Llenando búfer para Just Player (espera 18s)...' : 'Abriendo ' + player + '...';"
if old_msg in c:
    c = c.replace(old_msg, new_msg)

with open('app.py', 'w', encoding='utf-8') as f:
    f.write(c)

print("JUST_PLAYER_ARREGLADO")
