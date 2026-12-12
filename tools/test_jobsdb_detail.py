"""Vérifie la lecture de quelques pages d'offres JobsDB (4 requêtes + accueil). Écrit data/jobsdb_test/detail.txt."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yaml  # noqa: E402

import collect  # noqa: E402

IDS = ["96363608", "96292563", "96405355", "96389722"]   # Qube, CUHK, Bosch, Gf Holdings (offres du 10/12)
cfg = yaml.safe_load((collect.CONFIG / "searches.yaml").read_text(encoding="utf-8"))["jobsdb"]
proxy = collect.proxy_for_country(os.environ.get("PROXY_URL", "").strip(), "hk")
client = collect.JobsDBClient({**cfg, "max_requests": 20}, proxy)
lines = []
for jid in IDS:
    try:
        html = client.page(f"{collect.JOBSDB_HOME}job/{jid}")
        text = collect.parse_jobsdb_detail(html)
        marker = "jobAdDetails" in html
        lines.append(f"{jid} : {len(text)} caractères (bloc jobAdDetails : {marker}) | {text[:160]!r}")
    except Exception as exc:
        lines.append(f"{jid} : {exc!r}"[:300])
lines.append("refus : " + " | ".join(client.trace))
out = collect.DATA / "jobsdb_test"
out.mkdir(parents=True, exist_ok=True)
(out / "detail.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines))
