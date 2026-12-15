import asyncio
import hmac
import os
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException

import db
import llm_manager
from bots.registry import extract_crypto_balance, manager

router = APIRouter()

ORCHESTRATOR_SECRET = (
    os.getenv("ORCHESTRATOR_SECRET", "").strip()
    or os.getenv("BRAIN_TOKEN", "").strip()
    or os.getenv("API_SECRET", "").strip()
)

_ALERT_KEYWORDS = ("error", "erreur", "stop", "sl", "tp", "long", "short", "alerte", "alert")


def _extract_token(
    authorization: Optional[str],
    x_orchestrator_secret: Optional[str],
    x_brain_token: Optional[str],
    x_api_key: Optional[str],
) -> str:
    # En-têtes uniquement : un secret en paramètre d'URL finit dans les logs.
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


def _verify_crypto_secret(
    authorization: Optional[str] = Header(default=None),
    x_orchestrator_secret: Optional[str] = Header(default=None),
    x_brain_token: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None),
) -> None:
    if not ORCHESTRATOR_SECRET:
        # Fail-closed : sans secret configuré, les endpoints sont fermés (503).
        raise HTTPException(
            status_code=503,
            detail="Secret orchestrateur non configuré (ORCHESTRATOR_SECRET / BRAIN_TOKEN / API_SECRET)",
        )
    provided = _extract_token(
        authorization,
        x_orchestrator_secret,
        x_brain_token,
        x_api_key,
    )
    if not provided or not hmac.compare_digest(provided, ORCHESTRATOR_SECRET):
        raise HTTPException(status_code=401, detail="Secret orchestrateur invalide")


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _extract_balance(data: dict) -> Optional[float]:
    return extract_crypto_balance(data)


def _should_audit_crypto_event(payload: dict) -> bool:
    if payload.get("error") or payload.get("last_error"):
        return True
    blob = " ".join(
        str(payload.get(k) or "")
        for k in ("status", "signal", "action", "message", "summary", "type")
    ).lower()
    return any(kw in blob for kw in _ALERT_KEYWORDS)


async def _persist_and_broadcast(data: dict, event_type: str) -> None:
    payload = dict(data)
    payload.setdefault("time", _now_utc_str())
    payload["type"] = event_type

    bal = _extract_balance(payload)
    if bal is not None:
        manager.last_balance = bal
        payload.setdefault("balance", bal)
        payload.setdefault("free_usdc", bal)
    elif manager.last_balance is not None:
        payload.setdefault("balance", manager.last_balance)
        payload.setdefault("free_usdc", manager.last_balance)

    manager.record_bot_event("crypto", payload)
    await db.record_bot_event_db("crypto", payload)

    if event_type == "scan" or payload.get("pairs"):
        merged_scan = dict(manager.last_scan) if isinstance(manager.last_scan, dict) else {}
        merged_scan.update(payload)
        if manager.last_balance is not None:
            merged_scan.setdefault("balance", manager.last_balance)
            merged_scan.setdefault("free_usdc", manager.last_balance)
        manager.last_scan = merged_scan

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

    if _should_audit_crypto_event(payload):
        asyncio.create_task(llm_manager.analyze_bot_event_autonomously("crypto", payload))

    await manager.broadcast({
        "type": "bot_event",
        "bot": "crypto",
        "data": payload,
        "bot_state": manager.bots_state.get("crypto", {}),
        "bots_state": manager.bots_state,
    })
    if event_type == "scan" or payload.get("pairs") or bal is not None:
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
