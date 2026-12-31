#!/data/data/com.termux/files/usr/bin/bash
set -e

TARGET_DIR="${KOP_DIR:-$HOME/kopstream}"
URL="$1"

if [ -z "$URL" ]; then
  echo "Uso: bash ~/kopstream/up.sh <URL_DEL_PAQUETE_O_ARCHIVO>"
  echo "Ejemplo bundle: bash ~/kopstream/up.sh https://TU-URL/kopstream/kopstream.tar.gz"
  echo "Ejemplo archivo: bash ~/kopstream/up.sh https://TU-URL/kopstream/scrapers.py"
  exit 1
fi

mkdir -p "$TARGET_DIR/backups"
TS="$(date +%Y%m%d_%H%M%S)"
cd "$TARGET_DIR"

if [[ "$URL" == *.tar.gz ]] || [[ "$URL" == *.tgz ]]; then
  echo "📦 Creando backup en $TARGET_DIR/backups/backup_$TS.tar.gz ..."
  tar -czf "$TARGET_DIR/backups/backup_$TS.tar.gz" --exclude="backups" --exclude="*.db*" --exclude="__pycache__" . 2>/dev/null || true
  curl -fsSL "$URL" -o /tmp/kop_update.tar.gz
  tar -xzf /tmp/kop_update.tar.gz -C "$TARGET_DIR"
  rm -f /tmp/kop_update.tar.gz
else
  FNAME="$(basename "${URL%%\?*}")"
  [ -f "$TARGET_DIR/$FNAME" ] && cp "$TARGET_DIR/$FNAME" "$TARGET_DIR/backups/${FNAME}.bak.$TS"
  curl -fsSL "$URL" -o "$TARGET_DIR/${FNAME}.new"
  if [[ "$FNAME" == *.py ]]; then
    python3 -m py_compile "$TARGET_DIR/${FNAME}.new"
  fi
  mv "$TARGET_DIR/${FNAME}.new" "$TARGET_DIR/$FNAME"
fi

echo "🔍 Verificando sintaxis Python..."
python3 -m py_compile "$TARGET_DIR"/app.py "$TARGET_DIR"/config.py "$TARGET_DIR"/scrapers.py "$TARGET_DIR"/rd_stream.py "$TARGET_DIR"/user_store.py

echo "🔄 Reiniciando KopStream..."
pkill -f "python.*app\.py" 2>/dev/null || true
sleep 0.5
nohup python3 "$TARGET_DIR/app.py" > "$TARGET_DIR/kop.log" 2>&1 &
echo "✅ KopStream actualizado y corriendo en http://127.0.0.1:5000"
