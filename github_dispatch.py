"""Déclencheur GitHub : brainbot lance les workflows des bots satellites.

Les runs planifiés GitHub (schedule) sautent des créneaux sur les dépôts
peu actifs (constaté le 2026-12-17 : aucun run ActuTV09 de la journée,
BMED réduit à un run nocturne, keepalive quasi absent). brainbot, lui,
est éveillé en permanence (les scans du bot crypto arrivent toutes les
~30 s) : il déclenche donc les workflows via workflow_dispatch, aux
mêmes horaires que les crons GitHub d'origine, qui restent en secours.

Jeton requis : variable d'environnement GITHUB_DISPATCH_TOKEN
(PAT fine-grained, Actions: lecture/écriture, limité aux dépôts
bot-actutv09, BMED, bot-autodetails). Sans jeton, le déclencheur est
désactivé et le signale dans son statut.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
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


def status() -> dict:
    return {
        "enabled": bool(os.environ.get("GITHUB_DISPATCH_TOKEN")),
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


async def _dispatch(job: dict, token: str) -> tuple[bool, str]:
    url = (
        f"https://api.github.com/repos/{job['repo']}"
        f"/actions/workflows/{job['workflow']}/dispatches"
    )
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json={"ref": "main", "inputs": job.get("inputs") or {}},
            )
        if resp.status_code == 204:
            return True, "déclenché (204)"
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:  # jamais bloquant pour brainbot
        return False, f"erreur {type(exc).__name__}"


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
            now = datetime.now(PARIS)
            for job, key in due_jobs(now, _fired):
                _fired[job["name"]] = key
                ok, detail = await _dispatch(job, token)
                _last_result[job["name"]] = {
                    "ok": ok,
                    "detail": detail,
                    "at": now.isoformat(timespec="seconds"),
                }
                logger.info("dispatch %s -> %s", job["name"], detail)
        except Exception:
            logger.exception("Boucle de déclenchement GitHub en erreur")
        await asyncio.sleep(30)
