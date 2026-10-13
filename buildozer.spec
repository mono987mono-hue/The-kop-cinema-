[app]
title = Kopstream
package.name = kopstream
package.domain = org.kopcinema

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,js,css,json,html
version = 1.0.0

# Fijamos Python a 3.11.8 para evitar la incompatibilidad del motor C de Kivy con Python 3.14
requirements = python3==3.11.8,kivy==2.3.0,flask,requests,beautifulsoup4,cloudscraper,urllib3,sqlite3,openssl,libffi,charset-normalizer==2.1.1

android.permissions = INTERNET, WAKE_LOCK, ACCESS_NETWORK_STATE
android.archs = arm64-v8a

android.api = 33
android.minapi = 24
android.ndk = 25b
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 0
