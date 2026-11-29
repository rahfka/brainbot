from datetime import datetime
from typing import Any
from fastapi import WebSocket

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

# L'instance unique partagée par tous les fichiers
manager = ConnectionManager()
