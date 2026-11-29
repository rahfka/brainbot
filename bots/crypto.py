from datetime import datetime
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from bots.registry import manager

router = APIRouter()

@router.websocket("/ws/crypto")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)

@router.post("/scan")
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

@router.post("/webhook")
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
