import json
import os
import asyncpg

_pool = None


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
        """)


def get_pool():
    return _pool


async def upsert_bot_memory(bot_name: str, role: str, details: str):
    """Ajoute ou met à jour la fiche d'un bot dans la mémoire."""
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
    async with _pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO bot_events (bot_key, payload) VALUES ($1, $2::jsonb)",
            bot_key.strip().lower(),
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
            bot_key.strip().lower(),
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
