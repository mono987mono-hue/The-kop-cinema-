[app]
title = Kopstream
package.name = kopstream
package.domain = org.kopcinema

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,js,css,json,html
version = 1.0.0

# Se elimino 'pyjnius' de la lista porque Kivy ya lo incluye nativamente y causa doble choque
requirements = python3,kivy,flask,requests,beautifulsoup4,cloudscraper,urllib3,sqlite3,openssl,libffi

android.permissions = INTERNET, WAKE_LOCK, ACCESS_NETWORK_STATE
android.archs = arm64-v8a

android.api = 33
android.minapi = 24
android.ndk = 25b
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 0
