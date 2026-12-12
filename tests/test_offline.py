"""Test hors ligne : toutes les sources sont simulées. Lancer avec : python tests/test_offline.py"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
tmp = Path(tempfile.mkdtemp())
shutil.copytree(REPO / "config", tmp / "config")
_e = tmp / "config" / "employers.yaml"
_e.write_text(_e.read_text().split("employers:")[0] + "employers: []\n")
sys.path.insert(0, str(REPO))
import collect  # noqa: E402

collect.CONFIG, collect.DATA = tmp / "config", tmp / "data"

# --- JobSpy simulé
import jobspy  # noqa: E402

PROXIES_SEEN = {}

def fake_scrape(site_name, search_term, location, **kw):
    PROXIES_SEEN[site_name[0]] = kw.get("proxies")
    if site_name == ["indeed"] and "Seoul" in location:
        raise RuntimeError("indeed bloqué")
    if search_term != "machine learning intern" or "Hong Kong" not in location:
        return pd.DataFrame()
    return pd.DataFrame([
        {"title": "Machine Learning Intern", "company": "Acme AI Ltd", "location": "Hong Kong, HK",
         "job_url": "https://www.linkedin.com/jobs/view/111", "job_url_direct": "https://boards.greenhouse.io/acmeai/jobs/42",
         "date_posted": "2026-11-30", "description": "**Build** CV models. " * 50},
        {"title": "Senior ML Engineer", "company": "Acme AI", "location": "Hong Kong",
         "job_url": "https://www.linkedin.com/jobs/view/112", "job_url_direct": "", "date_posted": "", "description": ""},
        {"title": "Quant Research Intern (Spring 2027)", "company": "Beta Capital", "location": "Hong Kong",
         "job_url": "https://www.linkedin.com/jobs/view/113",
         "job_url_direct": "https://betacap.wd3.myworkdayjobs.com/en-US/Careers/job/HK/Quant-Intern_R1", "date_posted": "", "description": "x"},
    ])

jobspy.scrape_jobs = fake_scrape

# --- APIs simulées
def fake_get_json(url, method="GET", payload=None, timeout=30, **kw):
    if "greenhouse" in url:
        return {"jobs": [
            {"title": "Machine Learning Intern", "company_name": "Acme AI", "location": {"name": "Hong Kong"},
             "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/42", "updated_at": "2026-11-29T10:00:00Z", "content": "<p>Build CV models</p>"},
            {"title": "Data Science Intern", "company_name": "Acme AI", "location": {"name": "Singapore"},
             "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/43", "updated_at": "", "content": ""},
            {"title": "Data Science Intern", "company_name": "Acme AI", "location": {"name": "London"},
             "absolute_url": "https://boards.greenhouse.io/acmeai/jobs/44", "updated_at": "", "content": ""},
        ]}
    if "myworkdayjobs" in url:
        assert method == "POST" and "/wday/cxs/betacap/Careers/jobs" in url, url
        if payload["searchText"] != "intern":
            return {"jobPostings": []}
        return {"jobPostings": [{"title": "Quant Research Intern (Spring 2027)", "locationsText": "Hong Kong",
                                 "externalPath": "/job/HK/Quant-Intern_R1", "postedOn": "Posted 2 Days Ago"}]}
    if "mycareersfuture" in url:
        if "page=0" in url and "search=intern&" in url:
            return {"results": [{"title": "AI Intern", "uuid": "abc", "postedCompany": {"name": "Gamma Pte Ltd"},
                                 "metadata": {"jobDetailsUrl": "https://www.mycareersfuture.gov.sg/job/abc", "newPostingDate": "2026-11-28"},
                                 "description": "AI"}]}
        return {"results": []}
    raise AssertionError(url)

collect.get_json = fake_get_json

LI_HTML = """<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:4400000001">
<a class="base-card__full-link" href="https://hk.linkedin.com/jobs/view/machine-learning-intern-at-acme-4400000001?trk=x"></a>
<h3 class="base-search-card__title"> Machine Learning Intern </h3><h4 class="base-search-card__subtitle"><a>Acme AI</a></h4>
<span class="job-search-card__location">Hong Kong, Hong Kong SAR</span><time datetime="2026-11-30"></time></div></li>"""
LI_CALLS = []

def fake_li_get(url, params, proxy, tries=6):
    LI_CALLS.append((url, (params or {}).get("location"), proxy))
    if "jobPosting" in url:
        return '<div class="show-more-less-html__markup">Build CV models for retail.</div>'
    if params["keywords"] == "machine learning intern" and params["location"] == "Hong Kong" and params["start"] == 0:
        return LI_HTML
    if params["location"] == "Seoul, South Korea":
        raise collect.RateLimited("bloqué")
    return ""

collect.li_get = fake_li_get
collect.time.sleep = lambda s: None

# --- JobsDB simulé (session curl_cffi remplacée)
class FakeResp:
    def __init__(self, status, data=None, headers=None):
        self.status_code, self._data, self.headers, self.text = status, data, headers or {}, ""
    def json(self):
        return self._data

JDB = {"calls": [], "mode": "ok"}

def jdb_job(i, title="Machine Learning Intern"):
    return {"id": str(9000 + i), "title": f"{title} {i}", "advertiser": {"description": "Delta HK Ltd"},
            "locations": [{"label": "Kwun Tong, Kowloon"}], "listingDate": "2026-12-09T00:00:00Z",
            "teaser": "Vision models", "bulletPoints": ["Python", "PyTorch"]}

class FakeSession:
    def get(self, url, params=None, headers=None):
        JDB["calls"].append((url, dict(params or {})))
        if JDB["mode"] == "403":
            return FakeResp(403)
        if url == collect.JOBSDB_HOME:
            return FakeResp(200)
        if "/job/" in url:   # page d'une offre : description complète
            jid = url.rsplit("/", 1)[1]
            r = FakeResp(200)
            body = ("Assist the professor with experimental psychology studies of child memory. " if jid == "9999"
                    else "Train and evaluate computer vision models in PyTorch for our research team. ") * 5
            r.text = f'<html><div data-automation="jobAdDetails"><p>{body}</p></div></html>'
            return r
        if params["keywords"] == "machine learning intern":
            n = 30 if params["page"] == 1 else 5
            jobs = [jdb_job(i + 30 * (params["page"] - 1)) for i in range(n)]
            if params["page"] == 2:
                jobs.append({**jdb_job(999, "Research Assistant I Department of Psychology"), "title": "Research Assistant I Department of Psychology", "advertiser": {"description": "EdUHK"}})
            data = {"data": jobs, "totalCount": 36}
        else:
            data = {"data": [], "totalCount": 0}
        if url == collect.JOBSDB_HOME + "jobs":   # page de résultats : JSON inclus dans le HTML
            r = FakeResp(200)
            r.text = "<script>window.SEEK_REDUX_DATA = " + collect.json.dumps({"results": {"results": {"jobs": data["data"]}, "totalCount": data["totalCount"]}}) + ";</script>"
            return r
        return FakeResp(200, data)

collect.JobsDBClient.new_session = lambda self: FakeSession()

os.environ["PROXY_URL"] = "http://u:p@proxy.example:8000"
s1 = collect.run()
assert "linkedin" not in PROXIES_SEEN and PROXIES_SEEN["indeed"] is None, PROXIES_SEEN
_row = {"sources": "linkedin", "snippet": "", "url": "https://www.linkedin.com/jobs/view/4400000099"}
collect.fill_linkedin_descriptions([_row], 10)
assert _row["snippet"].startswith("Build CV models"), _row
assert any("Seoul" in e and "linkedin" in e for e in collect.errors)
jdb_offers = [o for o in collect.read_csv(tmp / "data" / "offers.csv") if "jobsdb" in o["sources"]]
assert len(jdb_offers) == 35, len(jdb_offers)
assert jdb_offers[0]["location"].endswith("Hong Kong") and "computer vision models" in jdb_offers[0]["snippet"], jdb_offers[0]
assert all(len(o["snippet"]) >= 300 for o in jdb_offers), "description complète attendue"
assert not any("Psychology" in o["title"] for o in jdb_offers), "poste de recherche hors thème à écarter"
ex = collect.read_csv(next((tmp / "data" / "excluded").glob("*.csv")))
assert any("Psychology" in e["title"] for e in ex), ex[-3:]
day = collect.read_csv(next((tmp / "data" / "new").glob("*.csv")))
assert sum("jobsdb" in r["sources"] for r in day) == 35 and all(len(r["snippet"]) >= 300 for r in day if "jobsdb" in r["sources"])
assert all(p["pageSize"] == 30 for u, p in JDB["calls"] if u == collect.JOBSDB_API)
offers = collect.read_csv(tmp / "data" / "offers.csv")
titles = sorted((o["company"], o["title"], o["location"]) for o in offers)
print("Offres :", *titles, sep="\n  ")

emp = (tmp / "config" / "employers.yaml").read_text()
assert "slug: acmeai" in emp and "tenant: betacap" in emp, emp
assert s1["employeurs_decouverts"] == 2
assert not any("Senior" in t for _, t, _ in titles), "poste senior non filtré"
assert not any("London" in l for _, _, l in titles), "zone hors cible non filtrée"
ml = [o for o in offers if o["title"] == "Machine Learning Intern"]
assert len(ml) == 1 and "ats:greenhouse" in ml[0]["sources"] and "linkedin" in ml[0]["sources"], ml
assert ml[0]["url"].startswith("https://boards.greenhouse.io"), "le lien officiel doit remplacer LinkedIn"
quant = [o for o in offers if "Quant" in o["title"]]
assert len(quant) == 1 and "ats:workday" in quant[0]["sources"], quant
assert any(o["company"].startswith("Gamma") for o in offers), "MyCareersFuture absent"
assert len(ml[0]["snippet"]) <= collect.SNIPPET_LEN and "**" not in ml[0]["snippet"]
assert any("indeed" in e for e in collect.errors)

# Deuxième passage le même jour, sans proxy : LinkedIn ignoré, aucune nouvelle offre
collect.errors.clear()
del os.environ["PROXY_URL"]
PROXIES_SEEN.clear()
s2 = collect.run()
assert "linkedin" not in PROXIES_SEEN and not any("jobPosting" in u for u, _, p in LI_CALLS[-50:])  # sans proxy : pas de descriptions
assert s2["nouvelles"] == 0, s2
cov = collect.read_csv(tmp / "data" / "coverage.csv")
print("Couverture :", *[(c["date"], c["source"], c["found"], c["new"], c["only_here"]) for c in cov], sep="\n  ")
print("OK", s1, s2)

# JobsDB, passage suivant : tout est déjà vu, une seule requête par terme
JDB["calls"].clear()
assert collect.from_jobsdb(cfg_jdb := collect.yaml.safe_load((tmp / "config" / "searches.yaml").read_text())["jobsdb"]) == []
assert sum(u == collect.JOBSDB_HOME + "jobs" for u, _ in JDB["calls"]) == len(cfg_jdb["terms"]), JDB["calls"]

# Mode API (même logique)
JDB["calls"].clear()
assert collect.from_jobsdb({**cfg_jdb, "mode": "api"}) == []
assert any(u == collect.JOBSDB_API for u, _ in JDB["calls"])

# Plafond de requêtes : on s'arrête et on reprend au même terme la fois suivante
JDB["calls"].clear()
collect.from_jobsdb({**cfg_jdb, "max_requests": 3})
st = collect.json.loads((tmp / "data" / "jobsdb_state.json").read_text())
assert st["last_requests"] == 3 and "plafond" in st["last_stop"] and st["next_term"] == 2, st
collect.from_jobsdb({**cfg_jdb, "max_requests": 2})
st = collect.json.loads((tmp / "data" / "jobsdb_state.json").read_text())
assert st["next_term"] == 3, st

# 403 répétés : arrêt après max_403 refus, sans insister
JDB["calls"].clear(); JDB["mode"] = "403"; collect.errors.clear()
assert collect.from_jobsdb(cfg_jdb) == []
assert len(JDB["calls"]) == cfg_jdb["max_403"], JDB["calls"]
assert any("jobsdb" in e and "403" in e for e in collect.errors)
st = collect.json.loads((tmp / "data" / "jobsdb_state.json").read_text())
assert len(st["seen"]) == 36, "la mémoire des offres vues doit survivre à un blocage"
print("JobsDB OK")
