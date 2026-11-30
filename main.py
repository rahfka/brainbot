from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
import llm_manager
import security

# On importe le manager et les routes du bot crypto
from bots.registry import manager
from bots.crypto import router as crypto_router

SESSION_COOKIE = "cerveau_session"


@asynccontextmanager
async def lifespan(app):
    await db.init_db()
    security.init_fernet()
    security.init_serializer()
    yield


app = FastAPI(title="Cerveau", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")

# On branche les routes HTTP du bot crypto
app.include_router(crypto_router, prefix="/api/crypto", tags=["Crypto Bot"])


# ---------- Auth dependency ----------

async def require_auth(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "Non authentifié")
    try:
        security.verify_session(token)
    except Exception:
        raise HTTPException(401, "Session invalide")
    return True


# ---------- Pages ----------

@app.get("/")
async def root():
    return FileResponse("static/index.html")


@app.get("/manifest.json")
async def manifest():
    return FileResponse("static/manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse("static/sw.js", media_type="application/javascript")


@app.get("/health")
async def health():
    return {"status": "ok"}


# ---------- Auth ----------

class LoginBody(BaseModel):
    password: str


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
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
    return {"authenticated": authenticated, "password_set": row is not None}


@app.post("/api/auth/setup")
async def auth_setup(body: LoginBody, response: Response):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        existing = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
        if existing:
            raise HTTPException(400, "Mot de passe déjà défini")
        hashed = security.hash_password(body.password)
        await conn.execute("INSERT INTO app_config (key, value) VALUES ('password_hash', $1)", hashed)
    token = security.create_session()
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="strict", secure=True, max_age=60 * 60 * 24 * 30
    )
    return {"ok": True}


@app.post("/api/auth/login")
async def auth_login(body: LoginBody, response: Response):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
    if not row:
        raise HTTPException(400, "Aucun mot de passe défini")
    if not security.verify_password(body.password, row["value"]):
        raise HTTPException(401, "Mot de passe incorrect")
    token = security.create_session()
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="strict", secure=True, max_age=60 * 60 * 24 * 30
    )
    return {"ok": True}


@app.post("/api/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


# ---------- Gestion des clés API ----------

class KeyBody(BaseModel):
    provider: str
    label: str = ""
    key: str


def _serialize_key(row):
    return {
        "id": row["id"],
        "provider": row["provider"],
        "label": row["label"],
        "created_at": row["created_at"].isoformat(),
    }


@app.get("/api/keys")
async def list_keys(_=Depends(require_auth)):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, provider, label, created_at FROM api_keys ORDER BY provider, created_at DESC"
        )
    return [_serialize_key(r) for r in rows]


@app.post("/api/keys")
async def add_key(body: KeyBody, _=Depends(require_auth)):
    pool = db.get_pool()
    encrypted = security.encrypt(body.key)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO api_keys (provider, label, encrypted_key) VALUES ($1, $2, $3) "
            "RETURNING id, provider, label, created_at",
            body.provider.strip().lower(), body.label, encrypted,
        )
    return _serialize_key(row)


@app.delete("/api/keys/{key_id}")
async def delete_key(key_id: int, _=Depends(require_auth)):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM api_keys WHERE id = $1", key_id)
    return {"ok": True}


@app.get("/api/keys/{key_id}/reveal")
async def reveal_key(key_id: int, _=Depends(require_auth)):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT encrypted_key FROM api_keys WHERE id = $1", key_id)
    if not row:
        raise HTTPException(404, "Clé introuvable")
    return {"key": security.decrypt(row["encrypted_key"])}


# ---------- Chat / Test du LLM ----------

class PromptBody(BaseModel):
    prompt: str
    provider: str = "auto"


@app.post("/api/test-llm")
async def test_llm(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = {
        "bots_state": manager.bots_state,
        "last_crypto_scan": manager.last_scan,
        "last_crypto_balance": manager.last_balance,
    }
    try:
        response = await llm_manager.generate_response(
            body.prompt,
            provider=provider,
            context=context,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/chat")
async def chat_endpoint(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = {
        "bots_state": manager.bots_state,
        "last_crypto_scan": manager.last_scan,
        "last_crypto_balance": manager.last_balance,
    }
    try:
        response = await llm_manager.generate_response(
            body.prompt,
            provider=provider,
            context=context,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        return {"response": f"⚠️ Erreur du Cerveau : {str(e)}", "provider": provider}


@app.get("/api/bots/request-key")
async def request_key(provider: str):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT encrypted_key FROM api_keys WHERE provider = $1 ORDER BY RANDOM() LIMIT 1",
            provider.strip().lower()
        )
    if row:
        decrypted = security.decrypt(row["encrypted_key"])
        return {"status": "ok", "key": decrypted}
    else:
        return {"status": "error", "message": f"Aucune clé disponible pour le fournisseur '{provider}'."}


@app.post("/api/bots/{bot_name}/event")
async def bot_generic_event(bot_name: str, data: dict):
    manager.record_bot_event(bot_name, data)
    return {"status": "ok", "bot": bot_name}

from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
import llm_manager
import security

# On importe le manager et les routes du bot crypto
from bots.registry import manager
from bots.crypto import router as crypto_router

SESSION_COOKIE = "cerveau_session"


@asynccontextmanager
async def lifespan(app):
    await db.init_db()
    security.init_fernet()
    security.init_serializer()
    yield


app = FastAPI(title="Cerveau", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")

# On branche les routes HTTP du bot crypto
app.include_router(crypto_router, prefix="/api/crypto", tags=["Crypto Bot"])


# ---------- Auth dependency ----------

async def require_auth(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "Non authentifié")
    try:
        security.verify_session(token)
    except Exception:
        raise HTTPException(401, "Session invalide")
    return True


# ---------- Pages ----------

@app.get("/")
async def root():
    return FileResponse("static/index.html")


@app.get("/manifest.json")
async def manifest():
    return FileResponse("static/manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse("static/sw.js", media_type="application/javascript")


@app.get("/health")
async def health():
    return {"status": "ok"}


# ---------- Auth ----------

class LoginBody(BaseModel):
    password: str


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
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
    return {"authenticated": authenticated, "password_set": row is not None}


@app.post("/api/auth/setup")
async def auth_setup(body: LoginBody, response: Response):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        existing = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
        if existing:
            raise HTTPException(400, "Mot de passe déjà défini")
        hashed = security.hash_password(body.password)
        await conn.execute("INSERT INTO app_config (key, value) VALUES ('password_hash', $1)", hashed)
    token = security.create_session()
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="strict", secure=True, max_age=60 * 60 * 24 * 30
    )
    return {"ok": True}


@app.post("/api/auth/login")
async def auth_login(body: LoginBody, response: Response):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM app_config WHERE key = 'password_hash'")
    if not row:
        raise HTTPException(400, "Aucun mot de passe défini")
    if not security.verify_password(body.password, row["value"]):
        raise HTTPException(401, "Mot de passe incorrect")
    token = security.create_session()
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="strict", secure=True, max_age=60 * 60 * 24 * 30
    )
    return {"ok": True}


@app.post("/api/auth/logout")
async def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


# ---------- Gestion des clés API ----------

class KeyBody(BaseModel):
    provider: str
    label: str = ""
    key: str


def _serialize_key(row):
    return {
        "id": row["id"],
        "provider": row["provider"],
        "label": row["label"],
        "created_at": row["created_at"].isoformat(),
    }


@app.get("/api/keys")
async def list_keys(_=Depends(require_auth)):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, provider, label, created_at FROM api_keys ORDER BY provider, created_at DESC"
        )
    return [_serialize_key(r) for r in rows]


@app.post("/api/keys")
async def add_key(body: KeyBody, _=Depends(require_auth)):
    pool = db.get_pool()
    encrypted = security.encrypt(body.key)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO api_keys (provider, label, encrypted_key) VALUES ($1, $2, $3) "
            "RETURNING id, provider, label, created_at",
            body.provider.strip().lower(), body.label, encrypted,
        )
    return _serialize_key(row)


@app.delete("/api/keys/{key_id}")
async def delete_key(key_id: int, _=Depends(require_auth)):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM api_keys WHERE id = $1", key_id)
    return {"ok": True}


@app.get("/api/keys/{key_id}/reveal")
async def reveal_key(key_id: int, _=Depends(require_auth)):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT encrypted_key FROM api_keys WHERE id = $1", key_id)
    if not row:
        raise HTTPException(404, "Clé introuvable")
    return {"key": security.decrypt(row["encrypted_key"])}


# ---------- Chat / Test du LLM ----------

class PromptBody(BaseModel):
    prompt: str
    provider: str = "auto"


@app.post("/api/test-llm")
async def test_llm(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = {
        "bots_state": manager.bots_state,
        "last_crypto_scan": manager.last_scan,
        "last_crypto_balance": manager.last_balance,
    }
    try:
        response = await llm_manager.generate_response(
            body.prompt,
            provider=provider,
            context=context,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/chat")
async def chat_endpoint(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = {
        "bots_state": manager.bots_state,
        "last_crypto_scan": manager.last_scan,
        "last_crypto_balance": manager.last_balance,
    }
    try:
        response = await llm_manager.generate_response(
            body.prompt,
            provider=provider,
            context=context,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        return {"response": f"⚠️ Erreur du Cerveau : {str(e)}", "provider": provider}


@app.get("/api/bots/request-key")
async def request_key(provider: str):
    pool = db.get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT encrypted_key FROM api_keys WHERE provider = $1 ORDER BY RANDOM() LIMIT 1",
            provider.strip().lower()
        )
    if row:
        decrypted = security.decrypt(row["encrypted_key"])
        return {"status": "ok", "key": decrypted}
    else:
        return {"status": "error", "message": f"Aucune clé disponible pour le fournisseur '{provider}'."}


@app.post("/api/bots/{bot_name}/event")
async def bot_generic_event(bot_name: str, data: dict):
    manager.record_bot_event(bot_name, data)
    return {"status": "ok", "bot": bot_name}

# ---------- Gestion de la Mémoire des Bots ----------

class BotMemoryBody(BaseModel):
    bot_name: str
    role: str
    details: str


@app.get("/api/memory")
async def list_bot_memory(_=Depends(require_auth)):
    pool = db.get_pool()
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
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM bots_memory WHERE bot_name = $1", bot_name.strip())
    return {"ok": True}

# ---------- WebSocket (Temps réel global) ----------

@app.websocket("/ws/crypto")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)
