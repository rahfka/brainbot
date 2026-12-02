import os
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException

import db
from bots.registry import manager

router = APIRouter()
ORCHESTRATOR_SECRET = os.getenv("ORCHESTRATOR_SECRET", "").strip()


def _verify_crypto_secret(
    authorization: Optional[str] = Header(default=None),
    x_orchestrator_secret: Optional[str] = Header(default=None),
) -> None:
    if not ORCHESTRATOR_SECRET:
        return
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    elif x_orchestrator_secret:
        token = x_orchestrator_secret.strip()
    if token != ORCHESTRATOR_SECRET:
        raise HTTPException(status_code=401, detail="Secret orchestrateur invalide")


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _extract_balance(data: dict) -> Optional[float]:
    bal = data.get("balance")
    if bal is None:
        return None
    try:
        return float(bal)
    except (TypeError, ValueError):
        return None


async def _persist_and_broadcast(data: dict, event_type: str) -> None:
    payload = dict(data)
    payload.setdefault("time", _now_utc_str())
    payload["type"] = event_type

    bal = _extract_balance(payload)
    if bal is not None:
        manager.last_balance = bal

    if event_type == "scan" or payload.get("pairs"):
        manager.last_scan = payload

    manager.record_bot_event("crypto", payload)
    await db.record_bot_event_db("crypto", payload)

    summary = str(
        payload.get("summary")
        or payload.get("message")
        or (f"Scan ({len(payload.get('pairs', []))} paires)" if payload.get("pairs") else f"Événement {event_type}")
    )
    status = str(payload.get("status") or ("ERROR" if payload.get("error") else "OK")).upper()
    err = payload.get("error") or payload.get("last_error")

    await db.upsert_heartbeat_db(
        "crypto",
        status=status,
        summary=summary[:300],
        metrics=payload,
        last_error=str(err) if err else None,
    )

    await manager.broadcast({
        "type": "bot_event",
        "bot": "crypto",
        "data": payload,
        "bot_state": manager.bots_state.get("crypto", {}),
        "bots_state": manager.bots_state,
    })
    await manager.broadcast(payload)


@router.post("/scan")
async def crypto_scan(data: dict, _=Depends(_verify_crypto_secret)):
    await _persist_and_broadcast(data, "scan")
    return {"status": "ok", "clients": len(manager.active_connections)}


@router.post("/webhook")
async def crypto_webhook(data: dict, _=Depends(_verify_crypto_secret)):
    event_type = str(data.get("type") or ("scan" if data.get("pairs") else "webhook"))
    await _persist_and_broadcast(data, event_type)
    return {"status": "received", "clients": len(manager.active_connections)}
