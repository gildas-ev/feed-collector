"""(v3, page de résultats HTML) Compare des termes de recherche JobsDB : combien d'offres passent les filtres du dépôt et lesquelles sont dans le profil.
Lent par construction (pause de config/searches.yaml). Écrit data/jobsdb_test/summary.csv et titles.csv."""
import csv
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yaml  # noqa: E402

import collect  # noqa: E402

TERMS = [
    # termes actuels
    "intern", "internship", "off-cycle", "summer intern 2027", "spring intern", "research assistant", "trainee",
    # métier + stage
    "machine learning intern", "AI intern", "data science intern", "data analyst intern", "data engineer intern",
    "quant intern", "quantitative intern", "trading intern", "risk intern", "software engineer intern",
    "technology intern", "fintech intern", "research intern", "computer vision", "deep learning",
    # métier seul (le filtre de titre garde ensuite les stages)
    "machine learning", "artificial intelligence", "data science", "quantitative", "python", "algorithm",
    # autres formes de stage
    "placement", "graduate trainee", "實習生",
]
PAGES = int(os.environ.get("PAGES", "2"))

cfg = yaml.safe_load((collect.CONFIG / "searches.yaml").read_text(encoding="utf-8"))
jcfg = {**cfg["jobsdb"], "max_requests": 10_000}
ok, bad = re.compile(cfg["title_must_match"]), re.compile(cfg["title_exclude"])
off, rescue = re.compile(cfg["title_out_of_profile"]), re.compile(cfg["title_rescue"])
known = {r["key"] for r in collect.read_csv(collect.DATA / "offers.csv")}
proxy = collect.proxy_for_country(os.environ.get("PROXY_URL", "").strip(), "hk") if jcfg.get("use_proxy", True) else ""
client = collect.JobsDBClient(jcfg, proxy)

summary, titles, stop = [], [], "terminé"
for term in TERMS:
    st = {"term": term, "total": "", "fetched": 0, "stage": 0, "profil": 0, "deja_vues": 0, "status": "ok"}
    try:
        for page in range(1, PAGES + 1):
            data = client.search({"siteKey": "HK-Main", "sourcesystem": "houston", "locale": "en-HK", "keywords": term,
                                  "page": page, "pageSize": 30, "sortmode": "ListedDate", "daterange": 30})
            st["total"] = data.get("totalCount", st["total"])
            jobs = data.get("data") or []
            for j in jobs:
                o = collect.jobsdb_offer(j)
                t = o["title"]
                stage = bool(ok.search(t)) and not bad.search(t)
                profil = stage and not (off.search(t) and not rescue.search(t)) and bool(rescue.search(t))
                key = collect.offer_key(o["company"], t, o["location"])
                st["fetched"] += 1
                st["stage"] += stage
                st["profil"] += profil
                st["deja_vues"] += profil and key in known
                cls = (j.get("classifications") or [{}])[0]
                titles.append({"term": term, "id": j.get("id"), "stage": int(stage), "profil": int(profil),
                               "deja_vue": int(key in known), "title": t, "company": o["company"],
                               "classification": (cls.get("classification") or {}).get("description", ""),
                               "sub": (cls.get("subclassification") or {}).get("description", ""),
                               "date": o["date_posted"], "work": ";".join(j.get("workTypes") or [])})
            total = data.get("totalCount")
            got = (got if page > 1 else 0) + len(jobs)
            if not jobs or (isinstance(total, int) and got >= total):
                break
    except collect.JobsDBBlocked as exc:
        st["status"], stop = f"bloqué {exc}", f"bloqué {exc}"
        summary.append(st)
        break
    except Exception as exc:
        st["status"] = repr(exc)[:150]
    summary.append(st)
    print(st, flush=True)

out = collect.DATA / "jobsdb_test"
out.mkdir(parents=True, exist_ok=True)
for name, rows in (("summary.csv", summary), ("titles.csv", titles)):
    if rows:
        with open(out / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
(out / "run.txt").write_text(f"{client.requests_done} requêtes, {stop}\nproxy: {bool(proxy)}\n" + "\n".join(client.trace) + "\n", encoding="utf-8")
print(client.requests_done, "requêtes,", stop)
