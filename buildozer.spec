[app]
title = Kopstream
package.name = kopstream
package.domain = org.kopcinema

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,js,css,json,html
version = 1.0.0

# Se agregaron openssl, libffi y sqlite3 (vitales para que cloudscraper y flask compilen en Android)
requirements = python3,kivy,flask,requests,beautifulsoup4,cloudscraper,urllib3,pyjnius,openssl,libffi,sqlite3

android.permissions = INTERNET, WAKE_LOCK, ACCESS_NETWORK_STATE
android.archs = arm64-v8a

android.api = 33
android.minapi = 24
android.ndk = 25b
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 0
