from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
import llm_manager
import security

SESSION_COOKIE = "cerveau_session"


@asynccontextmanager
async def lifespan(app):
    await db.init_db()
    security.init_fernet()
    security.init_serializer()
    yield


app = FastAPI(title="Cerveau", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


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


# ==========================================
# GESTION DU TEMPS RÉEL (WEBSOCKET, SCAN & WEBHOOK)
# ==========================================

class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.last_scan: dict[str, Any] | None = None
        self.last_balance: float | None = None
        self.bots_state: dict[str, Any] = {
            "Crypto": {"status": "en ligne", "exchange": "Hyperliquid"},
            "ActuTV": {"status": "en attente"},
            "BMED": {"status": "en attente"},
        }

    def record_bot_event(self, bot_name: str, payload: dict[str, Any]):
        key = next((k for k in self.bots_state if k.lower() == bot_name.strip().lower()), bot_name)
        current = self.bots_state.get(key, {})
        current.update({
            "status": "actif",
            "last_seen": datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC"),
            "last_payload": payload,
        })
        self.bots_state[key] = current

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        if websocket not in self.active_connections:
            self.active_connections.append(websocket)
        if self.last_scan is not None:
            try:
                await websocket.send_json(self.last_scan)
            except Exception:
                pass
        elif self.last_balance is not None:
            try:
                await websocket.send_json({"type": "balance", "balance": self.last_balance})
            except Exception:
                pass

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        stale: list[WebSocket] = []
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                stale.append(connection)
        for dead in stale:
            self.disconnect(dead)


manager = ConnectionManager()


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


# --- NOUVELLE ROUTE POUR LE CHAT ---
@app.post("/api/chat")
async def chat_endpoint(body: PromptBody, _=Depends(require_auth)):
    provider = (body.provider or "auto").strip().lower()
    context = {
        "bots_state": manager.bots_state,
        "last_crypto_scan": manager.last_scan,
        "last_crypto_balance": manager.last_balance,
    }
    
    # On ajoute un contexte système pour que l'IA sache qui elle est
    prompt_avec_contexte = (
        "Tu es BrainBot, l'IA centrale qui surveille et gère les bots de l'utilisateur. "
        "Tes bots actuels sont : Crypto (Hyperliquid), ActuTV (articles) et BMED (pronostics). "
        "Réponds de manière amicale, professionnelle et directe. Voici l'état actuel des bots : "
        f"{context}\n\n"
        f"Question de l'utilisateur : {body.prompt}"
    )
    
    try:
        response = await llm_manager.generate_response(
            prompt_avec_contexte,
            provider=provider,
            context=context,
        )
        return {"response": response, "provider": provider}
    except Exception as e:
        return {"response": f"⚠️ Erreur du Cerveau : {str(e)}", "provider": provider}


# --- NOUVELLE ROUTE : PARTAGE DE CLÉS API POUR LES BOTS ---
@app.get("/api/bots/request-key")
async def request_key(provider: str):
    """Permet à un bot externe de récupérer une clé API si la sienne est épuisée."""
    pool = db.get_pool()
    async with pool.acquire() as conn:
        # On prend une clé au hasard pour ce fournisseur
        row = await conn.fetchrow(
            "SELECT encrypted_key FROM api_keys WHERE provider = $1 ORDER BY RANDOM() LIMIT 1",
            provider.strip().lower()
        )
    if row:
        decrypted = security.decrypt(row["encrypted_key"])
        return {"status": "ok", "key": decrypted}
    else:
        return {"status": "error", "message": f"Aucune clé disponible pour le fournisseur '{provider}'."}


# ---------- WebSockets & Webhooks ----------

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


@app.post("/api/crypto/scan")
async def crypto_scan(data: dict):
    if not data.get("time"):
        data["time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
    data["type"] = "scan"
    bal = data.get("balance")
    if bal is not None:
        try:
            manager.last_balance = float(bal)
        except (TypeError, ValueError):
            pass
    manager.last_scan = data
    manager.record_bot_event("Crypto", data)
    await manager.broadcast(data)
    return {"status": "ok", "clients": len(manager.active_connections)}


@app.post("/api/crypto/webhook")
async def crypto_webhook(data: dict):
    data["time"] = datetime.now().strftime("%H:%M:%S")
    bal = data.get("balance")
    if bal is not None:
        try:
            manager.last_balance = float(bal)
        except (TypeError, ValueError):
            pass
    if data.get("type") == "scan" or data.get("pairs"):
        manager.last_scan = data
    manager.record_bot_event("Crypto", data)
    await manager.broadcast(data)
    return {"status": "received", "clients": len(manager.active_connections)}


@app.post("/api/bots/{bot_name}/event")
async def bot_generic_event(bot_name: str, data: dict):
    manager.record_bot_event(bot_name, data)
    return {"status": "ok", "bot": bot_name}
