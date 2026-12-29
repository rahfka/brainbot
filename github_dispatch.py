"""Déclencheur GitHub : brainbot lance les workflows des bots satellites.

Les runs planifiés GitHub (schedule) sautent des créneaux sur les dépôts
peu actifs (constaté le 2026-12-17 : aucun run ActuTV09 de la journée,
BMED réduit à un run nocturne, keepalive quasi absent). brainbot, lui,
est éveillé en permanence (les scans du bot crypto arrivent toutes les
~30 s) : il déclenche donc les workflows via workflow_dispatch, aux
mêmes horaires que les crons GitHub d'origine, qui restent en secours.

Rattrapage au réveil (constat du 2026-12-29 : crons GitHub muets et
brainbot endormi, dispatchs de 7h et 9h manqués) : la boucle ci-dessous
démarre avec le processus et tourne toutes les 30 s, donc un réveil par
/health ou un redémarrage la relance aussitôt. À chaque tour, si le
dernier créneau impair (7h-21h, heure de Paris) des bots articles
(actu, autodetails) est passé depuis 1 à 90 minutes sans dispatch
connu, il est dispatché immédiatement, une seule fois. On ne rejoue
jamais tous les créneaux manqués : un seul run suffit, chaque bot
applique lui-même son cap journalier d'articles en fail-closed.
brainbot ne connaît pas ce compteur : fail-safe retenu = un seul
dispatch de rattrapage par créneau, borné à 90 minutes de retard et
avant 22h, et seulement si l'historique des runs GitHub (état
persistant, qui couvre aussi un cron de secours ayant tiré pendant le
sommeil) confirme qu'aucun run n'a couvert le créneau. Si cet état est
inconnu (API injoignable ou réponse illisible), pas de rattrapage ce
tour-ci : la boucle réessaie au tour suivant, dans la limite des
90 minutes. Le dispatch à l'heure pile garde son comportement
historique (fail-open) pour ne jamais perdre un créneau normal.

Jeton requis : variable d'environnement GITHUB_DISPATCH_TOKEN
(PAT fine-grained, Actions: lecture/écriture, limité aux dépôts
bot-actutv09, BMED, bot-autodetails). Sans jeton, le déclencheur est
désactivé et le signale dans son statut.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger("github_dispatch")
PARIS = ZoneInfo("Europe/Paris")

# Heures de Paris (le bot ActuTV09 applique lui-même sa fenêtre 7h-22h
# et ses quotas ; BMED et Amigo sont idempotents par construction).
JOBS = [
    {
        "name": "actu",
        "repo": "rahfka/bot-actutv09",
        "workflow": "cron.yml",
        "hours": [7, 9, 11, 13, 15, 17, 19, 21],
        "inputs": {"slot": "auto"},
    },
    {
        "name": "bmed",
        "repo": "rahfka/BMED",
        "workflow": "bmed-bot.yml",
        "hours": [12, 17, 21],
        "inputs": {},
    },
    {
        "name": "autodetails",
        "repo": "rahfka/bot-autodetails",
        "workflow": "cron.yml",
        "hours": [7, 9, 11, 13, 15, 17, 19, 21],
        "inputs": {"slot": "auto"},
    },
    {
        "name": "nailsbypam-tendance",
        "repo": "rahfka/nailsbypam",
        "workflow": "tendance.yml",
        "hours": [9],
        "weekdays": [0],
        "inputs": {},
    },
]

# Rattrapage : bots articles aux créneaux impairs uniquement.
CATCHUP_JOBS = {"actu", "autodetails"}
# Au-delà de 90 minutes de retard, le créneau suivant (2 h plus tard)
# approche : rattraper créerait deux runs quasi simultanés.
CATCHUP_MAX_LATE_MINUTES = 90
# Un run GitHub créé jusqu'à 10 minutes avant le créneau (cron en
# avance ou dispatch manuel) est considéré comme couvrant le créneau.
RUN_COVER_LOOKBACK_MINUTES = 10

_fired: dict[str, str] = {}
_last_result: dict[str, dict] = {}


def slot_key(job: dict, now: datetime) -> str | None:
    """Créneau dû pour ce job à l'instant `now` (heure de Paris), ou None."""
    every = job.get("every_minutes")
    if every:
        if now.minute % every == 0:
            return f"{now:%Y-%m-%d}-{now.hour:02d}-{now.minute // every}"
        return None
    weekdays = job.get("weekdays")
    if weekdays is not None and now.weekday() not in weekdays:
        return None
    if now.hour in job.get("hours", []) and now.minute == 0:
        return f"{now:%Y-%m-%d}-{now.hour:02d}"
    return None


def due_jobs(now: datetime, fired: dict[str, str]) -> list[tuple[dict, str]]:
    """Jobs dont le créneau courant n'a pas encore été déclenché."""
    out = []
    for job in JOBS:
        key = slot_key(job, now)
        if key and fired.get(job["name"]) != key:
            out.append((job, key))
    return out


def catchup_candidates(
    now: datetime, fired: dict[str, str]
) -> list[tuple[dict, str, datetime]]:
    """Dernier créneau impair du jour manqué, par bot article.

    Un seul candidat par job (le créneau le plus récent), seulement si
    son retard est de 1 à CATCHUP_MAX_LATE_MINUTES minutes, avant 22h,
    et si ce créneau n'a pas déjà été dispatché par ce processus.
    Le retard de 0 minute relève du dispatch normal, pas du rattrapage.
    """
    out = []
    if now.hour >= 22:
        return out
    for job in JOBS:
        if job["name"] not in CATCHUP_JOBS:
            continue
        past = [
            h
            for h in job.get("hours", [])
            if h % 2 == 1 and 7 <= h <= 21 and h <= now.hour
        ]
        if not past:
            continue
        slot_dt = now.replace(
            hour=max(past), minute=0, second=0, microsecond=0
        )
        age_minutes = (now - slot_dt).total_seconds() / 60
        if age_minutes < 1 or age_minutes > CATCHUP_MAX_LATE_MINUTES:
            continue
        key = f"{slot_dt:%Y-%m-%d}-{slot_dt.hour:02d}"
        if fired.get(job["name"]) == key:
            continue
        out.append((job, key, slot_dt))
    return out


def status() -> dict:
    return {
        "enabled": bool(os.environ.get("GITHUB_DISPATCH_TOKEN")),
        "catchup": {
            "jobs": sorted(CATCHUP_JOBS),
            "max_late_minutes": CATCHUP_MAX_LATE_MINUTES,
        },
        "jobs": [
            {
                "name": j["name"],
                "repo": j["repo"],
                "workflow": j["workflow"],
                "last_slot": _fired.get(j["name"]),
                "last_result": _last_result.get(j["name"]),
            }
            for j in JOBS
        ],
    }


def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


async def _dispatch(job: dict, token: str) -> tuple[bool, str]:
    url = (
        f"https://api.github.com/repos/{job['repo']}"
        f"/actions/workflows/{job['workflow']}/dispatches"
    )
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                url,
                headers=_headers(token),
                json={"ref": "main", "inputs": job.get("inputs") or {}},
            )
        if resp.status_code == 204:
            return True, "déclenché (204)"
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:  # jamais bloquant pour brainbot
        return False, f"erreur {type(exc).__name__}"


async def _run_exists_since(
    job: dict, token: str, slot_dt: datetime
) -> bool | None:
    """Un run du workflow a-t-il déjà couvert ce créneau ?

    True/False si l'historique GitHub répond, None si l'état est
    inconnu (le rattrapage est alors suspendu, fail-closed).
    """
    url = (
        f"https://api.github.com/repos/{job['repo']}"
        f"/actions/workflows/{job['workflow']}/runs"
    )
    window_start = slot_dt - timedelta(
        minutes=RUN_COVER_LOOKBACK_MINUTES
    )
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(
                url, headers=_headers(token), params={"per_page": 20}
            )
        if resp.status_code != 200:
            return None
        runs = resp.json().get("workflow_runs")
        if not isinstance(runs, list):
            return None
        for run in runs:
            created = datetime.fromisoformat(
                str(run.get("created_at", "")).replace("Z", "+00:00")
            )
            if created.astimezone(PARIS) >= window_start:
                return True
        return False
    except Exception:
        return None


async def _tick(now: datetime, token: str, dispatch=None, run_exists=None) -> None:
    """Un tour de boucle : dispatchs à l'heure, puis rattrapages."""
    dispatch = dispatch or _dispatch
    run_exists = run_exists or _run_exists_since
    for job, key in due_jobs(now, _fired):
        ok, detail = await dispatch(job, token)
        if ok:
            _fired[job["name"]] = key
        _last_result[job["name"]] = {
            "ok": ok,
            "detail": detail,
            "mode": "normal",
            "at": now.isoformat(timespec="seconds"),
        }
        logger.info("dispatch %s -> %s", job["name"], detail)
    for job, key, slot_dt in catchup_candidates(now, _fired):
        exists = await run_exists(job, token, slot_dt)
        if exists is None:
            # État inconnu : pas de rattrapage ce tour-ci (fail-closed),
            # nouvel essai au prochain tour dans la limite des 90 min.
            _last_result[job["name"]] = {
                "ok": False,
                "detail": "rattrapage suspendu : runs GitHub illisibles",
                "mode": "rattrapage",
                "at": now.isoformat(timespec="seconds"),
            }
            logger.warning(
                "rattrapage %s créneau %s suspendu : état des runs inconnu",
                job["name"],
                key,
            )
            continue
        if exists:
            _fired[job["name"]] = key
            _last_result[job["name"]] = {
                "ok": True,
                "detail": "rattrapage inutile : run déjà présent",
                "mode": "rattrapage",
                "at": now.isoformat(timespec="seconds"),
            }
            logger.info(
                "rattrapage %s créneau %s inutile : run déjà présent",
                job["name"],
                key,
            )
            continue
        ok, detail = await dispatch(job, token)
        if ok:
            _fired[job["name"]] = key
        _last_result[job["name"]] = {
            "ok": ok,
            "detail": f"rattrapage créneau {key} : {detail}",
            "mode": "rattrapage",
            "at": now.isoformat(timespec="seconds"),
        }
        logger.info("rattrapage %s créneau %s -> %s", job["name"], key, detail)


async def loop() -> None:
    token = os.environ.get("GITHUB_DISPATCH_TOKEN", "")
    if not token:
        logger.warning(
            "GITHUB_DISPATCH_TOKEN absent : déclencheur GitHub désactivé "
            "(les crons GitHub restent seuls, irréguliers)."
        )
        return
    logger.info("Déclencheur GitHub actif (%d jobs).", len(JOBS))
    while True:
        try:
            await _tick(datetime.now(PARIS), token)
        except Exception:
            logger.exception("Boucle de déclenchement GitHub en erreur")
        await asyncio.sleep(30)
