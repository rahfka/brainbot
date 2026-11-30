from datetime import datetime
from typing import Any
from fastapi import WebSocket

DEFAULT_BOTS_CATALOG: list[dict[str, Any]] = [
    {
        "key": "crypto",
        "name": "Crypto",
        "role": "Bot trader Hyperliquid",
        "repo": "rahfka/brainbot",
        "status": "en ligne",
        "active": True,
        "accent": "#38bdf8",
        "halo_color": 0x38bdf8,
        "orbit_speed": 0.36,
        "spin_speed": 1.15,
        "size": 0.64,
        "texture": "https://cdn.mos.cms.futurecdn.net/RTWbvW3UaZopswvH8LkYG9.jpg",
        "view": "crypto",
    },
    {
        "key": "actu",
        "name": "ActuTV",
        "role": "Rédaction et publication d'articles WordPress",
        "repo": "rahfka/bot-actutv09",
        "status": "en attente",
        "active": False,
        "accent": "#f59e0b",
        "halo_color": 0xf59e0b,
        "orbit_speed": 0.24,
        "spin_speed": 0.85,
        "size": 0.78,
        "texture": "https://cdn.mos.cms.futurecdn.net/oJfdc57MUa46cM8pyEWy79-1024-80.jpg",
        "view": None,
    },
    {
        "key": "bmed",
        "name": "BMED",
        "role": "Bot de pronostic foot et tennis",
        "repo": "rahfka/BMED",
        "status": "en attente",
        "active": False,
        "accent": "#4ade80",
        "halo_color": 0x4ade80,
        "orbit_speed": 0.18,
        "spin_speed": 0.95,
        "size": 0.74,
        "texture": "https://cdn.mos.cms.futurecdn.net/CezGDwWwaU3R5woZEHyVf7-2000-80.jpg",
        "view": None,
    },
    {
        "key": "nailsbypam",
        "name": "Nailsbypam",
        "role": "App web prise de rendez-vous",
        "repo": "rahfka/nailsbypam",
        "status": "en attente",
        "active": False,
        "accent": "#f472b6",
        "halo_color": 0xf472b6,
        "orbit_speed": 0.14,
        "spin_speed": 1.05,
        "size": 0.68,
        "texture": "https://cdn.mos.cms.futurecdn.net/RTWbvW3UaZopswvH8LkYG9.jpg",
        "view": None,
    },
    {
        "key": "betpulse",
        "name": "BetPulse",
        "role": "App web de pronostic foot et tennis",
        "repo": "rahfka/betpulse-pro",
        "status": "en attente",
        "active": False,
        "accent": "#a855f7",
        "halo_color": 0xa855f7,
        "orbit_speed": 0.11,
        "spin_speed": 0.90,
        "size": 0.72,
        "texture": "https://cdn.mos.cms.futurecdn.net/oJfdc57MUa46cM8pyEWy79-1024-80.jpg",
        "view": None,
    },
    {
        "key": "assistant_perso",
        "name": "AssistantPerso",
        "role": "Aide aux devoirs collège (4ème)",
        "repo": "rahfka/Assistant-Perso",
        "status": "en attente",
        "active": False,
        "accent": "#2dd4bf",
        "halo_color": 0x2dd4bf,
        "orbit_speed": 0.09,
        "spin_speed": 1.10,
        "size": 0.70,
        "texture": "https://cdn.mos.cms.futurecdn.net/CezGDwWwaU3R5woZEHyVf7-2000-80.jpg",
        "view": None,
    },
]


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.last_scan: dict[str, Any] | None = None
        self.last_balance: float | None = None
        self.bots_catalog: list[dict[str, Any]] = [dict(b) for b in DEFAULT_BOTS_CATALOG]
        self.bots_state: dict[str, Any] = {
            b["key"]: {
                "name": b["name"],
                "role": b["role"],
                "repo": b["repo"],
                "status": b["status"],
                "active": b["active"],
            }
            for b in self.bots_catalog
        }

    def _resolve_key(self, bot_identifier: str) -> str:
        ident = (bot_identifier or "").strip().lower()
        for b in self.bots_catalog:
            if b["key"].lower() == ident or b["name"].lower() == ident:
                return b["key"]
        for k, v in self.bots_state.items():
            if k.lower() == ident or str(v.get("name", "")).lower() == ident:
                return k
        return ident

    def set_bot_control(self, bot_identifier: str, active: bool) -> dict[str, Any]:
        key = self._resolve_key(bot_identifier)
        state = self.bots_state.get(key, {"name": bot_identifier, "status": "en attente"})
        state["active"] = bool(active)
        state["status"] = "géré" if active else "en veille"
        state["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
        self.bots_state[key] = state
        return {"key": key, **state}

    def record_bot_event(self, bot_name: str, payload: dict[str, Any]):
        key = self._resolve_key(bot_name)
        current = self.bots_state.get(key, {"name": bot_name})
        current.update({
            "active": True,
            "status": "actif",
            "last_seen": datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC"),
            "last_payload": payload,
        })
        self.bots_state[key] = current

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        if websocket not in self.active_connections:
            self.active_connections.append(websocket)
        try:
            await websocket.send_json({
                "type": "bots_sync",
                "catalog": self.bots_catalog,
                "bots_state": self.bots_state,
            })
        except Exception:
            pass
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
