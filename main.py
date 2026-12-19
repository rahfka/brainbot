import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
import llm_manager
import security
from bots.crypto import router as crypto_router
from bots.registry import manager, redact_bot_state, redact_bots_state
import github_dispatch

SESSION_COOKIE = "cerveau_session"
ORCHESTRATOR_SECRET = (
    os.getenv("ORCHESTRATOR_SECRET", "").strip()
    or os.getenv("BRAIN_TOKEN", "").strip()
    or os.getenv("API_SECRET", "").strip()
)

WATCHED_BOTS = ["crypto", "actu", "bmed", "nailsbypam", "assistant_perso"]
LLM_ANALYZED_BOTS = {"nailsbypam", "actu", "bmed", "crypto"}
BMED_PREDICTIONS_FILE = "bmed_predictions.json"

# Providers canoniques distribuables aux satellites. Tout nom hors de cette
# liste (et de ses alias connus) est refusé : aucun provider libre ne peut
# atteindre une variable d'environnement d'infrastructure.
CANONICAL_PROVIDERS: frozenset[str] = frozenset({
    "groq", "gemini", "deepseek", "mistral", "openai", "openrouter",
    "ollama", "unsplash", "indexnow", "football_data", "live_tennis_api",
})

PROVIDER_ALIAS_TO_CANONICAL: dict[str, str] = {
    "google": "gemini",
    "google_api_key": "gemini",
    "gemini_api_key": "gemini",
    "groq_api_key": "groq",
    "deepseek_api_key": "deepseek",
    "mistral_api_key": "mistral",
    "openai_api_key": "openai",
    "openrouter_api_key": "openrouter",
    "unsplash_access_key": "unsplash",
    "unsplash_api_key": "unsplash",
    "indexnow_key": "indexnow",
    "football": "football_data",
    "football_data_key": "football_data",
    "football_api_key": "football_data",
    "tennis": "live_tennis_api",
    "live_tennis_api_key": "live_tennis_api",
    "tennis_api_key": "live_tennis_api",
    "api_tennis_key": "live_tennis_api",
}

# Providers financiers : jamais distribués aux satellites via request-key
# ni via le proxy. Leurs secrets restent là où ils sont utilisés.
FINANCIAL_PROVIDERS: frozenset[str] = frozenset({
    "hyperliquid", "hyperliquid_api_key", "hyperliquid_secret",
})


def _canonical_provider(raw: Optional[str]) -> Optional[str]:
    """Résout un nom de provider vers sa forme canonique, ou None si inconnu."""
    p = (raw or "").strip().lower()
    if not p:
        return None
    if p in FINANCIAL_PROVIDERS:
        return "hyperliquid"
    if p in CANONICAL_PROVIDERS:
        return p
    return PROVIDER_ALIAS_TO_CANONICAL.get(p)


def _should_use_secure_cookie(request: Request) -> bool:
    env_val = os.getenv("COOKIE_SECURE", "").strip().lower()
    if env_val in {"1", "true", "yes"}:
        return True
    if env_val in {"0", "false", "no"}:
        return False
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").strip().lower()
    return forwarded_proto == "https" or request.url.scheme == "https"


def _extract_secret(
    authorization: Optional[str],
    x_orchestrator_secret: Optional[str],
    x_brain_token: Optional[str],
    x_api_key: Optional[str],
) -> str:
    # En-têtes uniquement : un secret en paramètre d'URL finit dans les logs
    # et l'historique du navigateur.
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    if authorization and authorization.strip():
        return authorization.strip()
    for candidate in (
        x_orchestrator_secret,
        x_brain_token,
        x_api_key,
    ):
        if candidate and candidate.strip():
            return candidate.strip()
    return ""


def _verify_orchestrator_secret(
    authorization: Optional[str] = Header(default=None),
    x_orchestrator_secret: Optional[str] = Header(default=None),
    x_brain_token: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
) -> None:
    if not ORCHESTRATOR_SECRET:
        # Fail-closed : sans secret configuré, les endpoints protégés sont
        # fermés (503), jamais ouverts.
        raise HTTPException(
            status_code=503,
            detail="Secret orchestrateur non configuré (ORCHESTRATOR_SECRET / BRAIN_TOKEN / API_SECRET)",
        )
    provided = _extract_secret(
        authorization,
        x_orchestrator_secret,
        x_brain_token,
        x_api_key,
    )
    if not provided or not hmac.compare_digest(provided, ORCHESTRATOR_SECRET):
        raise HTTPException(status_code=401, detail="Secret orchestrateur invalide")


async def _verify_bot_or_orchestrator(
    request: Request,
    bot_name: Optional[str] = None,
    authorization: Optional[str] = Header(default=None),
    x_orchestrator_secret: Optional[str] = Header(default=None),
    x_brain_token: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
    x_bot_token: Optional[str] = Header(default=None),
) -> None:
    """Autorise le secret orchestrateur OU le token du bot concerné.

    Transition vers le moindre privilège : un satellite n'a plus besoin du
    secret partagé pour ses propres endpoints (événements, commandes,
    prédictions BMED) — son token suffit, à condition qu'il corresponde au
    bot du chemin. Le secret partagé reste accepté pendant la transition.
    """
    provided = _extract_secret(
        authorization, x_orchestrator_secret, x_brain_token, x_api_key
    )
    if ORCHESTRATOR_SECRET and provided and hmac.compare_digest(provided, ORCHESTRATOR_SECRET):
        return
    token = (x_bot_token or "").strip()
    if token:
        if db.get_pool() is None:
            raise HTTPException(status_code=503, detail="Base de données indisponible")
        try:
            token_bot = await db.get_bot_by_token_hash_db(_hash_bot_token(token))
        except db.DatabaseUnavailable:
            raise HTTPException(status_code=503, detail="Base de données indisponible")
        if token_bot:
            expected = manager._resolve_key(bot_name) if bot_name else token_bot
            if manager._resolve_key(token_bot) == expected:
                return
            raise HTTPException(
                status_code=403,
                detail="Le token présenté appartient à un autre bot",
            )
    raise HTTPException(status_code=401, detail="Authentification requise (secret orchestrateur ou token du bot)")


async def _verify_bmed_or_orchestrator(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_orchestrator_secret: Optional[str] = Header(default=None),
    x_brain_token: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
    x_bot_token: Optional[str] = Header(default=None),
) -> None:
    """Prédictions : secret orchestrateur OU token du bot bmed uniquement."""
    await _verify_bot_or_orchestrator(
        request,
        bot_name="bmed",
        authorization=authorization,
        x_orchestrator_secret=x_orchestrator_secret,
        x_brain_token=x_brain_token,
        x_api_key=x_api_key,
        x_bot_token=x_bot_token,
    )


async def _verify_report_or_orchestrator(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_orchestrator_secret: Optional[str] = Header(default=None),
    x_brain_token: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
    x_bot_token: Optional[str] = Header(default=None),
) -> None:
    """/api/report : secret orchestrateur OU token du bot déclaré dans le corps."""
    bot_name: Optional[str] = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            bot_name = str(body.get("bot") or "") or None
    except Exception:
        bot_name = None
    await _verify_bot_or_orchestrator(
        request,
        bot_name=bot_name,
        authorization=authorization,
        x_orchestrator_secret=x_orchestrator_secret,
        x_brain_token=x_brain_token,
        x_api_key=x_api_key,
        x_bot_token=x_bot_token,
    )


# ─── Tokens par bot ─────────────────────────────────────────────────────────
# L'identité d'un satellite vient de son token (stocké haché en base,
# révocable), jamais d'un paramètre libre. Le secret partagé historique
# reste accepté par les endpoints de rapport, mais il ne donne plus accès
# aux clés ni au proxy LLM.

def _hash_bot_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def require_bot_token(
    authorization: Optional[str] = Header(default=None),
    x_bot_token: Optional[str] = Header(default=None),
) -> str:
    """Retourne la clé du bot déduite de son token, ou lève 401/403/503."""
    token = (x_bot_token or "").strip()
    if not token and authorization:
        auth = authorization.strip()
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth
    if not token:
        raise HTTPException(
            status_code=401,
            detail="Token de bot requis (en-tête X-Bot-Token ou Authorization: Bearer)",
        )
    if ORCHESTRATOR_SECRET and hmac.compare_digest(token, ORCHESTRATOR_SECRET):
        raise HTTPException(
            status_code=403,
            detail="Le secret partagé ne donne plus accès aux clés : utilise un token par bot (POST /api/bots/tokens)",
        )
    if db.get_pool() is None:
        raise HTTPException(status_code=503, detail="Base de données indisponible")
    try:
        bot_key = await db.get_bot_by_token_hash_db(_hash_bot_token(token))
    except db.DatabaseUnavailable:
        # Fail-closed : base injoignable = aucun accès, mais un 503 propre
        # plutôt qu'un 500 (les bots savent réessayer sur 503).
        raise HTTPException(status_code=503, detail="Base de données indisponible")
    if not bot_key:
        raise HTTPException(status_code=401, detail="Token de bot invalide ou révoqué")
    return bot_key


async def _bot_capabilities_canonical(bot_key: str) -> set[str]:
    """Capabilities du bot, normalisées en providers canoniques distribuables."""
    caps: set[str] = set()
    try:
        raw_caps = await db.get_bot_capabilities_db(bot_key)
    except db.DatabaseUnavailable:
        raise HTTPException(status_code=503, detail="Base de données indisponible")
    for raw in raw_caps:
        canon = _canonical_provider(raw)
        if canon and canon != "hyperliquid":
            caps.add(canon)
    return caps


def _extract_predictions_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        for key in ("predictions", "pronostics", "matches", "items"):
            val = raw.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        for nested_key in ("data", "details", "payload"):
            nested = raw.get(nested_key)
            if isinstance(nested, dict):
                found = _extract_predictions_list(nested)
                if found:
                    return found
    return []


async def _load_stored_bmed_predictions() -> dict[str, Any]:
    db_data = await db.get_bmed_predictions_db()
    if isinstance(db_data, dict):
        preds = _extract_predictions_list(db_data)
        return {
            **db_data,
            "source": db_data.get("source") or "BMED",
            "predictions": preds,
            "count": int(db_data.get("count") or len(preds)),
        }
    try:
        with open(BMED_PREDICTIONS_FILE, "r", encoding="utf-8") as f:
            file_data = json.load(f)
        if isinstance(file_data, dict):
            preds = _extract_predictions_list(file_data)
            return {
                **file_data,
                "source": file_data.get("source") or "BMED",
                "predictions": preds,
                "count": int(file_data.get("count") or len(preds)),
            }
    except Exception:
        pass
    return {"source": "BMED", "count": 0, "predictions": []}


async def _autonomous_watchdog_loop():
    while True:
        try:
            await asyncio.sleep(300)
            # Surveillance active uniquement sur le bot continu 'crypto' pour éviter les faux positifs
            state = manager.bots_state.get("crypto", {})
            if not state.get("active"):
                continue
            last_seen = state.get("last_seen")
            threshold = db.SILENCE_THRESHOLDS_MIN.get("crypto", 10)
            if last_seen:
                try:
                    dt = datetime.strptime(last_seen, "%Y-%m-%d %H:%M:%S UTC").replace(
                        tzinfo=timezone.utc
                    )
                    age_min = (datetime.now(timezone.utc) - dt).total_seconds() / 60.0
                    if age_min > threshold:
                        manager.record_brain_audit(
                            "crypto",
                            f"ALERTE : aucun scan crypto depuis {int(age_min)} min.",
                        )
                        await db.upsert_heartbeat_db(
                            "crypto",
                            status="WARNING_SILENCE",
                            summary=f"Aucun scan depuis {int(age_min)} min",
                            metrics={"age_minutes": int(age_min)},
                            last_error=f"Silence > {threshold} min ({int(age_min)} min)",
                        )
                except Exception:
                    pass
        except asyncio.CancelledError:
            break
        except Exception:
            continue


@asynccontextmanager
async def lifespan(app):
    if not ORCHESTRATOR_SECRET:
        raise RuntimeError(
            "Aucun secret orchestrateur configuré (ORCHESTRATOR_SECRET / BRAIN_TOKEN / API_SECRET) : "
            "démarrage refusé. Définis-en un dans les variables d'environnement, puis redéploie."
        )
    # Mode dégradé (panne du 2026-12-18 : quota Supabase épuisé) : si la
    # base refuse les connexions, brainbot démarre quand même. Le
    # déclencheur GitHub n'a besoin que de son jeton d'environnement, les
    # vues lisent l'état mémoire, et la distribution de clés reste fermée
    # (503) tant que tokens et capabilities sont illisibles.
    try:
        await db.init_db()
        await manager.load_pending_commands()
        recent_events = await db.get_recent_bot_events_db(limit_per_bot=25)
        manager.hydrate_from_history(recent_events)
        stored_bmed = await _load_stored_bmed_predictions()
        if stored_bmed.get("predictions") and "bmed" in manager.bots_state:
            manager.bots_state["bmed"]["predictions"] = stored_bmed["predictions"]
        for bot_key, events in recent_events.items():
            if events:
                latest = events[0]
                raw_st = str(latest.get("status", "OK")).upper()
                clean_st = "OK" if raw_st in {"", "WARNING_SILENCE", "SILENCE"} and bot_key != "crypto" else raw_st
                await db.upsert_heartbeat_db(
                    bot_key,
                    status=clean_st,
                    summary=str(latest.get("summary") or latest.get("message") or latest.get("type") or "Événement récent"),
                    metrics=latest if isinstance(latest, dict) else {},
                )
    except Exception:
        import logging

        logging.getLogger("main").exception(
            "Base de données indisponible au démarrage : mode dégradé "
            "(dispatch GitHub actif, distribution de clés fermée en 503)"
        )
    security.init_fernet()
    security.init_serializer()
    watchdog_task = asyncio.create_task(_autonomous_watchdog_loop())
    dispatch_task = asyncio.create_task(github_dispatch.loop())
    try:
        yield
    finally:
        watchdog_task.cancel()
        dispatch_task.cancel()
        await llm_manager.close_http_client()


app = FastAPI(title="Cerveau", lifespan=lifespan)

allowed_origins = [
    "https://rahfka.github.io",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def _generate_icon_png(size: int) -> bytes:
    """Icône PWA générée en mémoire (aucun fichier binaire dans le dépôt)."""
    import struct
    import zlib

    bg = (5, 7, 13)
    ring = (0, 229, 255)
    core = (124, 77, 255)
    cx = cy = size / 2
    r_out = size * 0.36
    r_in = size * 0.27
    r_core = size * 0.13
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        for x in range(size):
            d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            if d <= r_core:
                px = core
            elif r_in <= d <= r_out:
                px = ring
            else:
                px = bg
            raw.extend(px)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )


_ICON_CACHE: dict[int, bytes] = {}


@app.get("/static/icon-192.png")
async def icon_192():
    if 192 not in _ICON_CACHE:
        _ICON_CACHE[192] = _generate_icon_png(192)
    return Response(content=_ICON_CACHE[192], media_type="image/png")


@app.get("/static/icon-512.png")
async def icon_512():
    if 512 not in _ICON_CACHE:
        _ICON_CACHE[512] = _generate_icon_png(512)
    return Response(content=_ICON_CACHE[512], media_type="image/png")


app.mount("/static", StaticFiles(directory="static"), name="static")
app.include_router(crypto_router, prefix="/api/crypto", tags=["Crypto Bot"])


async def require_auth(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "Non authentifié")
    try:
        security.verify_session(token)
    except Exception:
        raise HTTPException(401, "Session invalide")
    return True


def _session_ok(cookies: Any) -> bool:
    try:
        token = cookies.get(SESSION_COOKIE) if cookies else None
    except Exception:
        return False
    if not token:
        return False
    try:
        security.verify_session(token)
        return True
    except Exception:
        return False


async def _full_access(request: Request) -> bool:
    """
    Accès complet aux lectures sensibles : session du propriétaire, secret
    orchestrateur en en-tête, ou token de bot valide. Sinon, les endpoints
    de lecture renvoient la vue publique expurgée.
    """
    if _session_ok(request.cookies):
        return True
    provided = _extract_secret(
        request.headers.get("authorization"),
        request.headers.get("x-orchestrator-secret"),
        request.headers.get("x-brain-token"),
        request.headers.get("x-api-key"),
    )
    if provided and ORCHESTRATOR_SECRET and hmac.compare_digest(provided, ORCHESTRATOR_SECRET):
        return True
    bot_token = (request.headers.get("x-bot-token") or "").strip()
    if not bot_token and provided:
        bot_token = provided
    if bot_token and db.get_pool() is not None:
        try:
            if await db.get_bot_by_token_hash_db(_hash_bot_token(bot_token)):
                return True
        except Exception:
            return False
    return False


@app.get("/")
async def root():
    return FileResponse("static/index.html")


@app.head("/")
async def root_head():
    return Response(status_code=200)


@app.get("/manifest.json")
async def manifest():
    return FileResponse("static/manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse("static/sw.js", media_type="application/javascript")


@app.get("/health")
async def health():
    # Toujours 200 (le service répond), avec l'état de la base en clair :
    # un mode dégradé doit se voir, pas se confondre avec un service mort.
    return {"status": "ok", "db": db.db_status()}


class LoginBody(BaseModel):
    password: str


# --- Protection du setup admin et du login ---

_LOGIN_FAILURES: dict[str, list[float]] = {}
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SEC = 300


def _client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "inconnu"


def _login_rate_limited(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _LOGIN_FAILURES.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
    _LOGIN_FAILURES[ip] = recent
    return len(recent) >= LOGIN_MAX_FAILURES


def _record_login_failure(ip: str) -> None:
    _LOGIN_FAILURES.setdefault(ip, []).append(time.time())


def _clear_login_failures(ip: str) -> None:
    _LOGIN_FAILURES.pop(ip, None)


def _verify_setup_token(x_setup_token: Optional[str]) -> None:
    """Le premier mot de passe admin exige un token d'installation (env).

    Sans BRAINBOT_SETUP_TOKEN, le setup est désactivé : le premier visiteur
    ne peut plus devenir administrateur du coffre.
    """
    expected = os.getenv("BRAINBOT_SETUP_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            503,
            "Setup désactivé : définis BRAINBOT_SETUP_TOKEN dans les variables "
            "d'environnement pour créer le mot de passe admin, puis retire-le.",
        )
    if not x_setup_token or not hmac.compare_digest(x_setup_token.strip(), expected):
        raise HTTPException(403, "Token d'installation invalide")


@app.get("/api/auth/status")
async def auth_status(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    authenticated = False
    if token:
        try:
            security.verify_session(token)
            authenticated = True
        except Exception:
            pass
    pool = db.get_pool()
    if pool is None:
        return {"authenticated": authenticated, "password_set": False}
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
    return {"authenticated": authenticated, "password_set": row is not None}


@app.post("/api/auth/setup")
async def auth_setup(
    body: LoginBody,
    request: Request,
    response: Response,
    x_setup_token: Optional[str] = Header(default=None),
):
    _verify_setup_token(x_setup_token)
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        existing = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
        if existing:
            raise HTTPException(400, "Mot de passe déjà défini")
        hashed = security.hash_password(body.password)
        await conn.execute("INSERT INTO app_config (key, value) VALUES ('password_hash', $1)", hashed)
    token = security.create_session()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=_should_use_secure_cookie(request),
        max_age=60 * 60 * 24 * 30,
    )
    return {"ok": True}


@app.post("/api/auth/login")
async def auth_login(body: LoginBody, request: Request, response: Response):
    ip = _client_ip(request)
    if _login_rate_limited(ip):
        raise HTTPException(
            429, "Trop de tentatives de connexion échouées, réessaie dans quelques minutes"
        )
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
    if not row:
        raise HTTPException(400, "Aucun mot de passe défini")
    if not security.verify_password(body.password, row["value"]):
        _record_login_failure(ip)
        raise HTTPException(401, "Mot de passe incorrect")
    _clear_login_failures(ip)
    token = security.create_session()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=_should_use_secure_cookie(request),
        max_age=60 * 60 * 24 * 30,
    )
    return {"ok": True}


@app.post("/api/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


class KeyBody(BaseModel):
    provider: str
    label: str = ""
    key: str


class SettingsKeysSyncBody(BaseModel):
    keys_list: list[dict[str, Any]] = []


def _serialize_key(row):
    return {
        "id": row["id"],
        "provider": row["provider"],
        "label": row["label"],
        "enabled": bool(row["enabled"]) if "enabled" in row else True,
        "created_at": row["created_at"].isoformat(),
    }


@app.get("/api/keys")
async def list_keys(_=Depends(require_auth)):
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, provider, label, enabled, created_at FROM api_keys ORDER BY provider, created_at DESC"
        )
    return [_serialize_key(r) for r in rows]


@app.post("/api/keys")
async def add_key(body: KeyBody, _=Depends(require_auth)):
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    provider_clean = (body.provider or "").strip().lower()
    label_clean = (body.label or "").strip()
    raw_key = (body.key or "").strip()
    if not provider_clean or not raw_key:
        raise HTTPException(400, "Le fournisseur et la clé API sont requis.")
    try:
        encrypted = security.encrypt(raw_key)
    except Exception as e:
        raise HTTPException(500, f"Erreur de chiffrement de la clé : {e}")
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO api_keys (provider, label, encrypted_key) VALUES ($1, $2, $3) "
            "RETURNING id, provider, label, created_at",
            provider_clean,
            label_clean,
            encrypted,
        )
    return _serialize_key(row)


@app.delete("/api/keys/{key_id}")
async def delete_key(key_id: int, _=Depends(require_auth)):
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM api_keys WHERE id = $1", key_id)
    return {"ok": True}


class RevealKeyBody(BaseModel):
    password: str


@app.post("/api/keys/{key_id}/reveal")
async def reveal_key(key_id: int, body: RevealKeyBody, _=Depends(require_auth)):
    """Révélation d'une clé : session + mot de passe admin redemandé."""
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        pw_row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
        if not pw_row or not security.verify_password(body.password, pw_row["value"]):
            raise HTTPException(403, "Mot de passe incorrect")
        row = await conn.fetchrow("SELECT encrypted_key FROM api_keys WHERE id = $1", key_id)
    if not row:
        raise HTTPException(404, "Clé introuvable")
    return {"key": security.decrypt(row["encrypted_key"])}


@app.post("/api/settings/keys")
async def sync_settings_keys(body: SettingsKeysSyncBody, _=Depends(require_auth)):
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")

    # Contrat : chaque item peut porter server_id (clé déjà au coffre),
    # value (nouvelle valeur à chiffrer), provider/label/enabled.
    # Le coffre serveur est la source de vérité ; le navigateur ne garde
    # que les métadonnées.
    items: list[dict] = []
    for item in body.keys_list or []:
        if not isinstance(item, dict):
            continue
        prov = str(item.get("provider") or "").strip().lower()
        lbl = str(item.get("label") or "").strip()
        raw_val = str(item.get("value") or "").strip()
        enabled = item.get("enabled") is not False
        server_id = item.get("server_id")
        try:
            server_id = int(server_id) if server_id is not None else None
        except Exception:
            server_id = None
        if prov or server_id:
            items.append({
                "provider": prov,
                "label": lbl,
                "value": raw_val,
                "enabled": enabled,
                "server_id": server_id,
            })

    async with pool.acquire() as conn:
        existing_rows = await conn.fetch("SELECT id, provider, label, encrypted_key FROM api_keys")
        existing_by_secret: dict[str, int] = {}
        existing_ids: set[int] = set()
        for r in existing_rows:
            existing_ids.add(int(r["id"]))
            try:
                dec = security.decrypt(r["encrypted_key"])
                if dec:
                    existing_by_secret[dec] = r["id"]
            except Exception:
                continue

        synced_ids: list[int] = []
        for it in items:
            prov, lbl, raw_val = it["provider"], it["label"], it["value"]
            enabled, server_id = it["enabled"], it["server_id"]
            if server_id and server_id in existing_ids:
                if raw_val:
                    await conn.execute(
                        "UPDATE api_keys SET provider = $1, label = $2, enabled = $3, encrypted_key = $4 WHERE id = $5",
                        prov or None, lbl, enabled, security.encrypt(raw_val), server_id,
                    )
                else:
                    await conn.execute(
                        "UPDATE api_keys SET label = $1, enabled = $2 WHERE id = $3",
                        lbl, enabled, server_id,
                    )
                synced_ids.append(server_id)
            elif raw_val and prov:
                if raw_val in existing_by_secret:
                    kid = existing_by_secret[raw_val]
                    await conn.execute(
                        "UPDATE api_keys SET provider = $1, label = $2, enabled = $3 WHERE id = $4",
                        prov, lbl, enabled, kid,
                    )
                    synced_ids.append(kid)
                else:
                    row = await conn.fetchrow(
                        "INSERT INTO api_keys (provider, label, encrypted_key, enabled) VALUES ($1, $2, $3, $4) RETURNING id",
                        prov, lbl, security.encrypt(raw_val), enabled,
                    )
                    if row:
                        synced_ids.append(row["id"])
                        existing_by_secret[raw_val] = row["id"]

    return {"ok": True, "synced_count": len(synced_ids), "ids": synced_ids}


class CapabilityBody(BaseModel):
    bot_key: str
    provider: str
    enabled: bool = True


@app.get("/api/vault/capabilities")
async def list_capabilities(_=Depends(require_auth)):
    return await db.get_all_bot_capabilities_db()


@app.post("/api/vault/capabilities")
async def upsert_capability(body: CapabilityBody, _=Depends(require_auth)):
    canon = _canonical_provider(body.provider)
    if canon is None:
        raise HTTPException(400, f"Provider inconnu : '{body.provider}'")
    if canon == "hyperliquid":
        raise HTTPException(403, "Les providers financiers ne sont pas distribuables aux satellites")
    await db.upsert_bot_capability_db(body.bot_key, canon, body.enabled)
    return {"ok": True, "capability": {"bot_key": body.bot_key, "provider": canon, "enabled": body.enabled}}


@app.delete("/api/vault/capabilities/{bot_key}/{provider}")
async def delete_capability(bot_key: str, provider: str, _=Depends(require_auth)):
    await db.delete_bot_capability_db(bot_key, provider)
    return {"ok": True}


class DelegateBody(BaseModel):
    provider: str
    ttl_seconds: int = 900
    scope: str = "read"


@app.post("/api/vault/delegate")
async def delegate_key(
    body: DelegateBody,
    bot: Optional[str] = Query(default=None),
    bot_key: str = Depends(require_bot_token),
):
    canon = _canonical_provider(body.provider)
    if canon is None:
        raise HTTPException(400, f"Provider inconnu : '{body.provider}'")
    if canon == "hyperliquid":
        raise HTTPException(403, "Les providers financiers ne sont pas distribuables aux satellites")
    if bot and manager._resolve_key(bot) != bot_key:
        raise HTTPException(403, "Le bot déclaré ne correspond pas au token présenté")
    caps = await _bot_capabilities_canonical(bot_key)
    if canon not in caps:
        await db.log_key_access_db(bot_key, canon, False, "delegate sans capability")
        raise HTTPException(
            403,
            f"Le bot '{bot_key}' n'a pas la capability '{canon}'. "
            f"Ajoute-la via POST /api/vault/capabilities.",
        )
    token = security.create_delegation_token(
        bot_key=bot_key,
        provider=canon,
        scope=body.scope,
        ttl_seconds=body.ttl_seconds,
    )
    await db.log_key_access_db(bot_key, canon, True, "delegate")
    return {
        "status": "ok",
        "bot": bot_key,
        "provider": canon,
        "token": token,
        "expires_in": body.ttl_seconds,
    }


# ─── Administration des tokens par bot (session admin requise) ─────────────

class BotTokenBody(BaseModel):
    bot_key: str
    label: str = ""


@app.post("/api/bots/tokens")
async def create_bot_token(body: BotTokenBody, _=Depends(require_auth)):
    resolved_bot = manager._resolve_key((body.bot_key or "").strip())
    if resolved_bot not in db.KNOWN_BOTS:
        raise HTTPException(400, f"Bot inconnu : '{body.bot_key}'")
    token = "bb_" + secrets.token_urlsafe(32)
    token_id = await db.create_bot_token_db(resolved_bot, _hash_bot_token(token), body.label)
    if token_id is None:
        raise HTTPException(503, "Base de données indisponible")
    return {
        "ok": True,
        "id": token_id,
        "bot_key": resolved_bot,
        "label": body.label,
        "token": token,
        "note": "Token affiché une seule fois : mets-le dans l'environnement du satellite (ex. BRAINBOT_BOT_TOKEN), jamais dans le code.",
    }


@app.get("/api/bots/tokens")
async def list_bot_tokens(_=Depends(require_auth)):
    return {"tokens": await db.list_bot_tokens_db()}


@app.delete("/api/bots/tokens/{token_id}")
async def revoke_bot_token(token_id: int, _=Depends(require_auth)):
    revoked = await db.revoke_bot_token_db(token_id)
    if not revoked:
        raise HTTPException(404, "Token introuvable ou déjà révoqué")
    return {"ok": True, "revoked_id": token_id}


@app.get("/api/bots")
async def list_bots(request: Request):
    if not await _full_access(request):
        return {
            "catalog": manager.bots_catalog,
            "bots_state": redact_bots_state(manager.bots_state),
            "last_balance": None,
            "last_scan": None,
            "redacted": True,
        }
    enriched_state = {}
    stored = await _load_stored_bmed_predictions()
    for k, st in manager.bots_state.items():
        copy_st = dict(st) if isinstance(st, dict) else {}
        if k == "bmed":
            existing_preds = _extract_predictions_list(copy_st)
            if existing_preds:
                copy_st["predictions"] = existing_preds
            elif stored.get("predictions"):
                copy_st["predictions"] = stored["predictions"]
        elif k == "crypto":
            if manager.last_balance is not None:
                copy_st["balance"] = manager.last_balance
                copy_st["free_usdc"] = manager.last_balance
                raw_p = dict(copy_st.get("raw_payload") or {})
                raw_p.setdefault("balance", manager.last_balance)
                raw_p.setdefault("free_usdc", manager.last_balance)
                copy_st["raw_payload"] = raw_p
            if isinstance(manager.last_scan, dict):
                copy_st["last_scan"] = manager.last_scan
        enriched_state[k] = copy_st
    return {
        "catalog": manager.bots_catalog,
        "bots_state": enriched_state,
        "last_balance": manager.last_balance,
        "last_scan": manager.last_scan,
        "github_dispatch": github_dispatch.status(),
    }



@app.get("/api/bots/telemetry")
async def get_bots_telemetry(request: Request):
    heartbeats = await db.get_all_heartbeats_db()
    if not await _full_access(request):
        public_heartbeats = []
        if isinstance(heartbeats, list):
            for hb in heartbeats:
                if isinstance(hb, dict):
                    public_heartbeats.append({
                        "bot_key": hb.get("bot_key"),
                        "status": hb.get("status"),
                        "last_ping": hb.get("last_ping"),
                    })
        return {
            "heartbeats": public_heartbeats,
            "bots_state": redact_bots_state(manager.bots_state),
            "capabilities": {},
            "redacted": True,
        }
    caps = await db.get_all_bot_capabilities_db()
    return {
        "heartbeats": heartbeats,
        "bots_state": manager.bots_state,
        "capabilities": caps,
    }


@app.get("/api/bots/{bot_name}/detail")
async def get_bot_detail(bot_name: str, request: Request):
    key = manager._resolve_key(bot_name)
    spec = next((b for b in manager.bots_catalog if b["key"] == key), None)
    if not await _full_access(request):
        state = redact_bot_state(manager.bots_state.get(key) or {})
        if not spec and not state:
            raise HTTPException(404, "Bot introuvable")
        return {
            "key": key,
            "catalog": spec or {},
            "state": state,
            "capabilities": [],
            "redacted": True,
        }
    state = dict(manager.bots_state.get(key) or {})
    if key == "bmed":
        existing_preds = _extract_predictions_list(state)
        if existing_preds:
            state["predictions"] = existing_preds
        else:
            stored = await _load_stored_bmed_predictions()
            if stored.get("predictions"):
                state["predictions"] = stored["predictions"]
    if not spec and not state:
        raise HTTPException(404, "Bot introuvable")
    caps = await db.get_bot_capabilities_db(key)
    return {
        "key": key,
        "catalog": spec or {},
        "state": state,
        "capabilities": caps,
    }


class BotControlBody(BaseModel):
    bot: str
    active: bool


@app.post("/api/bots/control")
async def control_bot(body: BotControlBody, _=Depends(require_auth)):
    updated = manager.set_bot_control(body.bot, body.active)
    await manager.broadcast({
        "type": "brain_bot_control",
        "bot": updated["key"],
        "active": updated["active"],
        "state": updated,
        "bots_state": manager.bots_state,
    })
    return {"status": "ok", "bot": updated}


class BotCommandBody(BaseModel):
    command: str
    params: dict = {}


@app.post("/api/bots/{bot_name}/command")
async def send_bot_command(bot_name: str, body: BotCommandBody, _=Depends(require_auth)):
    resolved_key = manager._resolve_key(bot_name)
    cmd = await manager.enqueue_command(resolved_key, body.command, body.params, source="dashboard")
    await manager.broadcast({
        "type": "bot_command", "bot": resolved_key, "command": cmd,
    })
    return {"status": "ok", "bot": resolved_key, "command": cmd}


@app.get("/api/bots/{bot_name}/commands")
async def poll_bot_commands(bot_name: str, request: Request, _=Depends(_verify_bot_or_orchestrator)):
    resolved_key = manager._resolve_key(bot_name)
    commands = await manager.pop_commands(resolved_key)
    await db.upsert_heartbeat_db(
        resolved_key,
        status="OK",
        summary=f"Poll commandes ({len(commands)} reçue(s))",
        metrics={"polled_commands": len(commands)},
    )
    return {"status": "ok", "bot": resolved_key, "commands": commands}


class PromptBody(BaseModel):
    prompt: str
    provider: str = "auto"
    api_key: Optional[str] = None


async def _build_runtime_context(prompt: str = "") -> dict:
    if not llm_manager._needs_ecosystem_context(prompt, None):
        return {}
    recent_events = await db.get_recent_bot_events_db(limit_per_bot=3)
    stored_bmed = await _load_stored_bmed_predictions()
    bmed_preds = stored_bmed.get("predictions") or []
    return {
        "bots_state": manager.bots_state,
        "last_crypto_scan": manager.last_scan,
        "last_crypto_balance": manager.last_balance,
        "recent_events": recent_events,
        "bmed_predictions_summary": {
            "count": len(bmed_preds),
            "sample": bmed_preds[:6],
        },
    }


@app.post("/api/test-llm")
async def test_llm(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = await _build_runtime_context(body.prompt)
    try:
        response = await llm_manager.generate_response(
            body.prompt,
            provider=provider,
            context=context,
            direct_api_key=body.api_key,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/chat")
async def chat_endpoint(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = await _build_runtime_context(body.prompt)
    try:
        response = await llm_manager.generate_response(
            body.prompt,
            provider=provider,
            context=context,
            direct_api_key=body.api_key,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        return {"response": f"⚠️ Erreur du Cerveau : {str(e)}", "provider": provider}


class AssistantPersoAskBody(BaseModel):
    prompt: str
    system_instruction: Optional[str] = None
    provider: str = "auto"
    history: Optional[list[dict[str, str]]] = None


_ASSISTANT_RATE_LIMIT = 20
_ASSISTANT_RATE_WINDOW_S = 60.0
_ASSISTANT_RATE: dict[str, list[float]] = {}


def _assistant_rate_ok(identity: str) -> bool:
    now = time.monotonic()
    hits = [t for t in _ASSISTANT_RATE.get(identity, []) if now - t < _ASSISTANT_RATE_WINDOW_S]
    if len(hits) >= _ASSISTANT_RATE_LIMIT:
        _ASSISTANT_RATE[identity] = hits
        return False
    hits.append(now)
    _ASSISTANT_RATE[identity] = hits
    return True


async def require_assistant_access(request: Request) -> str:
    """
    Accès réservé au satellite Assistant-Perso (son token par bot) ou à la
    session du propriétaire. Retourne l'identité pour le rate-limit.
    """
    if _session_ok(request.cookies):
        return "session"
    bot_token = (request.headers.get("x-bot-token") or "").strip()
    if not bot_token:
        auth = (request.headers.get("authorization") or "").strip()
        bot_token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth
    if not bot_token:
        raise HTTPException(401, "Token du bot assistant_perso requis")
    if ORCHESTRATOR_SECRET and hmac.compare_digest(bot_token, ORCHESTRATOR_SECRET):
        raise HTTPException(403, "Le secret partagé ne donne plus accès à cet endpoint : utilise le token du bot assistant_perso")
    if db.get_pool() is None:
        raise HTTPException(503, "Base de données indisponible")
    bot_key = await db.get_bot_by_token_hash_db(_hash_bot_token(bot_token))
    if bot_key != "assistant_perso":
        raise HTTPException(403, "Cet endpoint est réservé au bot assistant_perso")
    return "assistant_perso"


@app.post("/api/assistant-perso/ask")
async def assistant_perso_ask(
    body: AssistantPersoAskBody,
    request: Request,
    identity: str = Depends(require_assistant_access),
):
    if not _assistant_rate_ok(identity):
        raise HTTPException(429, "Trop de demandes, réessaie dans une minute")

    clean_prompt = (body.prompt or "").strip()
    if not clean_prompt:
        raise HTTPException(400, "Le champ 'prompt' est requis.")
    if len(clean_prompt) > 4000:
        raise HTTPException(400, "Question trop longue (4000 caractères max)")

    history: list[dict[str, str]] = []
    for item in (body.history or [])[-10:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        content = str(item.get("content") or "").strip()[:2000]
        if role in {"user", "assistant"} and content:
            history.append({"role": role, "content": content})

    provider = (body.provider or "auto").strip().lower()
    if provider != "auto" and provider not in llm_manager.PROVIDER_URLS and provider != "ollama":
        provider = "auto"
    # L'instruction système est fixée côté serveur : celle de l'appelant
    # est ignorée pour empêcher le détournement en proxy LLM général.
    pedagogy_header = (
        "Tu es un professeur particulier bienveillant, rapide et clair pour un élève de 4ème (13 ans). "
        "Si la question est courte, incomplète ou comporte des fautes, déduis l'intention probable "
        "avec bon sens, explique étape par étape simplement, et propose une mini-vérification courte."
    )

    full_prompt = f"{pedagogy_header}\n\nQuestion de l'élève :\n{clean_prompt}"

    try:
        reply = await llm_manager.generate_response(
            full_prompt,
            provider=provider,
            context={"bot": "assistant_perso"},
            use_chat_history=False,
            extra_messages=history,
            allow_actions=False,
        )
        asyncio.create_task(
            _ingest_bot_report(
                "assistant_perso",
                {
                    "bot": "assistant_perso",
                    "status": "ok",
                    "type": "homework_help",
                    "summary": "Réponse générée via BrainBot",
                    "message": "Réponse générée via BrainBot",
                },
            )
        )
        return {"status": "ok", "response": reply, "provider": provider}
    except Exception as e:
        asyncio.create_task(
            _ingest_bot_report(
                "assistant_perso",
                {
                    "bot": "assistant_perso",
                    "status": "error",
                    "type": "ask_error",
                    "summary": f"Erreur BrainBot : {e}",
                    "message": f"Erreur BrainBot : {e}",
                    "error": str(e),
                },
            )
        )
        raise HTTPException(502, "Le service d'aide aux devoirs n'a pas pu répondre")


class BotRequestKeyBody(BaseModel):
    provider: Optional[str] = None
    key_name: Optional[str] = None
    service: Optional[str] = None
    bot: Optional[str] = None
    bot_key: Optional[str] = None


async def _resolve_requested_key(provider: Optional[str], bot_key: str) -> dict:
    """
    Distribue UNE clé au bot authentifié par token.

    Règles : provider canonique uniquement, capability explicite requise
    (aucun repli automatique), providers financiers exclus, une seule clé
    par réponse, chaque accès journalisé.
    """
    provider_clean = (provider or "").strip().lower()
    caps = await _bot_capabilities_canonical(bot_key)

    if provider_clean and provider_clean != "auto":
        canon = _canonical_provider(provider_clean)
        if canon is None:
            await db.log_key_access_db(bot_key, provider_clean, False, "provider inconnu")
            raise HTTPException(400, f"Provider inconnu : '{provider_clean}'")
        if canon == "hyperliquid":
            await db.log_key_access_db(bot_key, canon, False, "provider financier exclu")
            raise HTTPException(403, "Les providers financiers ne sont pas distribuables aux satellites")
        if canon not in caps:
            await db.log_key_access_db(bot_key, canon, False, "capability absente")
            raise HTTPException(
                403,
                f"Le bot '{bot_key}' n'a pas la capability '{canon}'. "
                f"Ajoute-la via POST /api/vault/capabilities.",
            )
        providers_to_try = [canon]
    else:
        if not caps:
            await db.log_key_access_db(bot_key, "auto", False, "aucune capability configurée")
            raise HTTPException(
                403,
                f"Le bot '{bot_key}' n'a aucune capability configurée. "
                f"Ajoute-en via POST /api/vault/capabilities.",
            )
        providers_to_try = [p for p in llm_manager.AUTO_PROVIDER_PRIORITY if p in caps]
        providers_to_try += sorted(caps - set(providers_to_try))

    for prov in providers_to_try:
        prov_keys = await llm_manager.get_keys_for_provider(prov)
        if not prov_keys:
            continue
        await db.log_key_access_db(bot_key, prov, True, "request-key")
        await db.upsert_heartbeat_db(
            bot_key,
            status="OK",
            summary=f"Clé API fournie ({prov})",
            metrics={"provider": prov},
        )
        return {
            "status": "ok",
            "bot": bot_key,
            "provider": prov,
            "key": prov_keys[0],
            "api_key": prov_keys[0],
        }

    await db.log_key_access_db(bot_key, providers_to_try[0], False, "aucune clé disponible")
    raise HTTPException(404, f"Aucune clé disponible pour '{', '.join(providers_to_try)}'.")


@app.get("/api/bots/request-key")
async def request_key_get(
    provider: Optional[str] = Query(default=None),
    key_name: Optional[str] = Query(default=None),
    service: Optional[str] = Query(default=None),
    bot: Optional[str] = Query(default=None),
    bot_key_param: Optional[str] = Query(default=None, alias="bot_key"),
    bot_key: str = Depends(require_bot_token),
):
    declared = bot or bot_key_param
    if declared and manager._resolve_key(declared) != bot_key:
        raise HTTPException(403, "Le bot déclaré ne correspond pas au token présenté")
    return await _resolve_requested_key(provider or key_name or service, bot_key)


@app.post("/api/bots/request-key")
async def request_key_post(
    body: Optional[BotRequestKeyBody] = None,
    provider: Optional[str] = Query(default=None),
    key_name: Optional[str] = Query(default=None),
    service: Optional[str] = Query(default=None),
    bot: Optional[str] = Query(default=None),
    bot_key_param: Optional[str] = Query(default=None, alias="bot_key"),
    bot_key: str = Depends(require_bot_token),
):
    eff_provider = (
        (body.provider if body and body.provider else None)
        or (body.key_name if body and body.key_name else None)
        or (body.service if body and body.service else None)
        or provider
        or key_name
        or service
    )
    declared = (
        (body.bot if body and body.bot else None)
        or (body.bot_key if body and body.bot_key else None)
        or bot
        or bot_key_param
    )
    if declared and manager._resolve_key(declared) != bot_key:
        raise HTTPException(403, "Le bot déclaré ne correspond pas au token présenté")
    return await _resolve_requested_key(eff_provider, bot_key)


# ─── Proxy LLM : brainbot appelle le fournisseur, le satellite ne voit
# jamais la clé. Même règles que request-key (token par bot + capability).

class LlmProxyBody(BaseModel):
    prompt: str
    provider: Optional[str] = None
    model: Optional[str] = None
    system_prompt: Optional[str] = None


@app.post("/api/llm/chat")
async def llm_proxy_chat(
    body: LlmProxyBody,
    bot_key: str = Depends(require_bot_token),
):
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise HTTPException(400, "Paramètre 'prompt' requis")
    if len(prompt) > 8000:
        raise HTTPException(400, "Prompt trop long (8000 caractères max)")
    system_prompt = (body.system_prompt or "Tu es un assistant utile.").strip()[:2000]

    caps = await _bot_capabilities_canonical(bot_key)
    llm_caps = caps & (set(llm_manager.PROVIDER_URLS) | {"ollama"})
    provider_clean = (body.provider or "").strip().lower()
    if provider_clean and provider_clean != "auto":
        canon = _canonical_provider(provider_clean)
        if canon is None or canon not in llm_caps:
            await db.log_key_access_db(bot_key, provider_clean, False, "proxy sans capability")
            raise HTTPException(403, f"Le bot '{bot_key}' n'a pas accès au provider '{provider_clean}'")
        candidates = [canon]
    else:
        if not llm_caps:
            await db.log_key_access_db(bot_key, "auto", False, "proxy sans capability LLM")
            raise HTTPException(403, f"Le bot '{bot_key}' n'a aucune capability LLM configurée")
        candidates = [p for p in llm_manager.AUTO_PROVIDER_PRIORITY if p in llm_caps]
        candidates += sorted(llm_caps - set(candidates))

    last_provider = candidates[0]
    for prov in candidates:
        last_provider = prov
        model = body.model or llm_manager.DEFAULT_MODELS.get(prov, "gpt-4o-mini")
        try:
            if prov == "ollama":
                text = await asyncio.wait_for(
                    llm_manager._call_ollama(prompt, body.model, system_prompt, None),
                    timeout=60,
                )
            else:
                keys = await llm_manager.get_keys_for_provider(prov)
                if not keys:
                    continue
                text = await asyncio.wait_for(
                    llm_manager._call_openai_format(prov, keys[0], prompt, model, system_prompt, None),
                    timeout=60,
                )
        except Exception:
            continue
        await db.log_key_access_db(bot_key, prov, True, "proxy llm")
        return {
            "status": "ok",
            "bot": bot_key,
            "provider": prov,
            "model": model,
            "response": text,
        }

    await db.log_key_access_db(bot_key, last_provider, False, "proxy : fournisseurs en échec")
    raise HTTPException(502, "Les fournisseurs LLM autorisés n'ont pas répondu")


@app.post("/api/predictions")
async def receive_bmed_predictions(
    request: Request,
    _=Depends(_verify_bmed_or_orchestrator),
):
    raw_body = await request.json()
    payload = raw_body if isinstance(raw_body, dict) else {"predictions": raw_body}
    predictions = _extract_predictions_list(payload)
    count = int(payload.get("count") or len(predictions))
    normalized_payload = {
        **payload,
        "source": payload.get("source") or "BMED",
        "predictions": predictions,
        "count": count,
        "generated_at": payload.get("generated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }

    await db.save_bmed_predictions_db(normalized_payload)
    try:
        with open(BMED_PREDICTIONS_FILE, "w", encoding="utf-8") as f:
            json.dump(normalized_payload, f, indent=2, ensure_ascii=False)
    except Exception:
        pass

    if "bmed" in manager.bots_state:
        manager.bots_state["bmed"]["predictions"] = predictions
        manager.bots_state["bmed"]["active"] = True
        manager.bots_state["bmed"]["status"] = "actif"

    event_payload = {
        "bot": "bmed",
        "status": "ok",
        "active": True,
        "type": "predictions_update",
        "summary": f"{count} pronostic(s) reçu(s) depuis BMED",
        "message": f"{count} pronostic(s) reçu(s) depuis BMED",
        "count": count,
        "predictions": predictions,
        "generated_at": normalized_payload.get("generated_at"),
    }
    await _ingest_bot_report("bmed", event_payload)
    return {"status": "ok", "bot": "bmed", "received": count}


@app.get("/api/predictions")
async def get_bmed_predictions(request: Request):
    if not await _full_access(request):
        return {"predictions": [], "count": 0, "redacted": True}
    return await _load_stored_bmed_predictions()


class BotReportBody(BaseModel):
    bot: str
    status: str = "ok"
    active: Optional[bool] = None
    message: str = ""
    details: dict = {}
    timestamp: Optional[str] = None


async def _ingest_bot_report(bot_name: str, payload: dict) -> str:
    resolved_key = manager._resolve_key(bot_name)
    normalized_payload = dict(payload)
    if normalized_payload.get("message") and not normalized_payload.get("summary"):
        normalized_payload["summary"] = normalized_payload["message"]
    if str(normalized_payload.get("status", "")).lower() == "error" and not normalized_payload.get("error"):
        normalized_payload["error"] = normalized_payload.get("message") or "Erreur signalée par le bot"

    preds_in_report = _extract_predictions_list(normalized_payload)
    if resolved_key == "bmed" and preds_in_report:
        normalized_payload["predictions"] = preds_in_report
        normalized_payload["count"] = int(normalized_payload.get("count") or len(preds_in_report))
        await db.save_bmed_predictions_db(normalized_payload)
        if "bmed" in manager.bots_state:
            manager.bots_state["bmed"]["predictions"] = preds_in_report

    manager.record_bot_event(resolved_key, normalized_payload)
    await db.record_bot_event_db(resolved_key, normalized_payload)

    hb_status = str(
        normalized_payload.get("status")
        or ("ERROR" if normalized_payload.get("error") else "OK")
    ).upper()
    hb_summary = str(
        normalized_payload.get("message")
        or normalized_payload.get("summary")
        or normalized_payload.get("type")
        or f"Rapport reçu ({resolved_key})"
    )
    hb_error = normalized_payload.get("error") or normalized_payload.get("last_error")
    await db.upsert_heartbeat_db(
        resolved_key,
        status=hb_status,
        summary=hb_summary[:300],
        metrics=normalized_payload,
        last_error=str(hb_error) if hb_error else None,
    )

    if resolved_key in LLM_ANALYZED_BOTS:
        asyncio.create_task(llm_manager.analyze_bot_event_autonomously(resolved_key, normalized_payload))

    await manager.broadcast({
        "type": "bot_event",
        "bot": resolved_key,
        "data": normalized_payload,
        "bot_state": manager.bots_state.get(resolved_key, {}),
        "bots_state": manager.bots_state,
    })
    return resolved_key


@app.post("/api/report")
async def receive_bot_report(
    body: BotReportBody,
    _=Depends(_verify_report_or_orchestrator),
):
    payload = body.model_dump()
    resolved_key = await _ingest_bot_report(body.bot, payload)
    return {"ok": True, "status": "ok", "bot": resolved_key}


@app.post("/api/bots/{bot_name}/event")
async def bot_generic_event(
    bot_name: str,
    request: Request,
    _=Depends(_verify_bot_or_orchestrator),
):
    raw_body = await request.json()
    payload = raw_body if isinstance(raw_body, dict) else {"value": raw_body}
    resolved_key = await _ingest_bot_report(bot_name, payload)
    return {"status": "ok", "bot": resolved_key}


class BotMemoryBody(BaseModel):
    bot_name: str
    role: str
    details: str


@app.get("/api/memory")
async def list_bot_memory(_=Depends(require_auth)):
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT bot_name, role, details, updated_at FROM bots_memory ORDER BY bot_name"
        )
    return [
        {
            "bot_name": r["bot_name"],
            "role": r["role"],
            "details": r["details"],
            "updated_at": r["updated_at"].isoformat(),
        }
        for r in rows
    ]


@app.post("/api/memory")
async def save_bot_memory(body: BotMemoryBody, _=Depends(require_auth)):
    await db.upsert_bot_memory(body.bot_name, body.role, body.details)
    return {"ok": True}


@app.delete("/api/memory/{bot_name}")
async def delete_bot_memory(bot_name: str, _=Depends(require_auth)):
    pool = db.get_pool()
    if pool is None:
        raise HTTPException(503, "Base de données non initialisée")
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM bots_memory WHERE bot_name = $1", bot_name.strip())
    return {"ok": True}


async def _ws_handler(websocket: WebSocket):
    # Le contrôle des bots exige la session du propriétaire. Sans session,
    # la connexion reste en lecture seule avec la vue publique expurgée.
    authenticated = _session_ok(websocket.cookies)
    await manager.connect(websocket, authenticated=authenticated)
    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
            except Exception:
                continue
            if isinstance(msg, dict) and msg.get("type") == "brain_bot_control":
                if not authenticated:
                    continue
                bot_key = str(msg.get("bot", "")).strip()
                active = bool(msg.get("active", False))
                if bot_key:
                    updated = manager.set_bot_control(bot_key, active)
                    await manager.broadcast({
                        "type": "brain_bot_control",
                        "bot": updated["key"],
                        "active": updated["active"],
                        "state": updated,
                        "bots_state": manager.bots_state,
                    })
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)


@app.websocket("/ws/crypto")
async def websocket_crypto(websocket: WebSocket):
    await _ws_handler(websocket)


@app.websocket("/ws/planets")
async def websocket_planets(websocket: WebSocket):
    await _ws_handler(websocket)
