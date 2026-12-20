import asyncio
import hmac
import os
import time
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


# Cadence d'écriture en base des scans crypto. Le bot scanne toutes les
# ~30 s : persister chaque scan coûtait ~8 600 écritures/jour (insert +
# purge + heartbeat avec le payload complet), contribution directe au
# quota Supabase épuisé le 2026-12-18. L'affichage temps réel (état
# mémoire + WebSocket) garde la cadence de 30 s ; seule l'écriture en
# base passe à 5 minutes, sauf alerte, erreur ou événement non-scan
# (trades, journal), toujours persistés immédiatement.
PERSIST_SCAN_EVERY_SEC = 300.0
_last_scan_persist_ts: float = 0.0
_last_heartbeat_persist_ts: float = 0.0


def _should_persist_scan(event_type: str, payload: dict, now_ts: float, last_ts: float) -> bool:
    if event_type != "scan":
        return True
    if _should_audit_crypto_event(payload):
        return True
    return (now_ts - last_ts) >= PERSIST_SCAN_EVERY_SEC


def _should_persist_heartbeat(status: str, payload: dict, now_ts: float, last_ts: float) -> bool:
    if status != "OK" or payload.get("error") or payload.get("last_error"):
        return True
    return (now_ts - last_ts) >= PERSIST_SCAN_EVERY_SEC


# Diffusion websocket des scans : chaque scan (30 s) partait en double
# (bot_event + payload) vers chaque client connecté — 258 MB de
# websocket en ~32 h mesurés le 20/12/2026, sur un quota gratuit de
# 5 GB/mois. On diffuse au plus un scan par minute, sauf changement
# significatif (position, journal, solde, erreur) diffusé aussitôt.
SCAN_BROADCAST_MIN_INTERVAL_SEC = 60.0
_last_scan_broadcast_ts = 0.0
_last_scan_signature: tuple | None = None


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _scan_signature(payload: dict) -> tuple:
    # Signature bâtie sur les champs réels du payload de scan de
    # mon-bot-crypto (bot.py) : le journal récent y est plafonné à
    # 10 entrées (sa longueur ne change donc plus après 10 trades),
    # la position ouverte y est portée par positions_open et par
    # daily_state.active_position_meta (dict par symbole), pas par
    # un champ top-level. On signe donc la dernière entrée du
    # journal, les compteurs du jour et les stops des positions.
    journal = payload.get("trade_journal_recent") or payload.get("trade_journal") or []
    last_entry = journal[-1] if isinstance(journal, list) and journal else {}
    if not isinstance(last_entry, dict):
        last_entry = {}
    daily_state = payload.get("daily_state") if isinstance(payload.get("daily_state"), dict) else {}
    meta = payload.get("active_position_meta") or daily_state.get("active_position_meta") or {}
    stops = []
    if isinstance(meta, dict) and meta:
        items = [(str(meta.get("symbol") or "?"), meta)] if "symbol" in meta else sorted(meta.items())
        for symbol, m in items:
            if isinstance(m, dict):
                sl = m.get("last_synced_sl") or m.get("sl_price") or m.get("initial_sl_price")
                stops.append((str(symbol), round(_num(sl), 2)))
    return (
        (
            last_entry.get("ts"),
            str(last_entry.get("symbol") or ""),
            last_entry.get("exit_price"),
            round(_num(last_entry.get("net_usdc")), 4),
        ),
        int(_num(payload.get("positions_open"))),
        tuple(stops),
        int(_num(payload.get("daily_trades", payload.get("trades")))),
        int(_num(payload.get("daily_losses", payload.get("losses")))),
        round(_num(payload.get("pnl_day", payload.get("daily_pnl"))), 2),
        round(_num(payload.get("balance") or payload.get("free_usdc")), 2),
        str(payload.get("status") or "OK").upper(),
        bool(payload.get("error") or payload.get("last_error")),
    )


def _should_broadcast_scan(payload: dict, now_ts: float) -> bool:
    global _last_scan_broadcast_ts, _last_scan_signature
    signature = _scan_signature(payload)
    if signature != _last_scan_signature:
        _last_scan_signature = signature
        _last_scan_broadcast_ts = now_ts
        return True
    if (now_ts - _last_scan_broadcast_ts) >= SCAN_BROADCAST_MIN_INTERVAL_SEC:
        _last_scan_broadcast_ts = now_ts
        return True
    return False


async def _persist_and_broadcast(data: dict, event_type: str) -> None:
    global _last_scan_persist_ts, _last_heartbeat_persist_ts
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
    now_ts = time.time()
    if _should_persist_scan(event_type, payload, now_ts, _last_scan_persist_ts):
        _last_scan_persist_ts = now_ts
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

    if _should_persist_heartbeat(status, payload, now_ts, _last_heartbeat_persist_ts):
        _last_heartbeat_persist_ts = now_ts
        await db.upsert_heartbeat_db(
            "crypto",
            status=status,
            summary=summary[:300],
            metrics=payload,
            last_error=str(err) if err else None,
        )

    if _should_audit_crypto_event(payload):
        asyncio.create_task(llm_manager.analyze_bot_event_autonomously("crypto", payload))

    # Scans : diffusion plafonnée (voir _should_broadcast_scan) et
    # sans bots_state complet — l'état des autres bots ne change pas
    # à chaque scan crypto. Les événements non-scan partent toujours.
    if event_type == "scan" and not _should_broadcast_scan(payload, now_ts):
        return
    await manager.broadcast({
        "type": "bot_event",
        "bot": "crypto",
        "data": payload,
        "bot_state": manager.bots_state.get("crypto", {}),
        **({} if event_type == "scan" else {"bots_state": manager.bots_state}),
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
