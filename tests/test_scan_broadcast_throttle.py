"""Plafonnement de la diffusion websocket des scans crypto (20/12/2026).

Mesure Render du 20/12 : 269 MB de bande passante en ~32 h, dont
258 MB de websocket — chaque scan (30 s) partait en double vers
chaque client. Diffusion plafonnée à 1 scan/minute, sauf changement
significatif diffusé aussitôt.
"""
import bots.crypto as crypto


def _payload(**kw):
    base = {"balance": 34.88, "trade_journal_recent": [{"r_multiple": 1.0}], "status": "OK"}
    base.update(kw)
    return base


def setup_function():
    crypto._last_scan_broadcast_ts = 0.0
    crypto._last_scan_signature = None


def test_first_scan_broadcasts():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True


def test_unchanged_scan_within_minute_is_throttled():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    assert crypto._should_broadcast_scan(_payload(), 1030.0) is False
    assert crypto._should_broadcast_scan(_payload(), 1059.0) is False


def test_unchanged_scan_after_minute_broadcasts():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    assert crypto._should_broadcast_scan(_payload(), 1061.0) is True


def test_new_trade_broadcasts_immediately():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    grown = _payload(trade_journal_recent=[{"r_multiple": 1.0}, {"r_multiple": -1.0}])
    assert crypto._should_broadcast_scan(grown, 1010.0) is True


def test_position_change_broadcasts_immediately():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    opened = _payload(active_position_meta={"symbol": "BTC"})
    assert crypto._should_broadcast_scan(opened, 1005.0) is True


def test_error_broadcasts_immediately():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    assert crypto._should_broadcast_scan(_payload(error="boom"), 1005.0) is True
