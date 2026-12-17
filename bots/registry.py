import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

import db

DEFAULT_BOTS_CATALOG: list[dict[str, Any]] = [
    {
        "key": "crypto",
        "name": "Crypto",
        "role": "Bot trader Hyperliquid",
        "repo": "rahfka/brainbot",
        "status": "en ligne",
        "active": True,
        "accent": "#38bdf8",
        "halo_color": 0x38BDDF8,
        "orbit_speed": 0.36,
        "spin_speed": 1.15,
        "size": 0.64,
        "texture": "https://cdn.mos.cms.futurecdn.net/RTWbvW3UaZopswvH8LkYG9.jpg",
        "view": "crypto",
        "features": ["raw_state", "health", "resources", "trading"],
    },
    {
        "key": "actu",
        "name": "ActuTV",
        "role": "Rédaction et publication d'articles WordPress",
        "repo": "rahfka/bot-actutv09",
        "status": "en attente",
        "active": False,
        "accent": "#f59e0b",
        "halo_color": 0xF59E0B,
        "orbit_speed": 0.24,
        "spin_speed": 0.85,
        "size": 0.78,
        "texture": "https://cdn.mos.cms.futurecdn.net/oJfdc57MUa46cM8pyEWy79-1024-80.jpg",
        "view": "planet",
        "features": ["raw_state", "health", "resources", "articles"],
    },
    {
        "key": "bmed",
        "name": "BMED",
        "role": "Bot de pronostic foot et tennis",
        "repo": "rahfka/BMED",
        "status": "en attente",
        "active": False,
        "accent": "#4ade80",
        "halo_color": 0x4ADE80,
        "orbit_speed": 0.18,
        "spin_speed": 0.95,
        "size": 0.74,
        "texture": "https://cdn.mos.cms.futurecdn.net/CezGDwWwaU3R5woZEHyVf7-2000-80.jpg",
        "view": "planet",
        "features": ["raw_state", "health", "resources", "predictions"],
    },
    {
        "key": "nailsbypam",
        "name": "Nailsbypam",
        "role": "App web prise de rendez-vous",
        "repo": "rahfka/nailsbypam",
        "status": "en attente",
        "active": False,
        "accent": "#f472b6",
        "halo_color": 0xF472B6,
        "orbit_speed": 0.14,
        "spin_speed": 1.05,
        "size": 0.68,
        "texture": "https://cdn.mos.cms.futurecdn.net/RTWbvW3UaZopswvH8LkYG9.jpg",
        "view": "planet",
        "features": ["raw_state", "health", "resources", "appointments"],
    },
    {
        "key": "assistant_perso",
        "name": "AssistantPerso",
        "role": "Aide aux devoirs collège (4ème)",
        "repo": "rahfka/Assistant-Perso",
        "status": "en attente",
        "active": False,
        "accent": "#2dd4bf",
        "halo_color": 0x2DD4BF,
        "orbit_speed": 0.09,
        "spin_speed": 1.10,
        "size": 0.70,
        "texture": "https://cdn.mos.cms.futurecdn.net/CezGDwWwaU3R5woZEHyVf7-2000-80.jpg",
        "view": "planet",
        "features": ["raw_state", "health", "resources", "homework"],
    },
    {
        "key": "amigo",
        "name": "Amigo",
        "role": "Mesure des tirages FDJ Amigo (papier uniquement)",
        "repo": "rahfka/bot-amigo",
        "status": "en attente",
        "active": False,
        "accent": "#facc15",
        "halo_color": 0xFACC15,
        "orbit_speed": 0.12,
        "spin_speed": 0.95,
        "size": 0.66,
        "texture": "https://cdn.mos.cms.futurecdn.net/oJfdc57MUa46cM8pyEWy79-1024-80.jpg",
        "view": "planet",
        "features": ["raw_state", "health", "resources", "draws"],
    },
    {
        "key": "autodetails",
        "name": "AutoDetails",
        "role": "Magazine automobile automatisé (autodetails.fr)",
        "repo": "rahfka/bot-autodetails",
        "status": "en attente",
        "active": False,
        "accent": "#fb923c",
        "halo_color": 0xFB923C,
        "orbit_speed": 0.21,
        "spin_speed": 0.90,
        "size": 0.72,
        "texture": "https://cdn.mos.cms.futurecdn.net/oJfdc57MUa46cM8pyEWy79-1024-80.jpg",
        "view": "planet",
        "features": ["raw_state", "health", "resources", "articles"],
    },
]

INACTIVE_STATUSES = {
    "en veille", "veille", "standby", "paused",
    "inactif", "inactive",
    "arrêté", "arrete", "stopped",
    "offline", "hors ligne",
}

BOT_ALIASES: dict[str, str] = {
    "bot-autodetails": "autodetails",
    "auto-details": "autodetails",
    "autodetails.fr": "autodetails",
    "bot-amigo": "amigo",
    "amigo-mesure": "amigo",
    "assistantperso": "assistant_perso",
    "assistant-perso": "assistant_perso",
    "assistant perso": "assistant_perso",
    "assistant_perso_bot": "assistant_perso",
    "assistant-4eme": "assistant_perso",
    "devoirs": "assistant_perso",
    "actutv": "actu",
    "actutv09": "actu",
    "bot-actutv09": "actu",
    "actu-tv": "actu",
    "bmed_bot": "bmed",
    "bmed-bot": "bmed",
    "bot-bmed": "bmed",
    "bot_bmed": "bmed",
    "bmed-pronostics": "bmed",
    "nails_by_pam": "nailsbypam",
    "nails-by-pam": "nailsbypam",
    "nailsbypam-app": "nailsbypam",
    "crypto-bot": "crypto",
    "bot-crypto": "crypto",
}

BALANCE_KEYS = (
    "balance",
    "free_usdc",
    "available_balance",
    "usdc_balance",
    "free_balance",
    "withdrawable",
    "account_value",
    "equity",
    "usdc",
)


def extract_crypto_balance(payload: Any) -> float | None:
    if not isinstance(payload, dict):
        return None
    for k in BALANCE_KEYS:
        val = payload.get(k)
        if val is not None and val != "":
            try:
                return float(str(val).replace("$", "").replace("USDC", "").strip())
            except (TypeError, ValueError):
                pass
    for nested_key in ("details", "account", "wallet", "portfolio", "risk", "data"):
        nested = payload.get(nested_key)
        if isinstance(nested, dict):
            found = extract_crypto_balance(nested)
            if found is not None:
                return found
    return None


# ─── Vue publique expurgée ──────────────────────────────────────────────────
# Sans authentification, seuls l'identité et le statut grossier d'un bot
# sont visibles : jamais les soldes, scans, payloads bruts, prédictions
# ou rapports détaillés.

_PUBLIC_STATE_FIELDS = ("key", "name", "role", "repo", "status", "active", "health")


def redact_bot_state(state: Any) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {}
    return {k: state.get(k) for k in _PUBLIC_STATE_FIELDS if k in state}


def redact_bots_state(bots_state: Any) -> dict[str, Any]:
    if not isinstance(bots_state, dict):
        return {}
    return {k: redact_bot_state(v) for k, v in bots_state.items()}


def redact_ws_message(message: dict) -> dict:
    """Version publique d'un message WebSocket (aucune donnée sensible)."""
    msg_type = message.get("type")
    if msg_type == "bots_sync":
        return {
            "type": "bots_sync",
            "catalog": message.get("catalog"),
            "bots_state": redact_bots_state(message.get("bots_state")),
            "redacted": True,
        }
    if msg_type == "brain_bot_control":
        return {"type": "brain_bot_control", "bot": message.get("bot"), "active": message.get("active")}
    if msg_type == "bot_command":
        return {"type": "bot_command", "bot": message.get("bot")}
    return {"type": msg_type or "update", "bot": message.get("bot")}


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self._authenticated: dict[int, bool] = {}
        self.last_scan: dict[str, Any] | None = None
        self.last_balance: float | None = None
        self.pending_commands: dict[str, list[dict[str, Any]]] = {}
        self.bots_catalog: list[dict[str, Any]] = [dict(b) for b in DEFAULT_BOTS_CATALOG]
        self.bots_state: dict[str, Any] = {
            b["key"]: {
                "key": b["key"],
                "name": b["name"],
                "role": b["role"],
                "repo": b["repo"],
                "status": b["status"],
                "active": b["active"],
                "health": "ok (en attente d'événement)",
                "resources_ok": None,
                "resources": {},
                "raw_payload": {},
                "history": [],
                "predictions": [],
                "articles": [],
                "audits": [],
                "_manual_inactive": False,
            }
            for b in self.bots_catalog
        }

    def _now_utc_str(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    def _resolve_key(self, bot_identifier: str) -> str:
        ident = (bot_identifier or "").strip().lower()
        if not ident:
            return ""
        if ident in BOT_ALIASES:
            return BOT_ALIASES[ident]
        for b in self.bots_catalog:
            if b["key"].lower() == ident or b["name"].lower() == ident:
                return b["key"]
        for k, v in self.bots_state.items():
            if k.lower() == ident or str(v.get("name", "")).lower() == ident:
                return k
        return ident

    async def enqueue_command(
        self,
        bot_identifier: str,
        command: str,
        params: dict[str, Any] | None = None,
        source: str = "user",
    ) -> dict[str, Any]:
        """File une commande satellite, persistée en base pour survivre aux redéploiements."""
        key = self._resolve_key(bot_identifier)
        cmd_item = {
            "id": str(uuid.uuid4())[:8],
            "bot": key,
            "command": command,
            "params": params or {},
            "source": source,
            "created_at": self._now_utc_str(),
        }
        try:
            db_id = await db.create_bot_command_db(key, command, cmd_item["params"], source)
            if db_id:
                cmd_item["db_id"] = db_id
        except Exception:
            pass
        queue = self.pending_commands.setdefault(key, [])
        queue.append(cmd_item)
        self.pending_commands[key] = queue[-20:]
        return cmd_item

    async def pop_commands(self, bot_identifier: str) -> list[dict[str, Any]]:
        """Livre les commandes en attente (mémoire + base) et les marque livrées."""
        key = self._resolve_key(bot_identifier)
        cmds = list(self.pending_commands.get(key, []))
        self.pending_commands[key] = []
        seen_db_ids = {c.get("db_id") for c in cmds if c.get("db_id")}
        try:
            for stored in await db.list_pending_commands_db(key):
                if stored.get("db_id") not in seen_db_ids:
                    stored = dict(stored)
                    stored.setdefault("id", str(stored.get("db_id")))
                    cmds.append(stored)
            await db.mark_commands_delivered_db([c["db_id"] for c in cmds if c.get("db_id")])
        except Exception:
            pass
        return cmds

    async def load_pending_commands(self) -> None:
        """Au démarrage : recharge en mémoire les commandes non livrées de la base."""
        try:
            stored_all = await db.list_pending_commands_db()
        except Exception:
            return
        for stored in stored_all:
            key = self._resolve_key(stored.get("bot", ""))
            item = dict(stored)
            item.setdefault("id", str(item.get("db_id")))
            queue = self.pending_commands.setdefault(key, [])
            if not any(c.get("db_id") == item.get("db_id") for c in queue):
                queue.append(item)
            self.pending_commands[key] = queue[-20:]

    def record_brain_audit(self, bot_identifier: str, verdict: str) -> dict[str, Any]:
        key = self._resolve_key(bot_identifier)
        state = self.bots_state.get(key)
        if not state:
            return {}
        audits = list(state.get("audits") or [])
        entry = {
            "timestamp": self._now_utc_str(),
            "verdict": verdict,
        }
        audits.insert(0, entry)
        state["audits"] = audits[:20]
        state["last_audit"] = verdict
        if verdict.upper().startswith("ALERTE"):
            state["health"] = verdict
        self.bots_state[key] = state
        return entry

    def _extract_resources(self, payload: dict[str, Any]) -> tuple[dict[str, Any], bool | None]:
        res_src = payload.get("resources") if isinstance(payload.get("resources"), dict) else {}
        merged: dict[str, Any] = dict(res_src)
        for field in (
            "cpu_percent", "cpu", "ram_percent", "ram",
            "memory_percent", "memory", "disk_percent", "disk",
        ):
            if field in payload and payload[field] is not None and field not in merged:
                merged[field] = payload[field]

        if "resources_ok" in payload and payload["resources_ok"] is not None:
            return merged, bool(payload["resources_ok"])
        if "has_enough_resources" in payload and payload["has_enough_resources"] is not None:
            return merged, bool(payload["has_enough_resources"])
        if "enough_resources" in res_src and res_src["enough_resources"] is not None:
            return merged, bool(res_src["enough_resources"])

        cpu = merged.get("cpu_percent", merged.get("cpu"))
        ram = merged.get(
            "ram_percent",
            merged.get("ram", merged.get("memory_percent", merged.get("memory"))),
        )
        disk = merged.get("disk_percent", merged.get("disk"))
        numeric_vals: list[float] = []
        for v in (cpu, ram, disk):
            if isinstance(v, (int, float)):
                numeric_vals.append(float(v))
            elif isinstance(v, str):
                cleaned = v.replace("%", "").strip()
                try:
                    numeric_vals.append(float(cleaned))
                except ValueError:
                    pass
        if numeric_vals:
            return merged, all(val < 90.0 for val in numeric_vals)
        return merged, None

    def _extract_health(self, payload: dict[str, Any], resources_ok: bool | None) -> str:
        for key in ("health", "health_status", "etat_sante", "state_label"):
            val = payload.get(key)
            if val:
                return str(val)

        if payload.get("ok") is False or payload.get("error"):
            return f"alerte ({payload.get('error') or 'erreur signalée'})"

        status_raw = str(payload.get("status") or "").strip().lower()
        if status_raw in {"en veille", "veille", "standby", "paused"}:
            return "en veille"
        if status_raw in {"inactif", "inactive", "idle", "en attente"}:
            return "inactif / en attente"
        if status_raw in {"arrêté", "arrete", "stopped", "offline", "hors ligne", "down"}:
            return "hors ligne / arrêté"
        if status_raw in {"error", "erreur", "failed", "alert", "alerte", "degraded"}:
            return f"alerte ({status_raw})"

        if resources_ok is False:
            return "ressources insuffisantes"
        return "ok (tout va bien)"

    def _extract_items_list(
        self, payload: dict[str, Any], candidate_keys: list[str]
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for k in candidate_keys:
            val = payload.get(k)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, dict):
                        collected.append(dict(item))
                    else:
                        collected.append({"title": str(item), "raw": item})
            elif isinstance(val, dict):
                collected.append(dict(val))

        if not collected:
            if any(k in payload for k in ("pronostic", "prediction", "pick", "cote", "match", "odds")):
                collected.append(dict(payload))
            elif any(k in payload for k in (
                "article", "titre", "title", "wordpress_url", "post_url", "slug", "content",
            )):
                collected.append(dict(payload))
        return collected

    def _sync_crypto_summary(self, key: str, payload: dict[str, Any]) -> None:
        if key != "crypto" or not isinstance(payload, dict):
            return
        bal = extract_crypto_balance(payload)
        if bal is not None:
            self.last_balance = bal

        base_scan = dict(self.last_scan) if isinstance(self.last_scan, dict) else {}
        base_scan.update(payload)
        if self.last_balance is not None and extract_crypto_balance(base_scan) is None:
            base_scan["balance"] = self.last_balance
            base_scan["free_usdc"] = self.last_balance

        if payload.get("type") == "scan" or payload.get("pairs") or bal is not None or self.last_scan is not None:
            self.last_scan = base_scan

    def record_bot_event(self, bot_name: str, payload: dict[str, Any]):
        key = self._resolve_key(bot_name)
        current = self.bots_state.get(
            key,
            {
                "key": key,
                "name": bot_name,
                "role": "",
                "repo": "",
                "status": "en attente",
                "active": False,
                "resources": {},
                "raw_payload": {},
                "history": [],
                "predictions": [],
                "articles": [],
                "audits": [],
                "_manual_inactive": False,
            },
        )

        now_str = self._now_utc_str()
        clean_payload = dict(payload) if isinstance(payload, dict) else {"raw": payload}
        clean_payload.setdefault("_received_at", now_str)

        if key == "crypto":
            bal = extract_crypto_balance(clean_payload)
            if bal is not None:
                clean_payload.setdefault("balance", bal)
                clean_payload.setdefault("free_usdc", bal)
                self.last_balance = bal
            elif self.last_balance is not None:
                clean_payload.setdefault("balance", self.last_balance)
                clean_payload.setdefault("free_usdc", self.last_balance)

        resources, resources_ok = self._extract_resources(clean_payload)
        health = self._extract_health(clean_payload, resources_ok)

        light_entry = {
            k: v
            for k, v in clean_payload.items()
            if k not in {"predictions", "pronostics", "articles", "posts"}
        }
        history = list(current.get("history") or [])
        history.insert(0, light_entry)
        current["history"] = history[:25]

        predictions = list(current.get("predictions") or [])
        new_preds = self._extract_items_list(
            clean_payload, ["predictions", "pronostics", "picks", "bets"]
        )
        if new_preds:
            for p in reversed(new_preds):
                p.setdefault("timestamp", now_str)
                predictions.insert(0, p)
            current["predictions"] = predictions[:30]

        articles = list(current.get("articles") or [])
        new_arts = self._extract_items_list(
            clean_payload, ["articles", "posts", "drafts", "published_articles"]
        )
        if new_arts:
            for a in reversed(new_arts):
                a.setdefault("id", str(uuid.uuid4())[:8])
                a.setdefault("timestamp", now_str)
                articles.insert(0, a)
            current["articles"] = articles[:30]

        merged_res = dict(current.get("resources") or {})
        merged_res.update(resources)

        resolved_status = str(clean_payload.get("status") or current.get("status") or "ok")

        manual_inactive = bool(current.get("_manual_inactive", False))
        if manual_inactive:
            is_active = False
        elif resolved_status.strip().lower() in INACTIVE_STATUSES:
            is_active = False
        elif "active" in clean_payload and clean_payload["active"] is not None:
            is_active = bool(clean_payload["active"])
        else:
            is_active = True

        merged_raw = dict(current.get("raw_payload") or {})
        merged_raw.update(light_entry)

        current.update(
            {
                "active": is_active,
                "status": resolved_status,
                "health": health,
                "resources_ok": (
                    resources_ok if resources_ok is not None else current.get("resources_ok")
                ),
                "resources": merged_res,
                "raw_payload": merged_raw,
                "last_seen": now_str,
                "last_payload": merged_raw,
            }
        )
        if key == "crypto" and self.last_balance is not None:
            current["balance"] = self.last_balance
            current["free_usdc"] = self.last_balance

        self.bots_state[key] = current
        self._sync_crypto_summary(key, clean_payload)

    def hydrate_from_history(self, grouped_events: dict[str, list[dict[str, Any]]]):
        if not grouped_events:
            return
        for key, events in grouped_events.items():
            for ev in reversed(events):
                self.record_bot_event(key, ev)

    def set_bot_control(self, bot_identifier: str, active: bool) -> dict[str, Any]:
        key = self._resolve_key(bot_identifier)
        state = self.bots_state.get(
            key,
            {
                "key": key,
                "name": bot_identifier,
                "status": "en attente",
                "resources": {},
                "raw_payload": {},
                "history": [],
                "predictions": [],
                "articles": [],
                "audits": [],
                "_manual_inactive": False,
            },
        )
        state["active"] = bool(active)
        state["_manual_inactive"] = not bool(active)
        state["status"] = "géré" if active else "en veille"
        if active:
            if state.get("health") == "en veille":
                state["health"] = "ok (en attente de télémétrie)"
        else:
            state["health"] = "en veille"
        state["updated_at"] = self._now_utc_str()
        self.bots_state[key] = state
        return {"key": key, **state}

    async def connect(self, websocket: WebSocket, authenticated: bool = False):
        await websocket.accept()
        if websocket not in self.active_connections:
            self.active_connections.append(websocket)
        self._authenticated[id(websocket)] = bool(authenticated)
        try:
            if authenticated:
                await websocket.send_json(
                    {
                        "type": "bots_sync",
                        "catalog": self.bots_catalog,
                        "bots_state": self.bots_state,
                        "last_balance": self.last_balance,
                        "last_scan": self.last_scan,
                    }
                )
            else:
                await websocket.send_json(
                    {
                        "type": "bots_sync",
                        "catalog": self.bots_catalog,
                        "bots_state": redact_bots_state(self.bots_state),
                        "redacted": True,
                    }
                )
        except Exception:
            pass
        if not authenticated:
            return
        if self.last_scan is not None:
            try:
                scan_msg = dict(self.last_scan)
                if self.last_balance is not None and extract_crypto_balance(scan_msg) is None:
                    scan_msg["balance"] = self.last_balance
                    scan_msg["free_usdc"] = self.last_balance
                await websocket.send_json(scan_msg)
            except Exception:
                pass
        elif self.last_balance is not None:
            try:
                await websocket.send_json({
                    "type": "balance",
                    "bot": "crypto",
                    "balance": self.last_balance,
                    "free_usdc": self.last_balance,
                })
            except Exception:
                pass

    def disconnect(self, websocket: WebSocket):
        self._authenticated.pop(id(websocket), None)
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        if not self.active_connections:
            return
        targets = list(self.active_connections)
        public_message = redact_ws_message(message)

        async def _send_one(ws: WebSocket) -> WebSocket | None:
            try:
                payload = message if self._authenticated.get(id(ws)) else public_message
                await ws.send_json(payload)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send_one(ws) for ws in targets), return_exceptions=False)
        for dead in results:
            if dead is not None:
                self.disconnect(dead)


manager = ConnectionManager()
