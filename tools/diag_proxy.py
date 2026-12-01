"""Diagnostic du proxy : compare l'adresse IP et la réponse de LinkedIn avec et sans proxy (aucun secret affiché)."""
import os
import requests

proxy = os.environ.get("PROXY_URL", "").strip()
print("PROXY_URL défini :", bool(proxy), "| commence par http:// :", proxy.startswith("http://"), "| contient @ :", "@" in proxy)
LI = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=intern&location=Hong%20Kong&start=0"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
for label, px in [("sans proxy", None), ("avec proxy", {"http": proxy, "https": proxy} if proxy else None)]:
    if label == "avec proxy" and not px:
        continue
    try:
        ip = requests.get("http://ip-api.com/json", proxies=px, timeout=30).json()
        print(f"{label}: IP pays={ip.get('country')} FAI={ip.get('isp')}")
    except Exception as e:
        print(f"{label}: échec IP {e!r}"[:300])
    for i in range(3):
        try:
            r = requests.get(LI, proxies=px, headers=UA, timeout=30)
            print(f"{label}: LinkedIn essai {i+1} -> HTTP {r.status_code}, {r.text.count('base-card')} offres")
        except Exception as e:
            print(f"{label}: LinkedIn essai {i+1} -> {e!r}"[:300])
