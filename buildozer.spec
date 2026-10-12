[app]
title = Kopstream
package.name = kopstream
package.domain = org.kopcinema
source.dir = .
source.include_exts = py,png,jpg,kv,atlas,js,css,json,html
version = 1.0.0
requirements = python3,kivy,flask,requests,beautifulsoup4,cloudscraper,urllib3
android.permissions = INTERNET, WAKE_LOCK, ACCESS_NETWORK_STATE
android.archs = arm64-v8a

[buildozer]
log_level = 2
warn_on_root = 1
