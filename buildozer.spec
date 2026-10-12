[app]
title = Kopstream
package.name = kopstream
package.domain = org.kopcinema

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,js,css,json,html
version = 1.0.0

# Se añadio pyjnius, vital para que los botones de VLC y Just Player funcionen en la app nativa
requirements = python3,kivy==2.3.0,flask,requests,beautifulsoup4,cloudscraper,urllib3,pyjnius

android.permissions = INTERNET, WAKE_LOCK, ACCESS_NETWORK_STATE
android.archs = arm64-v8a

android.api = 33
android.minapi = 24
android.ndk = 25b
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 1
