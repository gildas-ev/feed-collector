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
def fake_get_json(url, method="GET", payload=None, timeout=30):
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
collect.time.sleep = lambda s: None

os.environ["PROXY_URL"] = "http://u:p@proxy.example:8000"
s1 = collect.run()
assert PROXIES_SEEN["linkedin"] == ["http://u:p@proxy.example:8000"] and PROXIES_SEEN["indeed"] is None, PROXIES_SEEN
offers = collect.read_csv(tmp / "data" / "offers.csv")
titles = sorted((o["company"], o["title"], o["location"]) for o in offers)
print("Offres :", *titles, sep="\n  ")

emp = (tmp / "config" / "employers.yaml").read_text()
assert "slug: acmeai" in emp and "tenant: betacap" in emp, emp
assert s1["employeurs_decouverts"] == 2
assert not any("Senior" in t for _, t, _ in titles), "poste senior non filtré"
assert not any("London" in l for _, _, l in titles), "zone hors cible non filtrée"
ml = [o for o in offers if o["title"] == "Machine Learning Intern"]
assert len(ml) == 1 and "ats:greenhouse" in ml[0]["sources"] and "jobspy:linkedin" in ml[0]["sources"], ml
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
assert PROXIES_SEEN.get("linkedin") is None and "linkedin" in PROXIES_SEEN  # sans proxy, LinkedIn est quand même tenté
assert s2["nouvelles"] == 0, s2
cov = collect.read_csv(tmp / "data" / "coverage.csv")
print("Couverture :", *[(c["date"], c["source"], c["found"], c["new"], c["only_here"]) for c in cov], sep="\n  ")
print("OK", s1, s2)
