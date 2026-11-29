import asyncio
from fastapi import WebSocket, WebSocketDisconnect
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, Response, Depends
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel

import db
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

# ---------- Test du LLM ----------
from pydantic import BaseModel
import llm_manager

class PromptBody(BaseModel):
    prompt: str
    provider: str = "openai"

@app.post("/api/test-llm")
async def test_llm(body: PromptBody, _=Depends(require_auth)):
    try:
        response = await llm_manager.generate_response(body.prompt, provider=body.provider)
        return {"response": response}
    except Exception as e:
        raise HTTPException(500, str(e))

# ---------- Websocket Crypto ----------
import asyncio
import random
from fastapi import WebSocket, WebSocketDisconnect

@app.websocket("/ws/crypto")
async def websocket_crypto(websocket: WebSocket):
    await websocket.accept()
    # Prix de départ fictifs pour l'animation
    prices = {"BTC": 64000.0, "ETH": 3100.0, "SOL": 145.0, "BNB": 590.0}
    
    try:
        while True:
            # Simulation de mouvement des prix
            for coin in prices:
                variation = random.uniform(-0.005, 0.005) # Entre -0.5% et +0.5%
                prices[coin] = round(prices[coin] * (1 + variation), 2)
            
            # Envoi des données au front-end
            await websocket.send_json({
                "type": "prices",
                "data": [
                    {"symbol": coin, "price": price, "variation": round(random.uniform(-2.5, 2.5), 2)}
                    for coin, price in prices.items()
                ]
            })
            await asyncio.sleep(1.5) # Mise à jour toutes les 1.5 secondes
    except WebSocketDisconnect:
        print("Client crypto déconnecté")
# ==========================================
# GESTION DU TEMPS RÉEL (WEBSOCKET & WEBHOOK)
# ==========================================

# Gestionnaire de connexions pour envoyer les données au téléphone
class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        for connection in self.active_connections:
            await connection.send_json(message)

manager = ConnectionManager()

# 1. Le WebSocket (c'est ce que ton téléphone écoute en permanence)
@app.websocket("/ws/crypto")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # On maintient la connexion ouverte
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)

# 2. Le Webhook (c'est ce que ton bot crypto va appeler)
@app.post("/api/crypto/webhook")
async def crypto_webhook(data: dict):
    # On ajoute un timestamp pour l'affichage
    from datetime import datetime
    data["time"] = datetime.now().strftime("%H:%M:%S")
    
    # On envoie instantanément au téléphone
    await manager.broadcast(data)
    return {"status": "received"}
