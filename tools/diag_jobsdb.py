"""Diagnostic JobsDB : une page d'accueil puis une page de recherche, avec et sans empreinte navigateur, avec et sans proxy.
3 à 8 requêtes au total, espacées de 8 s. Aucun secret affiché."""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import requests  # noqa: E402
from curl_cffi import requests as creq  # noqa: E402

from collect import JOBSDB_API, JOBSDB_HOME, proxy_for_country  # noqa: E402

proxy = proxy_for_country(os.environ.get("PROXY_URL", "").strip(), "hk")
PARAMS = {"siteKey": "HK-Main", "sourcesystem": "houston", "locale": "en-HK", "keywords": "intern", "page": 1,
          "pageSize": 30, "sortmode": "ListedDate"}
HDR = {"Accept": "application/json", "Referer": "https://hk.jobsdb.com/jobs?keywords=intern",
       "seek-request-brand": "jobsdb", "seek-request-country": "HK", "X-Seek-Site": "Chalice"}

for label, px in [("sans proxy", None), ("proxy HK", proxy or None)]:
    if label == "proxy HK" and not px:
        print("PROXY_URL absent : test proxy ignoré")
        continue
    pxs = {"http": px, "https": px} if px else None
    s = creq.Session(impersonate="chrome", proxies=pxs, timeout=40)
    try:
        home = s.get(JOBSDB_HOME).status_code
        time.sleep(8)
        r = s.get(JOBSDB_API, params=PARAMS, headers=HDR)
        n = len(r.json().get("data") or []) if r.status_code == 200 else 0
        print(f"{label} | curl_cffi chrome : accueil HTTP {home}, recherche HTTP {r.status_code}, {n} offres")
    except Exception as e:
        print(f"{label} | curl_cffi chrome : {e!r}"[:300])
    time.sleep(8)
    try:
        r = requests.get(JOBSDB_API, params=PARAMS, headers=HDR, proxies=pxs, timeout=40)
        print(f"{label} | requests (témoin) : recherche HTTP {r.status_code}")
    except Exception as e:
        print(f"{label} | requests (témoin) : {e!r}"[:300])
    time.sleep(8)
