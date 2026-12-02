# STATE.md — Écosystème BrainBot & 5 Satellites

Dernière mise à jour : 2026-12-03
Compte GitHub : https://github.com/rahfka

---

## 1. Règles d'or & Limites de l'agent de contrôle
Ces règles s'imposent à tout assistant ou script automatisé intervenant sur le code :

1. **Isolation stricte (Anti-régression) :** Ne jamais modifier un satellite marqué `STABLE` lors d'un travail sur un autre bot.
2. **Protection du coffre-fort API :** `Brainbot` centralise et distribue les clés API aux satellites. Ne jamais modifier le format des réponses d'authentification/distribution de clés ni exposer de secrets dans le code ou les logs.
3. **Validation obligatoire :** Toute proposition de modification générée par un agent doit passer par une branche dédiée (`agent/fix-...` ou `agent/opti-...`) et une **Pull Request** — aucun push direct sur `main` sans validation.
4. **Périmètre des modifications autorisées :**
   - *Autorisé en PR :* corrections de bugs ciblées, gestion d'erreurs, optimisation de requêtes, ajout de logs/healthchecks, mise à jour de ce `STATE.md`.
   - *Interdit sans accord explicite :* changement de logique métier (stratégie de trading, règles de publication, logique de pronostics), suppression de routes API, modification de schéma de base de données.

---

## 2. Architecture & Cartographie des bots

### Cerveau central : `Brainbot`
- **Dépôt GitHub :** `rahfka/Brainbot` (à ajuster si le nom exact diffère)
- **Rôle :**
  1. Contrôle l'état général (healthcheck / monitoring) de l'ensemble des 5 satellites.
  2. Garde en sécurité et met à disposition les clés API pour lui-même et pour les satellites qui en ont besoin.
- **Points critiques :** Endpoints de distribution des clés API, boucle de vérification d'état, gestion des permissions d'accès des satellites.
- **Statut :** `EN COURS` (ajout du contrôle GitHub et supervision globale)

---

### Satellite 1 : `mon bot crypto`
- **Dépôt GitHub :** `rahfka/mon-bot-crypto` (Render)
- **Rôle :** Exécute des trades automatisés en ligne sur **Hyperliquid**.
- **Dépendances :** Récupère ses clés/configurations nécessaires via `Brainbot` + API Hyperliquid.
- **Points critiques :** Exécution des ordres, gestion des positions et du risque — **aucune interruption ou modification de logique tolérée sans demande explicite**.
- **Statut :** `STABLE`

---

### Satellite 2 : `actutv09`
- **Dépôt GitHub :** `rahfka/actutv09` (GitHub Actions / Cron)
- **Rôle :** Effectue des recherches d'actualités en ligne, rédige des articles sur l'**Ariège (Midi-Pyrénées)** et l'**actualité internationale (Monde)**, puis les publie automatiquement sur votre site **WordPress**.
- **Dépendances :** Clés API (LLM / recherche) fournies par `Brainbot` + API REST WordPress.
- **Points critiques :** Formatage des articles, catégories WordPress, planification cron.
- **Statut :** `STABLE`

---

### Satellite 3 : `nailsbypam`
- **Dépôt GitHub :** `rahfka/nailsbypam` (Render + Base de données)
- **Rôle :** Bot associé à une application web permettant la prise de rendez-vous en ligne.
- **Dépendances :** Base de données des créneaux/rendez-vous + clés éventuelles via `Brainbot`.
- **Points critiques :** Disponibilité des créneaux, validation des réservations, interface web client/admin.
- **Statut :** `STABLE`

---

### Satellite 4 : `Assistant-Perso`
- **Dépôt GitHub :** `rahfka/Assistant-Perso` (Render + cron-job.org)
- **Rôle :** Assistant pédagogique conçu pour aider un élève de **4ème (collège)** dans ses devoirs et révisions.
- **Dépendances :** Clé API Gemini (`google-genai`) récupérée via `Brainbot`.
- **Points critiques :** Ton pédagogique adapté au niveau 4ème, disponibilité continue via ping cron.
- **Statut :** `STABLE`

---

### Satellite 5 : `BMED`
- **Dépôt GitHub :** `rahfka/BMED` (ou `betpulse-pro`)
- **Rôle :** Analyse les données sportives et génère des pronostics sur les matchs de **football** et de **tennis**.
- **Dépendances :** Sources de données/cotes sportives + clés API via `Brainbot`.
- **Points critiques :** Calculs de probabilités/pronostics, récupération des calendriers de matchs.
- **Statut :** `STABLE`

---

## 3. Contrats & Communications inter-bots
- **Flux `Satellites -> Brainbot` :**
  - Requête de récupération des clés API au démarrage ou à la demande.
  - Exposition d'une route `/health` (ou ping) interrogée par `Brainbot` pour vérifier que chaque bot est actif.
- **Règle d'évolution :** Si `Brainbot` change la manière dont il sert les clés API, les 5 satellites doivent être vérifiés en même temps avant déploiement.

---

## 4. Journal d'avancement (À mettre à jour à chaque session)
- **État actuel :**
  - Les 5 satellites (`mon bot crypto`, `actutv09`, `nailsbypam`, `Assistant-Perso`, `BMED`) sont en place.
  - `Brainbot` gère l'état général et la distribution des clés API.
- **Prochaine étape :**
  - Mettre en place dans `Brainbot` l'agent de contrôle GitHub qui audite les dépôts `rahfka/*`, détecte les anomalies ou améliorations possibles, et ouvre une **Pull Request** limitée sans toucher directement à la production.
