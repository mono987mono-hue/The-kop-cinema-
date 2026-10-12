import re

with open('app.py', 'r', encoding='utf-8') as f:
    c = f.read()

# Buscamos el bloque de la pre-descarga estricta y lo eliminamos
patron = r'try:\s*test\s*=\s*SESSION\.get\(file_url.*?return jsonify\(\{"error": "Sin conexion de peers\. Prueba otra fuente\."\}\), 504'

nuevo_c = re.sub(patron, '# Test estricto omitido. VLC manejará la espera de peers.', c, flags=re.DOTALL)

if nuevo_c != c:
    with open('app.py', 'w', encoding='utf-8') as f:
        f.write(nuevo_c)
    print("TEST_ESTRICTO_ELIMINADO_CON_EXITO")
else:
    print("NO_SE_ENCONTRO_EL_TEST_O_YA_ESTABA_BORRADO")
