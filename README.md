# Veille stages

Collecte nocturne d'offres de stage (Hong Kong, Singapour, Chine, Taipei, Séoul, Tokyo), sans IA.
Le tri et la notation sont faits ensuite par une tâche Claude qui lit `data/new/<date>.csv`.

## Fonctionnement

GitHub Actions lance `collect.py` chaque nuit à 23h15 (heure de Paris), puis enregistre les résultats dans le dépôt.

| Source | Ce qu'elle couvre |
|---|---|
| JobSpy (LinkedIn, Indeed, Glassdoor) | Recherches publiques, liste complète, toutes entreprises |
| Sites carrière (`config/employers.yaml`) | Greenhouse, Lever, Ashby, SmartRecruiters, Workday, lus à la source. La liste s'enrichit seule avec les employeurs découverts par JobSpy |
| MyCareersFuture | Portail public de l'emploi à Singapour |
| JobsDB Hong Kong | Recherche publique du site, lue lentement (pause réglable, plafond de requêtes par passage, reprise incrémentale) |

## Fichiers produits

- `data/new/AAAA-MM-JJ.csv` : offres nouvelles du jour, dédoublonnées (format compact pour le tri par Claude)
- `data/offers.csv` : historique de toutes les offres vues, avec leurs sources
- `data/coverage.csv` : par source, nombre d'offres trouvées, nouvelles, et trouvées par cette seule source
- `data/jobsdb_state.json` : où reprendre JobsDB au prochain passage, offres déjà vues, bilan du dernier passage
- `data/errors.log` : erreurs de la dernière nuit (site bloqué, employeur introuvable…)

## Réglages

- `config/searches.yaml` : termes de recherche, zones, filtres de titre et de lieu
- `config/searches.yaml` → `jobsdb` : `cooldown_s` (pause entre requêtes), `max_requests` (plafond par passage), termes
- `config/employers.yaml` : employeurs suivis (ajout manuel possible)

Lancement manuel : onglet **Actions** → « Collecte des offres » → **Run workflow**.
Test hors ligne : `python tests/test_offline.py`.
