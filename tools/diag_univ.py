"""Diagnostic : télécharge les pages universitaires et affiche leur structure (statut, taille, liens)."""
import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import requests, yaml
from bs4 import BeautifulSoup
import collect

cfg = yaml.safe_load(open("config/searches.yaml"))["universities"]
proxy = collect.proxy_for_country(os.environ.get("PROXY_URL", "").strip(), "hk")
extra = [{"name": "HKU-listing", "url": "https://jobs.hku.hk/en/listing/"},
         {"name": "HKU-rss", "url": "https://jobs.hku.hk/en/listings/rss"},
         {"name": "HKUST-jobs", "url": "https://hkustcareers.hkust.edu.hk/jobs"},
         {"name": "PolyU-research-desc", "url": "https://jobs.polyu.edu.hk/research.php?sort=DESC"}]
for p in cfg["pages"] + extra:
    for label, px in [("direct", None), ("proxy-hk", proxy)]:
        try:
            r = requests.get(p["url"], timeout=40, headers={"User-Agent": collect.UA["User-Agent"]},
                             proxies={"http": px, "https": px} if px else None)
            soup = BeautifulSoup(r.text, "html.parser")
            links = [(a.get_text(" ", strip=True)[:70], a["href"][:90]) for a in soup.find_all("a", href=True)]
            ra = [l for l in links if re.search(r"(?i)research|assistant|job", l[0] + l[1])]
            print(f"\n=== {p['name']} [{label}] HTTP {r.status_code} taille={len(r.text)} liens={len(links)} scripts={len(soup.find_all('script'))}")
            for l in ra[:12]:
                print("   ", l)
            if not ra:
                print("   extrait:", re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:400])
            break
        except Exception as e:
            print(f"\n=== {p['name']} [{label}] échec {e!r}"[:300])

print("\n\n##### Résultat de from_universities #####")
import collections
res = collect.from_universities(cfg)
print(collections.Counter(o["source"] for o in res))
for o in res[:40]:
    print(" -", o["source"], "|", o["title"][:90], "|", o["url"][:80])
print("erreurs:", collect.errors)
