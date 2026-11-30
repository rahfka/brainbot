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
