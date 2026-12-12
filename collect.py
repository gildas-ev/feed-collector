"""Collecte nocturne des offres de stage, sans IA.

Sources :
  1. JobSpy : recherches publiques LinkedIn / Indeed / Glassdoor (liste complète, pas la troncature des e-mails).
  2. Sites carrière lus à la source (Greenhouse, Lever, Ashby, SmartRecruiters, Workday) pour chaque
     employeur de config/employers.yaml ; la liste s'enrichit automatiquement à partir des liens directs
     trouvés par JobSpy.
  3. MyCareersFuture (portail public de l'emploi à Singapour).

Sorties (dossier data/) :
  offers.csv          toutes les offres vues (une ligne par offre dédoublonnée, avec ses sources)
  new/AAAA-MM-JJ.csv  offres nouvelles du jour, format compact pour le tri par Claude
  coverage.csv        par exécution et par source : offres trouvées, nouvelles, trouvées par cette seule source
  errors.log          erreurs de la dernière exécution
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import os
import json
import random
import re
import sys
import time
import traceback
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml

ROOT = Path(__file__).resolve().parent
START = time.time()
TIME_BUDGET = float(os.environ.get("TIME_BUDGET_MIN", "200")) * 60   # au-delà, on arrête de collecter et on enregistre


def proxy_for_country(proxy: str, country: str) -> str:
    """Ajoute le ciblage pays au proxy DataImpulse (http://login__cr.hk:mdp@hôte:port)."""
    m = re.match(r"^(\w+://)([^:@/]+)(:[^@]*@.*)$", proxy or "")
    if not m or "__cr." in m.group(2):
        return proxy
    return f"{m.group(1)}{m.group(2)}__cr.{country}{m.group(3)}"


def out_of_time() -> bool:
    return time.time() - START > TIME_BUDGET
CONFIG = ROOT / "config"
DATA = ROOT / "data"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept": "application/json", "Accept-Language": "en-US,en;q=0.9"}


class RateLimited(Exception):
    """Le site limite le débit (429) : erreur passagère, l'employeur n'est pas compté en échec."""
SNIPPET_LEN = 600

OFFER_FIELDS = ["key", "first_seen", "last_seen", "sources", "title", "company", "location",
                "date_posted", "url", "url_direct", "snippet"]
NEW_FIELDS = ["key", "sources", "title", "company", "location", "date_posted", "url", "url_direct", "snippet"]

errors: list[str] = []


def log_error(where: str, exc: BaseException | str) -> None:
    msg = f"[{where}] {exc if isinstance(exc, str) else repr(exc)}"
    errors.append(msg)
    print("ERREUR", msg, file=sys.stderr)


# ---------------------------------------------------------------- utilitaires

def norm(s: str | None) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(limited|ltd|inc|llc|plc|co|corp|corporation|group|holdings?|pte|sa|ag|gmbh)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def city_of(location: str | None) -> str:
    loc = norm(location)
    for city in ["hong kong", "singapore", "shanghai", "shenzhen", "beijing", "guangzhou", "taipei",
                 "seoul", "tokyo", "remote"]:
        if city in loc:
            return city
    return loc.split(" ")[0] if loc else ""


def offer_key(company: str, title: str, location: str) -> str:
    raw = f"{norm(company)}|{norm(title)}|{city_of(location)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def clean_text(s: str | None, n: int = SNIPPET_LEN) -> str:
    s = re.sub(r"<[^>]+>", " ", str(s or ""))
    s = re.sub(r"[#*_`>\[\]]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n]


def location_ok(location: str, keywords: list[str]) -> bool:
    loc = " " + norm(location) + " "
    for kw in keywords:
        k = norm(kw)
        if k and f" {k} " in loc:
            return True
    return False


def get_json(url: str, method: str = "GET", payload: dict | None = None, timeout: int = 30, proxy: str = "",
             headers: dict | None = None, tries: int = 3):
    last = ""
    for attempt in range(tries):
        try:
            if method == "POST":
                r = requests.post(url, json=payload, headers={**UA, "Content-Type": "application/json"}, timeout=timeout,
                                  proxies={"http": proxy, "https": proxy} if proxy else None)
            else:
                r = requests.get(url, headers={**UA, **(headers or {})}, timeout=timeout,
                                 proxies={"http": proxy, "https": proxy} if proxy else None)
            if r.status_code == 404:
                raise FileNotFoundError(f"404 {url}")
            if r.status_code == 429:
                last = "429"
                if attempt < tries - 1:
                    time.sleep(15 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code} {url} : {r.text[:150]!r}")
            return r.json()
        except (FileNotFoundError, RuntimeError):
            raise
        except Exception as exc:
            last = repr(exc)
            if attempt == tries - 1:
                raise
            time.sleep(3)
    if last == "429":
        raise RateLimited(f"429 répété {url}")
    raise RuntimeError(f"échec après 3 essais ({last}) : {url}")


def make_offer(source: str, title, company, location, url, url_direct="", date_posted="", description="") -> dict:
    return {
        "source": source,
        "title": clean_text(title, 200),
        "company": clean_text(company, 120),
        "location": clean_text(location, 120),
        "url": str(url or ""),
        "url_direct": str(url_direct or ""),
        "date_posted": (re.search(r"\d{4}-\d{2}-\d{2}", str(date_posted or "")) or [""])[0],
        "snippet": clean_text(description),
    }


# ---------------------------------------------------------------- découverte des outils de recrutement

ATS_PATTERNS = [
    ("greenhouse", re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([\w.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)", re.I)),
]
WORKDAY_RE = re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I)
IGNORED_SLUGS = {"embed", "v1", "jobs", "job", "careers", "search"}


def detect_ats(url: str) -> dict | None:
    if not url:
        return None
    m = WORKDAY_RE.search(url)
    if m:
        tenant, wd, site = m.group(1), m.group(2), m.group(3)
        if site.lower() not in {"wday", "job", "jobs"}:  # « Careers » est un nom de site Workday valide
            return {"ats": "workday", "host": f"{tenant}.{wd}.myworkdayjobs.com", "tenant": tenant, "site": site}
    for ats, rx in ATS_PATTERNS:
        m = rx.search(url)
        if m and m.group(1).lower() not in IGNORED_SLUGS:
            return {"ats": ats, "slug": m.group(1)}
    return None


def employer_id(e: dict) -> str:
    if e["ats"] == "workday":
        return f"workday:{e['host']}/{e['site']}".lower()
    return f"{e['ats']}:{e['slug']}".lower()


# ---------------------------------------------------------------- sources

LI_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LI_POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}"


def li_get(url: str, params: dict | None, proxy: str, tries: int = 6):
    """GET LinkedIn (pages publiques) avec relance : le proxy rotatif change d'adresse à chaque essai."""
    px = {"http": proxy, "https": proxy} if proxy else None
    for attempt in range(tries):
        try:
            r = requests.get(url, params=params, proxies=px, timeout=30,
                             headers={"User-Agent": UA["User-Agent"], "Accept-Language": "en-US,en;q=0.9"})
            if r.status_code == 200:
                return r.text
            if r.status_code in (400, 404):
                return ""
        except Exception:
            pass
        time.sleep(2 + 3 * attempt if proxy else 20 * (attempt + 1))
    raise RateLimited(f"LinkedIn bloqué après {tries} essais : {url}")


def from_linkedin(cfg: dict, proxy: str) -> list[dict]:
    from bs4 import BeautifulSoup

    out: list[dict] = []
    seconds = int(cfg.get("hours_old", 48)) * 3600
    priority = [z.lower() for z in cfg.get("priority_zones", [])]
    max_pages = int(cfg.get("linkedin_max_pages", 10))   # 10 offres par page
    blocked = 0
    # zones prioritaires d'abord : si le temps manque, c'est Hong Kong qui est couvert en priorité
    from concurrent.futures import ThreadPoolExecutor

    def one_search(zone: dict, term: str) -> tuple[list[dict], int]:
        found: list[dict] = []
        fetch_desc = False   # descriptions récupérées après dédoublonnage, pour les seules offres nouvelles
        if out_of_time():
            return found, 0
        for page in range(max_pages):
            try:
                html = li_get(LI_SEARCH, {"keywords": term, "location": zone["location"],
                                          "f_TPR": f"r{seconds}", "start": page * 10}, proxy)
            except RateLimited as exc:
                log_error(f"linkedin '{term}' {zone['location']} p{page}", exc)
                return found, 1
            cards = BeautifulSoup(html, "html.parser").select("div.base-card, li > div.base-search-card")
            if not cards:
                break
            for c in cards:
                a = c.select_one("a.base-card__full-link") or c.select_one("a")
                url = ((a.get("href") if a else "") or "").split("?")[0]
                jid = (re.search(r"(\d{8,})", url) or re.search(r"(\d{8,})", c.get("data-entity-urn", "")) or [None, ""])[1]
                t = c.select_one("time")
                desc = ""
                if fetch_desc and jid:
                    try:
                        ph = li_get(LI_POSTING.format(jid), None, proxy, tries=3)
                        d = BeautifulSoup(ph, "html.parser").select_one("div.show-more-less-html__markup")
                        desc = d.get_text(" ", strip=True) if d else ""
                    except RateLimited:
                        pass
                found.append(make_offer(
                    "linkedin",
                    (c.select_one(".base-search-card__title") or c).get_text(" ", strip=True),
                    (c.select_one(".base-search-card__subtitle") or c).get_text(" ", strip=True),
                    (c.select_one(".job-search-card__location") or c).get_text(" ", strip=True),
                    url or (f"https://www.linkedin.com/jobs/view/{jid}" if jid else ""), "",
                    t.get("datetime", "") if t else "", desc))
            if len(cards) < 10:
                break
            time.sleep(1 if proxy else 8)
        return found, 0

    jobs = [(z, t) for z in sorted(cfg["zones"], key=lambda z: z["location"].lower() not in priority)
            for t in cfg["terms"] + z.get("extra_terms", [])]
    with ThreadPoolExecutor(max_workers=int(cfg.get("linkedin_workers", 4)) if proxy else 1) as pool:
        for found, b in pool.map(lambda zt: one_search(*zt), jobs):
            out.extend(found)
            blocked += b
    if out_of_time():
        log_error("linkedin", "budget de temps atteint : recherches restantes sautées")
    if blocked:
        log_error("linkedin", f"{blocked} recherches interrompues par un blocage")
    return out


def from_jobspy(cfg: dict) -> list[dict]:
    from jobspy import scrape_jobs  # import tardif : la lib est lourde

    proxy = os.environ.get("PROXY_URL", "").strip()
    sites = [x for x in cfg["sites"] if x != "linkedin"]   # LinkedIn est lu par from_linkedin (relances via proxy)
    out = []
    failures = {s: 0 for s in sites}   # coupe-circuit : un site qui bloque est abandonné pour la nuit
    empties = {s: 0 for s in sites}
    priority = [z.lower() for z in cfg.get("priority_zones", [])]
    retry: list[tuple[str, str, dict]] = []   # (site, terme, zone) vides pour une zone prioritaire
    zones = sorted(cfg["zones"], key=lambda z: z["location"].lower() in priority)  # zones prioritaires en dernier : LinkedIn bloque surtout au démarrage
    for zone in zones:
        for term in cfg["terms"] + zone.get("extra_terms", []):
            for site in sites:
                if out_of_time():
                    break
                is_prio = zone["location"].lower() in priority
                if failures[site] >= 3 or (empties[site] >= 8 and not is_prio):
                    continue
                try:
                    df = scrape_jobs(
                        site_name=[site],
                        search_term=term,
                        location=zone["location"],
                        country_indeed=zone.get("indeed_country", "usa"),
                        results_wanted=cfg.get("results_per_search", 100),
                        hours_old=cfg.get("hours_old", 72),
                        description_format="markdown",
                        proxies=[proxy] if (proxy and site == "linkedin") else None,
                        # descriptions complètes LinkedIn seulement avec proxy et pour les zones prioritaires (coûte des requêtes)
                        linkedin_fetch_description=bool(proxy and site == "linkedin" and zone["location"].lower() in priority),
                        verbose=0,
                    )
                except Exception as exc:  # un site bloqué ne doit pas arrêter la collecte
                    failures[site] += 1
                    log_error(f"jobspy {site} '{term}' {zone['location']}", exc)
                    if failures[site] == 3:
                        log_error(f"jobspy {site}", "3 échecs consécutifs : site abandonné pour cette nuit")
                    continue
                failures[site] = 0
                if df.empty and zone["location"].lower() in priority:
                    retry.append((site, term, zone))
                # JobSpy n'émet pas d'exception sur un blocage : il renvoie une liste vide.
                empties[site] = empties[site] + 1 if df.empty else 0
                if empties[site] == 8:
                    log_error(f"jobspy {site}", "8 recherches vides de suite : probablement bloqué, abandonné pour cette nuit")
                for row in df.to_dict("records"):
                    out.append(make_offer(
                        f"jobspy:{site}", row.get("title"), row.get("company"), row.get("location"),
                        row.get("job_url"), row.get("job_url_direct") or "", row.get("date_posted") or "",
                        row.get("description") or "",
                    ))
                time.sleep(6 if site == "linkedin" else 2)

    # Rattrapage : LinkedIn bloque par vagues ; on relance lentement les recherches vides des zones prioritaires.
    for site, term, zone in retry:
        time.sleep(45)
        try:
            df = scrape_jobs(site_name=[site], search_term=term, location=zone["location"],
                             country_indeed=zone.get("indeed_country", "usa"),
                             results_wanted=cfg.get("results_per_search", 100), hours_old=cfg.get("hours_old", 72),
                             description_format="markdown",
                             proxies=[proxy] if (proxy and site == "linkedin") else None, verbose=0)
        except Exception as exc:
            log_error(f"rattrapage {site} '{term}' {zone['location']}", exc)
            continue
        for row in df.to_dict("records"):
            out.append(make_offer(f"jobspy:{site}", row.get("title"), row.get("company"), row.get("location"),
                                  row.get("job_url"), row.get("job_url_direct") or "", row.get("date_posted") or "",
                                  row.get("description") or ""))
    if retry:
        log_error("rattrapage", f"{len(retry)} recherches vides relancées pour les zones prioritaires")

    # Google Jobs (agrège JobsDB, CTgoodjobs, sites carrière…) pour les zones prioritaires
    for zone in cfg.get("google_zones", []):
        for term in cfg.get("google_terms", []):
            try:
                df = scrape_jobs(site_name=["google"], google_search_term=f"{term} jobs in {zone} since 3 days ago",
                                 results_wanted=60, description_format="markdown", verbose=0)
            except Exception as exc:
                log_error(f"google '{term}' {zone}", exc)
                continue
            for row in df.to_dict("records"):
                out.append(make_offer("jobspy:google", row.get("title"), row.get("company"), row.get("location") or zone,
                                      row.get("job_url"), row.get("job_url_direct") or "", row.get("date_posted") or "",
                                      row.get("description") or ""))
            time.sleep(5)
    return out


def from_greenhouse(slug: str) -> list[dict]:
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    company = slug
    out = []
    for j in data.get("jobs", []):
        company = j.get("company_name") or company
        out.append(make_offer("ats:greenhouse", j.get("title"), company, (j.get("location") or {}).get("name"),
                              j.get("absolute_url"), j.get("absolute_url"), j.get("updated_at") or "",
                              j.get("content") or ""))
    return out


def from_lever(slug: str) -> list[dict]:
    data = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    out = []
    for j in data if isinstance(data, list) else []:
        cats = j.get("categories") or {}
        created = j.get("createdAt")
        date = dt.datetime.utcfromtimestamp(created / 1000).date().isoformat() if created else ""
        out.append(make_offer("ats:lever", j.get("text"), slug, cats.get("location") or ", ".join(cats.get("allLocations") or []),
                              j.get("hostedUrl"), j.get("applyUrl") or j.get("hostedUrl"), date,
                              j.get("descriptionPlain") or ""))
    return out


def from_ashby(slug: str) -> list[dict]:
    data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=false")
    out = []
    for j in data.get("jobs", []):
        locs = [j.get("location") or ""] + [s.get("location", "") for s in (j.get("secondaryLocations") or [])]
        out.append(make_offer("ats:ashby", j.get("title"), slug, " / ".join(filter(None, locs)),
                              j.get("jobUrl"), j.get("applyUrl") or j.get("jobUrl"), j.get("publishedAt") or "",
                              j.get("descriptionPlain") or ""))
    return out


def from_smartrecruiters(slug: str) -> list[dict]:
    out, offset = [], 0
    while offset < 1000:
        data = get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}")
        content = data.get("content", [])
        for j in content:
            loc = j.get("location") or {}
            out.append(make_offer("ats:smartrecruiters", j.get("name"), (j.get("company") or {}).get("name") or slug,
                                  ", ".join(filter(None, [loc.get("city"), loc.get("country")])),
                                  f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}",
                                  f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", j.get("releasedDate") or ""))
        if len(content) < 100:
            break
        offset += 100
    return out


def from_workday(e: dict) -> list[dict]:
    base = f"https://{e['host']}/wday/cxs/{e['tenant']}/{e['site']}/jobs"
    out = []
    for term in ["intern"]:
        offset = 0
        while offset < 200:
            data = get_json(base, "POST", {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term}, tries=2,
                            proxy=os.environ.get("PROXY_URL", "").strip())
            posts = data.get("jobPostings", [])
            for j in posts:
                path = j.get("externalPath") or ""
                url = f"https://{e['host']}/{e['site']}{path}"
                out.append(make_offer("ats:workday", j.get("title"), e.get("name") or e["tenant"],
                                      j.get("locationsText"), url, url, j.get("postedOn") or ""))
            if len(posts) < 20:
                break
            offset += 20
    return out


ATS_FETCHERS = {
    "greenhouse": lambda e: from_greenhouse(e["slug"]),
    "lever": lambda e: from_lever(e["slug"]),
    "ashby": lambda e: from_ashby(e["slug"]),
    "smartrecruiters": lambda e: from_smartrecruiters(e["slug"]),
    "workday": from_workday,
}


def from_employers(employers: list[dict]) -> list[dict]:
    out = []
    for e in employers:
        if out_of_time():
            log_error("employeurs", "budget de temps atteint")
            break
        if not e.get("active", True):
            continue
        try:
            jobs = ATS_FETCHERS[e["ats"]](e)
            e["fail_count"] = 0
            e["last_ok"] = dt.date.today().isoformat()
            if e.get("name"):
                for j in jobs:
                    if not j["company"] or j["company"].lower() == (e.get("slug") or "").lower():
                        j["company"] = e["name"]
            out.extend(jobs)
        except RateLimited as exc:
            log_error(f"employeur {employer_id(e)} (limité, réessai demain)", exc)
        except Exception as exc:
            e["fail_count"] = int(e.get("fail_count", 0)) + 1
            if e["fail_count"] >= 3:
                e["active"] = False
            log_error(f"employeur {employer_id(e)}", exc)
        time.sleep(1)
    return out


def from_mycareersfuture(cfg: dict) -> list[dict]:
    out = []
    for term in cfg.get("terms", ["intern"]):
        for page in range(cfg.get("max_pages", 5)):
            try:
                data = get_json(f"https://api.mycareersfuture.gov.sg/v2/jobs?search={term}&limit=100&page={page}&sortBy=new_posting_date")
            except Exception as exc:
                log_error(f"mycareersfuture '{term}' p{page}", exc)
                break
            results = data.get("results", [])
            for j in results:
                meta = j.get("metadata") or {}
                company = (j.get("postedCompany") or {}).get("name") or ""
                url = meta.get("jobDetailsUrl") or f"https://www.mycareersfuture.gov.sg/job/{j.get('uuid', '')}"
                out.append(make_offer("mycareersfuture", j.get("title"), company, "Singapore", url, url,
                                      meta.get("newPostingDate") or meta.get("createdAt") or "",
                                      j.get("description") or ""))
            if len(results) < 100:
                break
            time.sleep(1)
    return out


# ---------------------------------------------------------------- JobsDB Hong Kong
# Recherche publique du site (API JSON de la plateforme SEEK). Le site renvoie 403 aux clients HTTP de Python
# (empreinte TLS) : on passe par curl_cffi, qui présente l'empreinte d'un vrai Chrome. Collecte lente et
# incrémentale : pause réglable entre deux requêtes, plafond de requêtes par passage, arrêt dès qu'on retombe
# sur des offres déjà vues, et reprise au terme suivant lors du passage suivant.

JOBSDB_HOME = "https://hk.jobsdb.com/"
JOBSDB_API = "https://hk.jobsdb.com/api/jobsearch/v5/search"
JOBSDB_STATE = "jobsdb_state.json"
_JOBSDB_CLIENT = None   # session ouverte par from_jobsdb, réutilisée pour les descriptions


class JobsDBBlocked(Exception):
    """403 répétés : on s'arrête pour ce passage, sans insister."""


class JobsDBBudget(Exception):
    """Plafond de requêtes du passage atteint."""


class JobsDBClient:
    def __init__(self, cfg: dict, proxy: str):
        self.cfg = cfg
        self.proxy = proxy
        self.cooldown = float(cfg.get("cooldown_s", 8))
        self.jitter = float(cfg.get("cooldown_jitter_s", 4))
        self.max_requests = int(cfg.get("max_requests", 40))
        self.max_403 = int(cfg.get("max_403", 3))
        self.requests_done = 0
        self.forbidden = 0
        self.session = None
        self._last = 0.0
        self.trace: list[str] = []   # statut de chaque refus, pour comprendre un blocage

    def new_session(self):
        from curl_cffi import requests as creq
        return creq.Session(impersonate=self.cfg.get("impersonate", "chrome"), timeout=40,
                            proxies={"http": self.proxy, "https": self.proxy} if self.proxy else None)

    def _wait(self) -> None:
        delay = self.cooldown + random.uniform(0, self.jitter) - (time.time() - self._last)
        if delay > 0:
            time.sleep(delay)

    def _get(self, url: str, params: dict | None, headers: dict):
        if self.requests_done >= self.max_requests:
            raise JobsDBBudget()
        self._wait()
        self.requests_done += 1
        try:
            r = self.session.get(url, params=params, headers=headers)
            if r.status_code != 200:
                h = {k.lower(): v for k, v in r.headers.items()}
                body = (r.text or "")[:3000]
                kind = ("challenge Cloudflare" if h.get("cf-mitigated") == "challenge" or "Just a moment" in body
                        else "Cloudflare" if "cloudflare" in h.get("server", "").lower() else h.get("server", "?"))
                self.trace.append(f"{'accueil' if url == JOBSDB_HOME else 'api'} {r.status_code} {kind}")
            return r
        finally:
            self._last = time.time()

    def _forbidden(self) -> None:
        self.forbidden += 1
        self.session = None          # nouvelle session (et nouvelle adresse avec un proxy rotatif)
        if self.forbidden >= self.max_403:
            raise JobsDBBlocked(f"403 x{self.forbidden} après {self.requests_done} requêtes [{' | '.join(self.trace[-4:])}]")
        time.sleep(self.cooldown * 3)

    def _open(self) -> bool:
        """Ouvre une session comme un navigateur : page d'accueil d'abord (cookies), puis l'API."""
        self.session = self.new_session()
        r = self._get(JOBSDB_HOME, None, {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                          "Accept-Language": "en-HK,en;q=0.9"})
        if r.status_code == 403:
            self._forbidden()
            return False
        return True

    def page(self, url: str) -> str:
        for _ in range(4):
            if self.session is None and not self._open():
                continue
            r = self._get(url, None, {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                      "Accept-Language": "en-HK,en;q=0.9", "Referer": JOBSDB_HOME + "jobs"})
            if r.status_code == 200:
                self.forbidden = 0
                return r.text
            if r.status_code == 429:
                retry = r.headers.get("Retry-After", "")
                time.sleep(min(int(retry) if retry.isdigit() else self.cooldown * 10, 300))
                continue
            if r.status_code == 403:
                self._forbidden()
                continue
            raise RuntimeError(f"HTTP {r.status_code}")
        raise JobsDBBlocked(f"échecs répétés après {self.requests_done} requêtes")

    def search(self, params: dict) -> dict:
        html_mode = self.cfg.get("mode", "html") == "html"
        for _ in range(4):
            if self.session is None and not self._open():
                continue
            if html_mode:   # page de résultats publique : les offres y sont incluses en JSON (SEEK_REDUX_DATA)
                q = {"keywords": params["keywords"], "page": params["page"], "sortmode": params.get("sortmode", "ListedDate")}
                if params.get("daterange"):
                    q["daterange"] = params["daterange"]
                r = self._get(JOBSDB_HOME + "jobs", q, {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                                         "Accept-Language": "en-HK,en;q=0.9", "Referer": JOBSDB_HOME})
            else:
                r = self._get(JOBSDB_API, params, {
                    "Accept": "application/json", "Accept-Language": "en-HK,en;q=0.9",
                    "Referer": f"https://hk.jobsdb.com/jobs?keywords={requests.utils.quote(params.get('keywords', ''))}",
                    "seek-request-brand": "jobsdb", "seek-request-country": "HK", "X-Seek-Site": "Chalice"})
            if r.status_code == 200:
                self.forbidden = 0
                if not html_mode:
                    return r.json()
                data = parse_jobsdb_html(r.text)
                if data is None:
                    self.trace.append("html 200 sans données : " + re.sub(r"\s+", " ", r.text[:300]))
                    raise RuntimeError("page de résultats JobsDB illisible (format changé ?)")
                return data
            if r.status_code == 429:   # on respecte la pause demandée par le site
                retry = r.headers.get("Retry-After", "")
                time.sleep(min(int(retry) if retry.isdigit() else self.cooldown * 10, 300))
                continue
            if r.status_code == 403:
                self._forbidden()
                continue
            raise RuntimeError(f"HTTP {r.status_code} JobsDB : {r.text[:150]!r}")
        raise JobsDBBlocked(f"échecs répétés après {self.requests_done} requêtes")


def _find_jobs(node, depth: int = 0):
    """Cherche dans le JSON de la page la liste d'offres (objets avec id, title et listingDate)."""
    if depth > 12:
        return None
    if isinstance(node, list) and node and all(isinstance(x, dict) for x in node) \
            and all("id" in x and "title" in x for x in node[:3]) and any("listingDate" in x or "advertiser" in x for x in node[:3]):
        return node
    children = node.values() if isinstance(node, dict) else node if isinstance(node, list) else []
    for c in children:
        found = _find_jobs(c, depth + 1)
        if found is not None:
            return found
    return None


def _find_key(node, key: str, depth: int = 0):
    if depth > 12:
        return None
    if isinstance(node, dict):
        if key in node and isinstance(node[key], int):
            return node[key]
        node = node.values()
    if isinstance(node, (list, type({}.values()))):
        for c in node:
            v = _find_key(c, key, depth + 1)
            if v is not None:
                return v
    return None


def parse_jobsdb_html(html: str) -> dict | None:
    m = re.search(r"window\.SEEK_REDUX_DATA\s*=\s*", html)
    if not m:
        return None
    try:
        blob, _ = json.JSONDecoder().raw_decode(html[m.end():].replace("undefined", "null"))
    except ValueError:
        return None
    jobs = _find_jobs(blob)
    if jobs is None:
        return {"data": [], "totalCount": _find_key(blob, "totalCount") or 0} if _find_key(blob, "totalCount") == 0 else None
    return {"data": jobs, "totalCount": _find_key(blob, "totalCount")}


def parse_jobsdb_detail(html: str) -> str:
    """Texte complet d'une annonce JobsDB (page publique /job/<id>)."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    node = soup.select_one('[data-automation="jobAdDetails"]')
    if node:
        return clean_text(node.get_text(" ", strip=True), 4000)
    m = re.search(r"window\.SEEK_REDUX_DATA\s*=\s*", html)
    if m:   # repli : le texte de l'annonce est dans le JSON de la page, en HTML
        try:
            blob, _ = json.JSONDecoder().raw_decode(html[m.end():].replace("undefined", "null"))
        except ValueError:
            blob = None
        best = ""

        def walk(n, depth=0):
            nonlocal best
            if depth > 14:
                return
            if isinstance(n, dict):
                c = n.get("content")
                if isinstance(c, str) and len(c) > len(best):
                    best = c
                for v in n.values():
                    walk(v, depth + 1)
            elif isinstance(n, list):
                for v in n:
                    walk(v, depth + 1)
        walk(blob)
        if best:
            return clean_text(BeautifulSoup(best, "html.parser").get_text(" ", strip=True), 4000)
    return ""


def fill_jobsdb_descriptions(new_rows: list[dict], history: dict, cfg: dict) -> set[str]:
    """Description complète des offres JobsDB (les extraits de la recherche font une phrase), au même rythme lent
    que la recherche. Les nouvelles offres d'abord, puis celles des 14 derniers jours restées sans description.
    Renvoie les clés des nouveaux postes de recherche universitaires hors thématique, à écarter."""
    client = _JOBSDB_CLIENT
    limit = int(cfg.get("descriptions_max", 80))
    if client is None or limit <= 0:
        return set()
    recent = (dt.date.today() - dt.timedelta(days=14)).isoformat()
    new_keys = {r["key"] for r in new_rows}

    def short(r):
        return "jobsdb" in r.get("sources", "") and len(r.get("snippet", "")) < 300 and "hk.jobsdb.com/job/" in r.get("url", "")
    todo = [r for r in new_rows if short(r)]
    keep_old = cfg.get("_still_relevant") or (lambda title: True)   # anciennes offres que les filtres actuels gardent
    todo += [r for r in sorted(history.values(), key=lambda r: r.get("first_seen", ""), reverse=True)
             if r["key"] not in new_keys and r.get("first_seen", "") >= recent and short(r) and keep_old(r["title"])]
    todo = todo[:limit]
    client.max_requests = client.requests_done + len(todo) + 2
    got, stop, old_touched = 0, "", {}
    for r in todo:
        if out_of_time():
            stop = "budget temps"
            break
        jid = re.search(r"/job/(\d+)", r["url"]).group(1)
        try:
            text = parse_jobsdb_detail(client.page(f"{JOBSDB_HOME}job/{jid}"))
        except (JobsDBBlocked, JobsDBBudget) as exc:
            stop = f"arrêt : {exc}"
            break
        except Exception as exc:
            log_error("description jobsdb", f"{r['url']} : {exc!r}"[:200])
            continue
        if len(text) >= 200:
            r["snippet"] = text
            got += 1
            if r["key"] not in new_keys:
                old_touched.setdefault(r["first_seen"], {})[r["key"]] = text
    # les offres déjà livrées les jours précédents : on complète aussi leur fichier du jour
    for day, texts in old_touched.items():
        f = DATA / "new" / f"{day}.csv"
        rows = read_csv(f)
        for row in rows:
            if row.get("key") in texts:
                row["snippet"] = texts[row["key"]]
        if rows:
            write_csv(f, rows, NEW_FIELDS)
    n_old = sum(len(v) for v in old_touched.values())
    if todo:
        log_error("descriptions jobsdb", f"{got}/{len(todo)} descriptions récupérées, dont {n_old} pour des offres déjà livrées"
                  + (f", {stop}" if stop else ""))

    # postes de recherche universitaires : gardés seulement si l'annonce complète parle d'IA, de données…
    u = cfg.get("_universities") or {}
    if not u.get("role_regex") or not u.get("relevance_regex"):
        return set()
    role, rel = re.compile(u["role_regex"]), re.compile(u["relevance_regex"])
    return {r["key"] for r in new_rows if r.get("sources") == "jobsdb" and role.search(r["title"])
            and len(r.get("snippet", "")) >= 300 and not rel.search(r["title"] + " " + r["snippet"])}


def jobsdb_offer(j: dict) -> dict:
    locs = j.get("locations") or [{}]
    loc = (locs[0] or {}).get("label") or ""
    if "hong kong" not in loc.lower():
        loc = f"{loc}, Hong Kong" if loc else "Hong Kong"   # les libellés JobsDB sont des quartiers (Kwun Tong…)
    teaser = " ".join([j.get("teaser") or ""] + list(j.get("bulletPoints") or []))
    company = (j.get("advertiser") or {}).get("description") or j.get("companyName") or ""
    return make_offer("jobsdb", j.get("title"), company, loc, f"https://hk.jobsdb.com/job/{j.get('id', '')}", "",
                      j.get("listingDate") or "", teaser)


def from_jobsdb(cfg: dict) -> list[dict]:
    proxy = proxy_for_country(os.environ.get("PROXY_URL", "").strip(), "hk") if cfg.get("use_proxy", True) else ""
    state_path = DATA / JOBSDB_STATE
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    seen: dict[str, str] = state.get("seen", {})
    terms = list(cfg.get("terms", ["intern"]))
    start = int(state.get("next_term", 0)) % max(len(terms), 1)
    client = JobsDBClient(cfg, proxy)
    global _JOBSDB_CLIENT
    _JOBSDB_CLIENT = client
    out: list[dict] = []
    today = dt.date.today().isoformat()
    next_term, stop = 0, "terminé"

    try:
        for k in range(len(terms)):
            i = (start + k) % len(terms)
            next_term = i
            if out_of_time():
                stop = "budget temps"
                break
            for page in range(1, int(cfg.get("max_pages_per_term", 5)) + 1):
                data = client.search({"siteKey": "HK-Main", "sourcesystem": "houston", "locale": "en-HK",
                                      "keywords": terms[i], "page": page, "pageSize": int(cfg.get("page_size", 30)),
                                      "sortmode": "ListedDate", "daterange": int(cfg.get("daterange_days", 14))})
                jobs = data.get("data") or []
                fresh = [j for j in jobs if str(j.get("id")) not in seen]
                for j in fresh:
                    seen[str(j.get("id"))] = today
                    out.append(jobsdb_offer(j))
                # tri par date : une page sans nouveauté veut dire qu'on a rattrapé le passage précédent
                total = data.get("totalCount")
                got = (got if page > 1 else 0) + len(jobs)
                if not fresh or not jobs or (isinstance(total, int) and got >= total):
                    break
        else:
            next_term = 0
    except JobsDBBudget:
        stop = "plafond de requêtes atteint, reprise au prochain passage"
    except JobsDBBlocked as exc:
        stop = f"bloqué ({exc})"
        log_error(f"jobsdb '{terms[next_term]}'", f"{exc}, reprise au prochain passage")
    except Exception as exc:
        stop = f"erreur {exc!r}"[:200]
        log_error(f"jobsdb '{terms[next_term]}'", exc)

    keep = (dt.date.today() - dt.timedelta(days=int(cfg.get("seen_keep_days", 60)))).isoformat()
    state = {"next_term": next_term, "last_run": dt.datetime.now().isoformat(timespec="seconds"),
             "last_stop": stop, "last_requests": client.requests_done, "last_offers": len(out),
             "seen": {k: v for k, v in seen.items() if v >= keep}}
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"jobsdb : {len(out)} offres nouvelles, {client.requests_done} requêtes, {stop}")
    return out


def fetch_html(url: str, proxy: str) -> str:
    for px in ([None, proxy] if proxy else [None]):
        try:
            r = requests.get(url, timeout=40, headers={"User-Agent": UA["User-Agent"], "Accept-Language": "en-HK,en;q=0.9"},
                             proxies={"http": px, "https": px} if px else None)
            if r.status_code == 200 and len(r.text) > 500:
                return r.text
        except Exception:
            continue
    raise RuntimeError(f"page illisible : {url}")


def from_universities(cfg: dict) -> list[dict]:
    """Postes de recherche publiés sur les sites RH des universités (absents de LinkedIn).
    Analyse générique : chaque lien de la page, avec le texte de sa ligne de tableau ou de liste."""
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin

    role = re.compile(cfg["role_regex"])
    relevant = re.compile(cfg["relevance_regex"])
    proxy = proxy_for_country(os.environ.get("PROXY_URL", "").strip(), "hk")
    out = []
    for page in cfg.get("pages", []):
        seen, n, fetched = set(), 0, 0
        for url in page.get("urls") or [page["url"]]:
            try:
                soup = BeautifulSoup(fetch_html(url, proxy), "html.parser")
                fetched += 1
            except Exception as exc:
                log_error(f"université {page['name']}", exc)
                continue
            boxes = []
            # 1) lignes de tableau (certains sites, comme PolyU, n'ont pas de lien dans la ligne : l'identifiant suffit)
            for tr in soup.find_all("tr"):
                a = tr.find("a", href=True)
                text = re.sub(r"\s+", " ", tr.get_text(" ", strip=True))[:400]
                href = urljoin(url, a["href"]) if a else ""
                if not href and page.get("id_regex"):
                    m = re.search(page["id_regex"], text)
                    href = page["detail_url"].format(id=m.group(1)) if m else ""
                boxes.append((text, href, a.get_text(" ", strip=True) if a else ""))
            # 2) liens hors tableau (listes, cartes)
            for a in soup.find_all("a", href=True):
                if a.find_parent("tr"):
                    continue
                box = a.find_parent(["li", "article"]) or a.parent
                boxes.append((re.sub(r"\s+", " ", box.get_text(" ", strip=True))[:400], urljoin(url, a["href"]),
                              a.get_text(" ", strip=True)))
            for text, href, link_text in boxes:
                if not href or href in seen or not role.search(text) or not relevant.search(text):
                    continue
                if re.search(r"(?i)professor|post-?doc|research fellow", text) and not re.search(r"(?i)research assistant|project assistant|junior research", link_text or text[:150]):
                    continue
                seen.add(href)
                title = link_text if link_text and role.search(link_text) and link_text.lower() != "read more" \
                    else (role.search(text).group(0) + " — " + text[:120]).strip()
                date = ""
                m = re.search(page.get("date_from_id", r"$^"), href)
                if m:
                    yy, mm, dd = m.group(1)[:2], m.group(1)[2:4], m.group(1)[4:6]
                    date = f"20{yy}-{mm}-{dd}"
                out.append(make_offer(f"univ:{page['name']}", title, page["company"], "Hong Kong", href, href, date, text))
                n += 1
        if fetched and n == 0:
            log_error(f"université {page['name']}", "aucun poste pertinent repéré (structure de page à vérifier)")
    return out


def fill_linkedin_descriptions(rows: list[dict], limit: int) -> None:
    """Description complète des nouvelles offres LinkedIn (via proxy), pour que le tri lise l'annonce."""
    from bs4 import BeautifulSoup
    from concurrent.futures import ThreadPoolExecutor

    proxy = os.environ.get("PROXY_URL", "").strip()
    todo = [r for r in rows if "linkedin" in r.get("sources", "") and len(r.get("snippet", "")) < 200
            and re.search(r"(\d{8,})", r.get("url", ""))][:limit]
    if not proxy or not todo:
        return

    def one(r: dict) -> None:
        if out_of_time():
            return
        jid = re.search(r"(\d{8,})", r["url"]).group(1)
        try:
            html = li_get(LI_POSTING.format(jid), None, proxy, tries=3)
            d = BeautifulSoup(html, "html.parser").select_one("div.show-more-less-html__markup")
            if d:
                r["snippet"] = clean_text(d.get_text(" ", strip=True), 2500)
        except RateLimited:
            pass

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, todo))
    got = sum(1 for r in todo if len(r.get("snippet", "")) >= 200)
    log_error("descriptions linkedin", f"{got}/{len(todo)} descriptions récupérées pour les nouvelles offres")


# ---------------------------------------------------------------- pipeline

def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def run(skip_jobspy: bool = False) -> dict:
    cfg = yaml.safe_load((CONFIG / "searches.yaml").read_text(encoding="utf-8"))
    if os.environ.get("HOURS_OLD", "").strip():   # rattrapage ponctuel (ex. 720 = 30 jours), lancé à la main
        cfg["hours_old"] = int(os.environ["HOURS_OLD"])
    emp_cfg = yaml.safe_load((CONFIG / "employers.yaml").read_text(encoding="utf-8")) or {}
    employers: list[dict] = emp_cfg.get("employers") or []
    known_emp = {employer_id(e) for e in employers}

    title_ok = re.compile(cfg["title_must_match"])
    title_bad = re.compile(cfg["title_exclude"])
    title_off = re.compile(cfg["title_out_of_profile"]) if cfg.get("title_out_of_profile") else None
    title_rescue = re.compile(cfg["title_rescue"]) if cfg.get("title_rescue") else None
    loc_kw = cfg["location_keywords"]

    raw: list[dict] = []
    if not skip_jobspy:
        if "linkedin" in cfg["sites"]:
            raw += from_linkedin(cfg, os.environ.get("PROXY_URL", "").strip())
        raw += from_jobspy(cfg)

    # Découverte : nouveaux employeurs à partir des liens directs JobSpy (avant de lire les sites carrière)
    discovered = 0
    for o in raw:
        ats = detect_ats(o.get("url_direct") or o.get("url"))
        if ats and employer_id(ats) not in known_emp:
            ats.update({"name": o["company"], "added": dt.date.today().isoformat(), "via": "auto", "active": True})
            employers.append(ats)
            known_emp.add(employer_id(ats))
            discovered += 1

    raw += from_employers(employers)
    if (cfg.get("universities") or {}).get("enabled"):
        raw += from_universities(cfg["universities"])
    if (cfg.get("jobsdb") or {}).get("enabled"):
        raw += from_jobsdb(cfg["jobsdb"])
    if (cfg.get("mycareersfuture") or {}).get("enabled"):
        raw += from_mycareersfuture(cfg["mycareersfuture"])

    # Filtrage : titre de stage, pas de poste senior ; zone vérifiée pour les sources non géolocalisées
    kept, excluded = [], []
    for o in raw:
        is_univ = o["source"].startswith("univ:")
        if not o["title"] or (not is_univ and not title_ok.search(o["title"])) or title_bad.search(o["title"]):
            continue
        if not o["source"].startswith("jobspy") and not location_ok(o["location"], loc_kw):
            continue
        kind = "univ" if o["source"].startswith("univ:") else ("ats" if o["source"].startswith("ats:") else "")
        max_age = (cfg.get("max_age_days") or {}).get(kind)
        if max_age and o["date_posted"]:
            try:
                if (dt.date.today() - dt.date.fromisoformat(o["date_posted"])).days > int(max_age):
                    continue
            except ValueError:
                pass
        o["key"] = offer_key(o["company"], o["title"], o["location"])
        generic = o["source"] in cfg.get("require_relevant_title_for", [])
        if (title_off and title_off.search(o["title"]) and not (title_rescue and title_rescue.search(o["title"]))) \
                or (generic and title_rescue and not title_rescue.search(o["title"])):
            excluded.append(o)
            continue
        kept.append(o)

    # Regroupement par offre (une offre vue par plusieurs sources = une ligne)
    merged: dict[str, dict] = {}
    for o in kept:
        m = merged.get(o["key"])
        if m is None:
            m = dict(o)
            m["sources"] = {o["source"]}
            merged[o["key"]] = m
        else:
            m["sources"].add(o["source"])
            for f in ("url_direct", "date_posted", "snippet"):
                if not m.get(f) and o.get(f):
                    m[f] = o[f]
            # un lien direct vers le site de l'entreprise vaut mieux qu'un lien d'agrégateur
            if m["url"].find("linkedin.com") >= 0 and o["source"].startswith("ats:"):
                m["url"] = o["url"]

    # Fusion avec l'historique
    today = dt.date.today().isoformat()
    history = {r["key"]: r for r in read_csv(DATA / "offers.csv")}
    seen_urls = {r["url"] for r in history.values() if r.get("url")}
    new_rows = []
    for key, m in merged.items():
        srcs = sorted(m["sources"])
        if key in history:
            h = history[key]
            h["last_seen"] = today
            h["sources"] = ";".join(sorted(set(filter(None, h["sources"].split(";"))) | set(srcs)))
            for f in ("url_direct", "date_posted", "snippet"):
                if not h.get(f) and m.get(f):
                    h[f] = m[f]
            continue
        if m["url"] and m["url"] in seen_urls:
            continue
        row = {**m, "sources": ";".join(srcs), "first_seen": today, "last_seen": today}
        history[key] = row
        new_rows.append(row)

    if (cfg.get("jobsdb") or {}).get("enabled"):
        def still_relevant(title: str) -> bool:
            return bool(title_rescue and title_rescue.search(title)) and not title_bad.search(title)
        off_topic = fill_jobsdb_descriptions(new_rows, history, {**cfg["jobsdb"], "_universities": cfg.get("universities"),
                                                                 "_still_relevant": still_relevant})
        for r in [r for r in new_rows if r["key"] in off_topic]:
            excluded.append({**r, "source": r["sources"]})
            del history[r["key"]]
        new_rows = [r for r in new_rows if r["key"] not in off_topic]
    fill_linkedin_descriptions(new_rows, int(cfg.get("linkedin_new_descriptions_max", 400)))
    write_csv(DATA / "offers.csv", sorted(history.values(), key=lambda r: (r["first_seen"], r["company"])), OFFER_FIELDS)
    # plusieurs collectes le même jour : on complète le fichier du jour au lieu de l'écraser
    day_file = DATA / "new" / f"{today}.csv"
    previous = [r for r in read_csv(day_file) if r.get("key") not in {n["key"] for n in new_rows}]
    write_csv(day_file, previous + new_rows, NEW_FIELDS)
    ex_seen = {}
    for o in excluded:
        ex_seen.setdefault(o["key"], o)
    write_csv(DATA / "excluded" / f"{today}.csv", list(ex_seen.values()), ["key", "source", "title", "company", "location", "url"])

    # Couverture : ce que chaque source apporte
    stats: dict[str, dict] = {}
    new_keys = {r["key"] for r in new_rows}
    for key, m in merged.items():
        for s in m["sources"]:
            st = stats.setdefault(s, {"found": 0, "new": 0, "only_here": 0})
            st["found"] += 1
            st["new"] += key in new_keys
            st["only_here"] += len(m["sources"]) == 1
    cov_path = DATA / "coverage.csv"
    cov = read_csv(cov_path)
    for s, st in sorted(stats.items()):
        cov.append({"date": today, "source": s, **st})
    cov.append({"date": today, "source": "TOTAL", "found": len(merged), "new": len(new_rows),
                "only_here": f"employeurs_suivis={sum(1 for e in employers if e.get('active', True))};decouverts={discovered}"})
    write_csv(cov_path, cov, ["date", "source", "found", "new", "only_here"])

    (CONFIG / "employers.yaml").write_text(
        (CONFIG / "employers.yaml").read_text(encoding="utf-8").split("employers:")[0]
        + yaml.safe_dump({"employers": employers}, allow_unicode=True, sort_keys=False, width=200),
        encoding="utf-8")
    (DATA / "errors.log").write_text("\n".join(errors) + ("\n" if errors else ""), encoding="utf-8")

    summary = {"date": today, "brut": len(raw), "retenues_apres_filtre": len(kept), "offres_distinctes": len(merged),
               "nouvelles": len(new_rows), "hors_profil_ecartees": len({o["key"] for o in excluded}), "employeurs_decouverts": discovered, "erreurs": len(errors)}
    print(json.dumps(summary, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    try:
        run(skip_jobspy="--no-jobspy" in sys.argv)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
