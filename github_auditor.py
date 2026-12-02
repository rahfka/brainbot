import os
import json
import datetime
import requests
from google import genai

# --- CONFIGURATION ---
GITHUB_USER = "rahfka"
BRAINBOT_REPO = "Brainbot"  # Remplacez par le nom exact de votre dépôt Brainbot si différent

# Liste de vos dépôts à surveiller (ajustez les noms exacts tels qu'ils apparaissent sur GitHub)
REPOS_TO_AUDIT = [
    "Brainbot",
    "mon-bot-crypto",
    "actutv09",
    "nailsbypam",
    "Assistant-Perso",
    "BMED",
]

# Fichiers sensibles que l'agent a INTERDICTION de modifier automatiquement
FORBIDDEN_FILES = [".env", "secrets.json", "requirements.txt", "STATE.md"]

GITHUB_TOKEN = os.environ.get("GH_PAT")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

HEADERS = {
    "Authorization": f"Bearer {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


def get_file_content(repo: str, path: str) -> str:
    """Récupère le contenu texte d'un fichier sur GitHub."""
    url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/contents/{path}"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return ""
    data = resp.json()
    import base64
    return base64.b64decode(data.get("content", "")).decode("utf-8", errors="ignore")


def get_recent_commits(repo: str, limit: int = 3) -> str:
    """Récupère les derniers commits pour voir ce qui a bougé récemment."""
    url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/commits?per_page={limit}"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return "Impossible de lire les commits (dépôt introuvable ou privé sans accès)."
    commits = resp.json()
    lines = []
    for c in commits:
        msg = c["commit"]["message"].splitlines()[0]
        date = c["commit"]["author"]["date"]
        lines.append(f"- [{date}] {msg}")
    return "\n".join(lines) if lines else "Aucun commit récent."


def get_repo_main_files(repo: str) -> dict:
    """Récupère la liste des fichiers Python/HTML à la racine du dépôt."""
    url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/contents/"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    if resp.status_code != 200:
        return {}
    files = {}
    for item in resp.json():
        name = item.get("name", "")
        if name.endswith(".py") and name not in FORBIDDEN_FILES and item.get("size", 0) < 40000:
            files[name] = get_file_content(repo, name)
    return files


def create_github_issue(repo: str, title: str, body: str):
    """Ouvre un rapport (Issue) propre sur le dépôt Brainbot."""
    url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/issues"
    payload = {
        "title": title,
        "body": body,
        "labels": ["agent-audit"],
    }
    resp = requests.post(url, headers=HEADERS, json=payload, timeout=15)
    if resp.status_code == 201:
        print(f"Rapport publié avec succès : {resp.json().get('html_url')}")
    else:
        print(f"Erreur création issue ({resp.status_code}) : {resp.text}")


def create_safe_pr(repo: str, file_path: str, new_content: str, title: str, explanation: str):
    """Crée une branche à part et ouvre une Pull Request sans jamais toucher à main."""
    if file_path in FORBIDDEN_FILES or not file_path.endswith(".py"):
        print(f"Modification bloquée par sécurité sur : {file_path}")
        return

    # 1. Récupérer le SHA de la branche main
    ref_url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/git/ref/heads/main"
    ref_resp = requests.get(ref_url, headers=HEADERS, timeout=15)
    if ref_resp.status_code != 200:
        print(f"Branche main introuvable sur {repo}")
        return
    main_sha = ref_resp.json()["object"]["sha"]

    # 2. Créer une branche dédiée
    branch_name = f"agent/fix-{datetime.datetime.utcnow().strftime('%Y%m%d-%H%M%S')}"
    create_ref_url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/git/refs"
    requests.post(
        create_ref_url,
        headers=HEADERS,
        json={"ref": f"refs/heads/{branch_name}", "sha": main_sha},
        timeout=15,
    )

    # 3. Récupérer le SHA actuel du fichier à modifier
    file_url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/contents/{file_path}"
    file_resp = requests.get(file_url, headers=HEADERS, timeout=15)
    if file_resp.status_code != 200:
        return
    file_sha = file_resp.json()["sha"]

    # 4. Pousser la modification sur la branche dédiée uniquement
    import base64
    encoded_content = base64.b64encode(new_content.encode("utf-8")).decode("utf-8")
    update_resp = requests.put(
        file_url,
        headers=HEADERS,
        json={
            "message": f"[Agent Audit] {title}",
            "content": encoded_content,
            "sha": file_sha,
            "branch": branch_name,
        },
        timeout=15,
    )
    if update_resp.status_code not in (200, 201):
        print(f"Échec mise à jour fichier sur branche : {update_resp.text}")
        return

    # 5. Ouvrir la Pull Request
    pr_url = f"https://api.github.com/repos/{GITHUB_USER}/{repo}/pulls"
    pr_resp = requests.post(
        pr_url,
        headers=HEADERS,
        json={
            "title": f"[Proposition Agent] {title}",
            "head": branch_name,
            "base": "main",
            "body": (
                "### Proposition automatique de l'agent BrainBot\n\n"
                f"{explanation}\n\n"
                "> **Sécurité :** Aucune modification n'a été appliquée en production. "
                "Vérifiez les changements ci-dessous avant de cliquer sur *Merge pull request*."
            ),
        },
        timeout=15,
    )
    if pr_resp.status_code == 201:
        print(f"Pull Request ouverte : {pr_resp.json().get('html_url')}")


def run_audit():
    if not GITHUB_TOKEN or not GEMINI_API_KEY:
        raise RuntimeError("Variables GH_PAT ou GEMINI_API_KEY manquantes dans GitHub Secrets.")

    state_md = get_file_content(BRAINBOT_REPO, "STATE.md")
    if not state_md:
        state_md = "Aucun fichier STATE.md trouvé. Appliquer la prudence maximale."

    # Collecte de l'état de tous les dépôts
    ecosystem_snapshot = {}
    for repo in REPOS_TO_AUDIT:
        ecosystem_snapshot[repo] = {
            "recent_commits": get_recent_commits(repo),
            "python_files": get_repo_main_files(repo),
        }

    client = genai.Client(api_key=GEMINI_API_KEY)

    prompt = f"""
Tu es l'agent superviseur technique de l'écosystème BrainBot (utilisateur GitHub: {GITHUB_USER}).
Voici le fichier de référence STATE.md qui contient les règles strictes :
---
{state_md}
---

Voici l'état actuel des dépôts (derniers commits et scripts Python) :
---
{json.dumps(ecosystem_snapshot, ensure_ascii=False)[:90000]}
---

TA MISSION :
1. Vérifie s'il y a un risque qu'une modification récente sur Brainbot ou un satellite casse un autre bot (ex: changement d'URL, de clé API, d'endpoint, erreur de syntaxe ou bug évident).
2. Propose des améliorations concrètes et simples à comprendre (en français clair, sans jargon inutile).
3. Si et SEULEMENT SI tu détectes un bug clair et sûr à corriger dans UN SEUL fichier Python non interdit, tu peux proposer un correctif complet. Sinon, laisse `proposed_fix` à null.

Réponds STRICTEMENT au format JSON valide suivant (sans texte autour) :
{{
  "summary_markdown": "Rapport clair en français avec : 1) État global, 2) Alertes anti-casse, 3) Idées d'améliorations par bot",
  "proposed_fix": null
}}
Ou si un correctif chirurgical est vraiment nécessaire :
{{
  "summary_markdown": "...",
  "proposed_fix": {{
    "repo": "nom-exact-du-repo",
    "file_path": "nom_du_fichier.py",
    "title": "Titre court de la correction",
    "explanation": "Explication simple de pourquoi ce changement est utile et sans danger",
    "full_new_code": "LE CODE COMPLET DU FICHIER CORRIGE"
  }}
}}
"""

    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
    )

    raw_text = response.text.strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    result = json.loads(raw_text)

    # 1. Publier le rapport lisible dans les Issues de Brainbot
    today = datetime.date.today().isoformat()
    create_github_issue(
        repo=BRAINBOT_REPO,
        title=f"Rapport de contrôle BrainBot & Satellites — {today}",
        body=result["summary_markdown"],
    )

    # 2. Si une correction sûre est proposée, ouvrir une Pull Request encadrée
    fix = result.get("proposed_fix")
    if fix and isinstance(fix, dict) and fix.get("full_new_code"):
        create_safe_pr(
            repo=fix["repo"],
            file_path=fix["file_path"],
            new_content=fix["full_new_code"],
            title=fix["title"],
            explanation=fix["explanation"],
        )


if __name__ == "__main__":
    run_audit()
