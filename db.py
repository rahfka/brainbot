import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Optional

import asyncpg

logger = logging.getLogger("db")

_pool: Optional[asyncpg.Pool] = None

# État de santé de la base, pour le mode dégradé : le 2026-12-18, le quota
# Supabase épuisé a fait refuser les connexions et brainbot est tombé en
# entier (dispatch GitHub compris, alors qu'il n'a pas besoin de la base).
_db_ok: bool = False
_last_db_error: str = ""


class DatabaseUnavailable(Exception):
    """Base injoignable : les chemins d'authentification doivent fermer (503),
    jamais accorder un accès."""


def _mark_db_error(exc: Exception) -> None:
    global _db_ok, _last_db_error
    _db_ok = False
    _last_db_error = type(exc).__name__
    logger.warning("Base de données indisponible (%s)", _last_db_error)


def _mark_db_ok() -> None:
    global _db_ok
    _db_ok = True


def db_status() -> dict[str, Any]:
    return {"ok": _db_ok, "last_error": _last_db_error or None}

# Seuils adaptés : 'crypto' tourne en boucle courte (30s), les autres sont événementiels / planifiés
SILENCE_THRESHOLDS_MIN: dict[str, int] = {
    "crypto": 10,
    "actu": 360,
    "bmed": 360,
    "nailsbypam": 240,
    "assistant_perso": 360,
}

KNOWN_BOTS: list[str] = ["crypto", "actu", "bmed", "nailsbypam", "assistant_perso", "autodetails"]

ENV_PROVIDER_PREFIXES: dict[str, tuple[str, ...]] = {
    "groq": ("GROQ_API_KEY", "GROQ_KEY"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_KEY", "GOOGLE_API_KEY"),
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_KEY"),
    "mistral": ("MISTRAL_API_KEY", "MISTRAL_KEY"),
    "openai": ("OPENAI_API_KEY", "OPENAI_KEY"),
    "openrouter": ("OPENROUTER_API_KEY", "OPENROUTER_KEY"),
    "ollama": ("OLLAMA_API_KEY",),
    "unsplash": ("UNSPLASH_ACCESS_KEY", "UNSPLASH_API_KEY", "UNSPLASH_KEY"),
    "indexnow": ("INDEXNOW_KEY", "INDEXNOW_API_KEY"),
    "football_data": ("FOOTBALL_DATA_API_KEY", "FOOTBALL_DATA_KEY", "FOOTBALL_API_KEY"),
    "live_tennis_api": ("LIVE_TENNIS_API_KEY", "TENNIS_API_KEY", "API_TENNIS_KEY"),
}

# Liste blanche stricte : seuls ces providers peuvent résoudre des clés
# depuis l'environnement. Tout autre nom (database, app, orchestrator...)
# ne correspond à rien, jamais à une variable d'infrastructure.
ALLOWED_PROVIDERS: frozenset[str] = frozenset(ENV_PROVIDER_PREFIXES)


def get_env_keys_for_provider(provider: str) -> list[str]:
    """
    Récupère les clés d'un fournisseur depuis les variables d'environnement.

    Liste blanche uniquement : un provider inconnu ne renvoie rien. Pour un
    provider connu, seuls les noms exacts et leurs variantes numérotées sont
    acceptés (ex. GROQ_API_KEY, GROQ_API_KEY_2) — jamais de correspondance
    par préfixe libre qui pourrait atteindre DATABASE_URL ou APP_SECRET.
    """
    prov = (provider or "").strip().lower()
    prefixes = ENV_PROVIDER_PREFIXES.get(prov)
    if not prefixes:
        return []

    matched: list[tuple[int, str, str]] = []
    for env_name, raw_val in os.environ.items():
        val = (raw_val or "").strip()
        if not val:
            continue
        upper_name = env_name.strip().upper()
        for prefix in prefixes:
            if upper_name == prefix:
                matched.append((0, upper_name, val))
                break
            num_match = re.match(rf"^{re.escape(prefix)}_(\d+)$", upper_name)
            if num_match:
                matched.append((int(num_match.group(1)), upper_name, val))
                break

    matched.sort(key=lambda item: (item[0], item[1]))
    unique_keys: list[str] = []
    seen: set[str] = set()
    for _, _, val in matched:
        if val not in seen:
            seen.add(val)
            unique_keys.append(val)
    return unique_keys


async def init_db():
    global _pool
    ssl_mode: Any = os.getenv("DATABASE_SSL", "require").strip().lower()
    if ssl_mode in {"0", "false", "disable", "no"}:
        ssl_mode = False
    # Pool volontairement petit : brainbot est un hub léger, et chaque
    # connexion du pooler Supabase compte dans les quotas du plan gratuit.
    _pool = await asyncpg.create_pool(
        os.environ["DATABASE_URL"], ssl=ssl_mode, min_size=1, max_size=5
    )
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
            CREATE INDEX IF NOT EXISTS idx_heartbeats_ping
                ON bot_heartbeats (last_ping DESC);
            CREATE TABLE IF NOT EXISTS bot_capabilities (
                id SERIAL PRIMARY KEY,
                bot_key TEXT NOT NULL,
                provider TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (bot_key, provider)
            );
            CREATE INDEX IF NOT EXISTS idx_bot_capabilities_bot
                ON bot_capabilities (bot_key);
            -- Capacités initiales du bot autodetails (site autodetails.fr) :
            -- semées une fois, sans écraser un réglage ultérieur de l'admin.
            INSERT INTO bot_capabilities (bot_key, provider, enabled) VALUES
                ('autodetails', 'openrouter', TRUE),
                ('autodetails', 'groq', TRUE),
                ('autodetails', 'unsplash', TRUE),
                ('actu', 'openrouter', TRUE),
                ('actu', 'groq', TRUE),
                ('actu', 'unsplash', TRUE),
                ('actu', 'indexnow', TRUE),
                ('bmed', 'football_data', TRUE),
                ('bmed', 'live_tennis_api', TRUE),
                ('nailsbypam', 'groq', TRUE),
                ('nailsbypam', 'unsplash', TRUE),
                ('nailsbypam', 'pexels', TRUE),
                ('actu', 'pexels', TRUE),
                ('autodetails', 'pexels', TRUE),
                ('nailsbypam', 'pixabay', TRUE),
                ('actu', 'pixabay', TRUE),
                ('autodetails', 'pixabay', TRUE)
            ON CONFLICT (bot_key, provider) DO NOTHING;
            CREATE TABLE IF NOT EXISTS bot_tokens (
                id SERIAL PRIMARY KEY,
                bot_key TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                revoked_at TIMESTAMPTZ
            );
            CREATE INDEX IF NOT EXISTS idx_bot_tokens_bot
                ON bot_tokens (bot_key);
            CREATE TABLE IF NOT EXISTS key_access_log (
                id SERIAL PRIMARY KEY,
                bot_key TEXT NOT NULL DEFAULT '',
                provider TEXT NOT NULL DEFAULT '',
                granted BOOLEAN NOT NULL DEFAULT FALSE,
                reason TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_key_access_log_bot
                ON key_access_log (bot_key, id DESC);
            ALTER TABLE api_keys
                ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT TRUE;
            CREATE TABLE IF NOT EXISTS bot_commands (
                id BIGSERIAL PRIMARY KEY,
                bot_key TEXT NOT NULL,
                command TEXT NOT NULL,
                params JSONB NOT NULL DEFAULT '{}'::jsonb,
                source TEXT NOT NULL DEFAULT 'dashboard',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                delivered_at TIMESTAMPTZ
            );
            CREATE INDEX IF NOT EXISTS idx_bot_commands_pending
                ON bot_commands (bot_key, delivered_at, id);
            CREATE TABLE IF NOT EXISTS bmed_predictions (
                id INTEGER PRIMARY KEY,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS chat_history (
                id SERIAL PRIMARY KEY,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_chat_history_id
                ON chat_history (id DESC);
        """)
    _mark_db_ok()


def get_pool() -> Optional[asyncpg.Pool]:
    return _pool


async def save_bmed_predictions_db(payload: dict[str, Any]):
    if _pool is None:
        return
    clean_payload = dict(payload or {})
    if "updated_at" not in clean_payload:
        clean_payload["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    async with _pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO bmed_predictions (id, payload, updated_at)
            VALUES (1, $1::jsonb, NOW())
            ON CONFLICT (id) DO UPDATE
            SET payload = EXCLUDED.payload,
                updated_at = NOW()
            """,
            json.dumps(clean_payload, ensure_ascii=False, default=str),
        )


async def get_bmed_predictions_db() -> Optional[dict[str, Any]]:
    if _pool is None:
        return None
    async with _pool.acquire() as conn:
        row = await conn.fetchrow("SELECT payload, updated_at FROM bmed_predictions WHERE id = 1")
    if not row or row["payload"] is None:
        return None
    raw = row["payload"]
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception:
            return None
    elif isinstance(raw, dict):
        data = dict(raw)
    else:
        return None
    if row["updated_at"] and "updated_at" not in data:
        data["updated_at"] = row["updated_at"].strftime("%Y-%m-%d %H:%M:%S UTC")
    return data


async def append_chat_message_db(role: str, content: str, keep_last: int = 24):
    if _pool is None:
        return
    r = (role or "").strip().lower()
    txt = (content or "").strip()
    if r not in {"user", "assistant"} or not txt:
        return
    async with _pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO chat_history (role, content) VALUES ($1, $2)",
            r,
            txt,
        )
        await conn.execute(
            """
            DELETE FROM chat_history
            WHERE id NOT IN (
                SELECT id FROM chat_history
                ORDER BY id DESC
                LIMIT $1
            )
            """,
            keep_last,
        )


async def clear_chat_history_db():
    if _pool is None:
        return
    async with _pool.acquire() as conn:
        await conn.execute("DELETE FROM chat_history")


async def get_recent_chat_history_db(limit: int = 20) -> list[dict[str, str]]:
    if _pool is None:
        return []
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT role, content
            FROM chat_history
            ORDER BY id DESC
            LIMIT $1
            """,
            limit,
        )
    ordered = list(reversed(rows))
    return [
        {"role": str(r["role"]), "content": str(r["content"])}
        for r in ordered
        if r["role"] in {"user", "assistant"} and r["content"]
    ]


async def upsert_bot_memory(bot_name: str, role: str, details: str):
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
    """Persiste un événement ; un échec de base ne doit jamais casser la
    requête du bot (l'état mémoire et la diffusion WebSocket restent la
    source temps réel, la base n'est que l'historique)."""
    if _pool is None:
        return
    clean_key = bot_key.strip().lower()
    try:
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
        _mark_db_ok()
    except Exception as exc:
        _mark_db_error(exc)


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
    if _pool is None:
        return
    clean_key = bot_key.strip().lower()
    clean_status = (status or "OK").strip().upper()
    metrics_json = json.dumps(metrics or {}, ensure_ascii=False, default=str)
    try:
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
        _mark_db_ok()
    except Exception as exc:
        _mark_db_error(exc)


async def get_all_heartbeats_db() -> list[dict[str, Any]]:
    if _pool is None:
        return []
    now_utc = datetime.now(timezone.utc)
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT bot_key, status, summary, metrics, last_error, last_ping FROM bot_heartbeats"
        )
        caps_rows = await conn.fetch(
            "SELECT bot_key, provider FROM bot_capabilities WHERE enabled = TRUE"
        )
    caps_by_bot: dict[str, list[str]] = {}
    for c in caps_rows:
        caps_by_bot.setdefault((c["bot_key"] or "").strip().lower(), []).append(c["provider"])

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
        threshold = SILENCE_THRESHOLDS_MIN.get(k)
        # Ne passe en WARNING_SILENCE que pour 'crypto' ou si le bot a signalé une erreur active
        if (
            k == "crypto"
            and threshold is not None
            and age_min is not None
            and age_min > threshold
            and computed_status == "OK"
        ):
            computed_status = "WARNING_SILENCE"

        by_key[k] = {
            "bot_key": k,
            "status": computed_status,
            "summary": r["summary"] or "",
            "metrics": metrics,
            "last_error": r["last_error"],
            "last_ping_utc": last_ping_dt.strftime("%Y-%m-%d %H:%M:%S UTC") if last_ping_dt else None,
            "minutes_since_ping": age_min,
            "capabilities": caps_by_bot.get(k, []),
        }

    all_keys = list(dict.fromkeys(KNOWN_BOTS + list(by_key.keys())))
    report: list[dict[str, Any]] = []
    for k in all_keys:
        if k in by_key:
            report.append(by_key[k])
        else:
            report.append({
                "bot_key": k,
                "status": "STANDBY",
                "summary": "En veille / en attente d'événement.",
                "metrics": {},
                "last_error": None,
                "last_ping_utc": None,
                "minutes_since_ping": None,
                "capabilities": caps_by_bot.get(k, []),
            })
    return report


async def get_all_bot_capabilities_db() -> dict[str, list[str]]:
    if _pool is None:
        return {}
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT bot_key, provider FROM bot_capabilities WHERE enabled = TRUE ORDER BY bot_key, provider"
        )
    result: dict[str, list[str]] = {}
    for r in rows:
        key = (r["bot_key"] or "").strip().lower()
        result.setdefault(key, []).append(r["provider"])
    return result


async def get_bot_capabilities_db(bot_key: str) -> list[str]:
    if _pool is None:
        return []
    try:
        async with _pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT provider FROM bot_capabilities WHERE bot_key = $1 AND enabled = TRUE ORDER BY provider",
                bot_key.strip().lower(),
            )
    except Exception as exc:
        _mark_db_error(exc)
        raise DatabaseUnavailable(str(exc)) from exc
    _mark_db_ok()
    return [r["provider"] for r in rows]


async def upsert_bot_capability_db(bot_key: str, provider: str, enabled: bool = True):
    if _pool is None:
        return
    async with _pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO bot_capabilities (bot_key, provider, enabled)
            VALUES ($1, $2, $3)
            ON CONFLICT (bot_key, provider) DO UPDATE
            SET enabled = EXCLUDED.enabled
            """,
            bot_key.strip().lower(),
            provider.strip().lower(),
            bool(enabled),
        )


async def delete_bot_capability_db(bot_key: str, provider: str):
    if _pool is None:
        return
    async with _pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM bot_capabilities WHERE bot_key = $1 AND provider = $2",
            bot_key.strip().lower(),
            provider.strip().lower(),
        )


async def is_bot_capable_db(bot_key: str, provider: str) -> bool:
    """Capability explicite requise : sans base ou sans ligne activée, refus."""
    if _pool is None:
        return False
    clean_bot = bot_key.strip().lower()
    clean_provider = provider.strip().lower()
    async with _pool.acquire() as conn:
        return bool(await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM bot_capabilities WHERE bot_key = $1 AND provider = $2 AND enabled = TRUE)",
            clean_bot,
            clean_provider,
        ))


# ─── Tokens par bot (hash SHA-256 en base, révocables) ─────────────────────

async def create_bot_token_db(bot_key: str, token_hash: str, label: str = "") -> Optional[int]:
    if _pool is None:
        return None
    async with _pool.acquire() as conn:
        return await conn.fetchval(
            "INSERT INTO bot_tokens (bot_key, token_hash, label) VALUES ($1, $2, $3) RETURNING id",
            bot_key.strip().lower(),
            token_hash,
            (label or "").strip()[:120],
        )


async def get_bot_by_token_hash_db(token_hash: str) -> Optional[str]:
    if _pool is None or not token_hash:
        return None
    try:
        async with _pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT bot_key FROM bot_tokens WHERE token_hash = $1 AND revoked_at IS NULL",
                token_hash,
            )
    except Exception as exc:
        _mark_db_error(exc)
        raise DatabaseUnavailable(str(exc)) from exc
    _mark_db_ok()
    return row["bot_key"] if row else None


async def list_bot_tokens_db() -> list[dict[str, Any]]:
    if _pool is None:
        return []
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, bot_key, label, created_at, revoked_at FROM bot_tokens ORDER BY id DESC"
        )
    return [
        {
            "id": r["id"],
            "bot_key": r["bot_key"],
            "label": r["label"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "revoked": r["revoked_at"] is not None,
        }
        for r in rows
    ]


async def revoke_bot_token_db(token_id: int) -> bool:
    if _pool is None:
        return False
    async with _pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE bot_tokens SET revoked_at = NOW() WHERE id = $1 AND revoked_at IS NULL",
            token_id,
        )
    return result.endswith("1")


async def log_key_access_db(bot_key: str, provider: str, granted: bool, reason: str = ""):
    """Journal d'accès aux clés : bot, provider, décision — jamais la valeur.

    Borné aux 1000 dernières lignes par bot : sans rétention, cette table
    grossissait sans limite (contribution au quota Supabase épuisé le
    2026-12-18). Un échec d'écriture du journal ne bloque pas la décision
    d'accès déjà prise par les contrôles token + capability.
    """
    if _pool is None:
        return
    clean_key = (bot_key or "").strip().lower()[:64]
    try:
        async with _pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO key_access_log (bot_key, provider, granted, reason) VALUES ($1, $2, $3, $4)",
                clean_key,
                (provider or "").strip().lower()[:64],
                bool(granted),
                (reason or "").strip()[:200],
            )
            await conn.execute(
                """
                DELETE FROM key_access_log
                WHERE bot_key = $1
                  AND id NOT IN (
                      SELECT id FROM key_access_log
                      WHERE bot_key = $1
                      ORDER BY id DESC
                      LIMIT 1000
                  )
                """,
                clean_key,
            )
        _mark_db_ok()
    except Exception as exc:
        _mark_db_error(exc)


async def create_bot_command_db(bot_key: str, command: str, params: dict, source: str = "dashboard") -> int | None:
    """Persiste une commande satellite ; renvoie son id, ou None sans base."""
    if _pool is None:
        return None
    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO bot_commands (bot_key, command, params, source) VALUES ($1, $2, $3::jsonb, $4) RETURNING id",
            (bot_key or "").strip().lower()[:64],
            (command or "").strip()[:120],
            json.dumps(params or {}),
            (source or "dashboard").strip()[:64],
        )
        # Rétention : les commandes livrées de plus de 30 jours ne servent
        # plus ; sans purge, la table grossissait sans limite.
        await conn.execute(
            "DELETE FROM bot_commands "
            "WHERE delivered_at IS NOT NULL AND delivered_at < NOW() - INTERVAL '30 days'"
        )
    return int(row["id"]) if row else None


async def list_pending_commands_db(bot_key: str | None = None) -> list[dict]:
    """Commandes non livrées (toutes, ou celles d'un bot), plus anciennes d'abord."""
    if _pool is None:
        return []
    async with _pool.acquire() as conn:
        if bot_key:
            rows = await conn.fetch(
                "SELECT id, bot_key, command, params, source, created_at FROM bot_commands "
                "WHERE delivered_at IS NULL AND bot_key = $1 ORDER BY id ASC",
                (bot_key or "").strip().lower()[:64],
            )
        else:
            rows = await conn.fetch(
                "SELECT id, bot_key, command, params, source, created_at FROM bot_commands "
                "WHERE delivered_at IS NULL ORDER BY id ASC"
            )
    out: list[dict] = []
    for r in rows:
        params = r["params"]
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except Exception:
                params = {}
        out.append({
            "db_id": int(r["id"]),
            "bot": r["bot_key"],
            "command": r["command"],
            "params": params if isinstance(params, dict) else {},
            "source": r["source"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else "",
        })
    return out


async def mark_commands_delivered_db(db_ids: list[int]) -> None:
    ids = [int(i) for i in (db_ids or []) if i]
    if _pool is None or not ids:
        return
    async with _pool.acquire() as conn:
        await conn.execute(
            "UPDATE bot_commands SET delivered_at = NOW() WHERE id = ANY($1::bigint[]) AND delivered_at IS NULL",
            ids,
        )
