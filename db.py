import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

import asyncpg

_pool: Optional[asyncpg.Pool] = None


async def init_db():
    global _pool
    _pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], ssl="require")
    async with _pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS app_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS api_keys (
                id SERIAL PRIMARY KEY,
                provider TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                encrypted_key TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS bots_memory (
                bot_name TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                details TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS bot_events (
                id SERIAL PRIMARY KEY,
                bot_key TEXT NOT NULL,
                payload JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_bot_events_key_id
                ON bot_events (bot_key, id DESC);
            CREATE TABLE IF NOT EXISTS bot_heartbeats (
                bot_key TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'OK',
                summary TEXT NOT NULL DEFAULT '',
                metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
                last_error TEXT,
                last_ping TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
        """)


def get_pool() -> Optional[asyncpg.Pool]:
    return _pool


async def upsert_bot_memory(bot_name: str, role: str, details: str):
    """Ajoute ou met à jour la fiche d'un bot dans la mémoire."""
    if _pool is None:
        return
    async with _pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO bots_memory (bot_name, role, details, updated_at)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (bot_name) DO UPDATE
            SET role = EXCLUDED.role,
                details = EXCLUDED.details,
                updated_at = NOW();
        """, bot_name.lower().strip(), role, details)


async def get_all_bots_memory() -> str:
    """Récupère la liste de tous tes bots formatée pour le prompt de l'IA."""
    if _pool is None:
        return "Base mémoire non initialisée."
    async with _pool.acquire() as conn:
        rows = await conn.fetch("SELECT bot_name, role, details FROM bots_memory ORDER BY bot_name;")

    if not rows:
        return "Aucun bot enregistré en mémoire pour le moment."

    fiches = ["Voici les bots que tu gères actuellement :"]
    for r in rows:
        fiches.append(f"- **{r['bot_name']}** : {r['role']}. Détails : {r['details']}")
    return "\n".join(fiches)


async def record_bot_event_db(bot_key: str, payload: dict):
    if _pool is None:
        return
    clean_key = bot_key.strip().lower()
    async with _pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO bot_events (bot_key, payload) VALUES ($1, $2::jsonb)",
            clean_key,
            json.dumps(payload, ensure_ascii=False, default=str),
        )
        await conn.execute(
            """
            DELETE FROM bot_events
            WHERE bot_key = $1
              AND id NOT IN (
                  SELECT id FROM bot_events
                  WHERE bot_key = $1
                  ORDER BY id DESC
                  LIMIT 100
              )
            """,
            clean_key,
        )


async def get_recent_bot_events_db(limit_per_bot: int = 30) -> dict[str, list[dict]]:
    if _pool is None:
        return {}
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT bot_key, payload, created_at
            FROM (
                SELECT bot_key, payload, created_at,
                       ROW_NUMBER() OVER (PARTITION BY bot_key ORDER BY id DESC) AS rn
                FROM bot_events
            ) sub
            WHERE rn <= $1
            ORDER BY bot_key, created_at DESC
            """,
            limit_per_bot,
        )
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        key = (r["bot_key"] or "").strip().lower()
        raw_payload = r["payload"]
        if isinstance(raw_payload, str):
            try:
                parsed = json.loads(raw_payload)
            except Exception:
                parsed = {"raw": raw_payload}
        elif isinstance(raw_payload, dict):
            parsed = dict(raw_payload)
        else:
            parsed = {"value": raw_payload}
        if "_received_at" not in parsed and r["created_at"]:
            parsed["_received_at"] = r["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
        grouped.setdefault(key, []).append(parsed)
    return grouped


async def get_recent_events_for_bot(bot_key: str, limit: int = 10) -> list[dict]:
    """Récupère les derniers événements d'un bot précis pour l'inspection par l'IA."""
    if _pool is None:
        return []
    clean_key = bot_key.strip().lower()
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT payload, created_at
            FROM bot_events
            WHERE bot_key = $1
            ORDER BY id DESC
            LIMIT $2
            """,
            clean_key,
            limit,
        )
    result: list[dict] = []
    for r in rows:
        raw_payload = r["payload"]
        if isinstance(raw_payload, str):
            try:
                parsed = json.loads(raw_payload)
            except Exception:
                parsed = {"raw": raw_payload}
        elif isinstance(raw_payload, dict):
            parsed = dict(raw_payload)
        else:
            parsed = {"value": raw_payload}
        if r["created_at"]:
            parsed["_created_at"] = r["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
        result.append(parsed)
    return result


async def upsert_heartbeat_db(
    bot_key: str,
    status: str = "OK",
    summary: str = "",
    metrics: Optional[dict[str, Any]] = None,
    last_error: Optional[str] = None,
):
    """Met à jour le heartbeat d'un bot dans PostgreSQL."""
    if _pool is None:
        return
    clean_key = bot_key.strip().lower()
    clean_status = (status or "OK").strip().upper()
    metrics_json = json.dumps(metrics or {}, ensure_ascii=False, default=str)
    async with _pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO bot_heartbeats (bot_key, status, summary, metrics, last_error, last_ping)
            VALUES ($1, $2, $3, $4::jsonb, $5, NOW())
            ON CONFLICT (bot_key) DO UPDATE
            SET status = EXCLUDED.status,
                summary = EXCLUDED.summary,
                metrics = EXCLUDED.metrics,
                last_error = EXCLUDED.last_error,
                last_ping = NOW()
            """,
            clean_key,
            clean_status,
            summary,
            metrics_json,
            last_error,
        )


async def get_all_heartbeats_db() -> list[dict[str, Any]]:
    """Retourne l'état de santé de tous les bots avec âge en minutes et alerte silence > 30 min."""
    known_bots = ["crypto", "bmed", "actu", "nailsbypam", "assistant_perso"]
    if _pool is None:
        return []
    now_utc = datetime.now(timezone.utc)
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT bot_key, status, summary, metrics, last_error, last_ping FROM bot_heartbeats"
        )
    by_key: dict[str, dict[str, Any]] = {}
    for r in rows:
        k = (r["bot_key"] or "").strip().lower()
        last_ping_dt = r["last_ping"]
        if last_ping_dt and last_ping_dt.tzinfo is None:
            last_ping_dt = last_ping_dt.replace(tzinfo=timezone.utc)
        age_min = (
            round((now_utc - last_ping_dt).total_seconds() / 60.0, 1)
            if last_ping_dt
            else None
        )
        raw_metrics = r["metrics"]
        if isinstance(raw_metrics, str):
            try:
                metrics = json.loads(raw_metrics)
            except Exception:
                metrics = {}
        elif isinstance(raw_metrics, dict):
            metrics = raw_metrics
        else:
            metrics = {}

        computed_status = (r["status"] or "OK").upper()
        if k == "nailsbypam" and age_min is not None and age_min > 30 and computed_status == "OK":
            computed_status = "WARNING_SILENCE"

        by_key[k] = {
            "bot_key": k,
            "status": computed_status,
            "summary": r["summary"] or "",
            "metrics": metrics,
            "last_error": r["last_error"],
            "last_ping_utc": last_ping_dt.strftime("%Y-%m-%d %H:%M:%S UTC") if last_ping_dt else None,
            "minutes_since_ping": age_min,
        }

    all_keys = list(dict.fromkeys(known_bots + list(by_key.keys())))
    report: list[dict[str, Any]] = []
    for k in all_keys:
        if k in by_key:
            report.append(by_key[k])
        else:
            report.append({
                "bot_key": k,
                "status": "NO_HEARTBEAT",
                "summary": "Aucun ping reçu dans bot_heartbeats.",
                "metrics": {},
                "last_error": None,
                "last_ping_utc": None,
                "minutes_since_ping": None,
            })
    return report
