"""Plafonnement de la diffusion websocket des scans crypto (20/12/2026).

Mesure Render du 20/12 : 269 MB de bande passante en ~32 h, dont
258 MB de websocket — chaque scan (30 s) partait en double vers
chaque client. Diffusion plafonnée à 1 scan/minute, sauf changement
significatif diffusé aussitôt.
"""
import bots.crypto as crypto


def _payload(**kw):
    # Forme réelle du payload de scan de mon-bot-crypto (bot.py) :
    # journal récent plafonné à 10, position portée par
    # positions_open et daily_state.active_position_meta.
    base = {
        "balance": 34.88,
        "free_usdc": 34.88,
        "positions_open": 0,
        "daily_trades": 2,
        "daily_losses": 1,
        "pnl_day": 0.17,
        "trade_journal_recent": [
            {"ts": 1766200000, "symbol": "BTC", "exit_price": 46797.0, "net_usdc": 0.37, "r_multiple": 2.1}
        ],
        "daily_state": {"active_position_meta": {}},
        "status": "OK",
    }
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
    grown = _payload(
        trade_journal_recent=[
            {"ts": 1766200000, "symbol": "BTC", "exit_price": 46797.0, "net_usdc": 0.37},
            {"ts": 1766203600, "symbol": "BTC", "exit_price": 46900.0, "net_usdc": -0.2},
        ],
        daily_trades=3,
        daily_losses=2,
    )
    assert crypto._should_broadcast_scan(grown, 1010.0) is True


def test_capped_journal_new_close_broadcasts_immediately():
    # Cas réel : trade_journal_recent est plafonné à 10 entrées
    # côté bot ; après 10 trades sa longueur ne change plus. Une
    # clôture qui remplace la dernière entrée, à solde arrondi
    # identique, doit quand même diffuser aussitôt.
    capped = [
        {"ts": 1766100000 + i * 3600, "symbol": "BTC", "exit_price": 46000.0 + i, "net_usdc": 0.1}
        for i in range(10)
    ]
    assert crypto._should_broadcast_scan(_payload(trade_journal_recent=capped), 1000.0) is True
    rotated = capped[1:] + [
        {"ts": 1766207200, "symbol": "BTC", "exit_price": 47167.0, "net_usdc": -0.01}
    ]
    assert len(rotated) == len(capped)
    assert crypto._should_broadcast_scan(_payload(trade_journal_recent=rotated), 1010.0) is True


def test_position_change_broadcasts_immediately():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    opened = _payload(
        positions_open=1,
        daily_state={
            "active_position_meta": {
                "BTC": {"symbol": "BTC", "side": "short", "initial_sl_price": 47400.0}
            }
        },
    )
    assert crypto._should_broadcast_scan(opened, 1005.0) is True
    # Fermeture : retour à 0 position, même solde arrondi.
    assert crypto._should_broadcast_scan(_payload(), 1010.0) is True


def test_stop_move_broadcasts_immediately():
    opened = _payload(
        positions_open=1,
        daily_state={
            "active_position_meta": {"BTC": {"symbol": "BTC", "last_synced_sl": 47400.0}}
        },
    )
    assert crypto._should_broadcast_scan(opened, 1000.0) is True
    breakeven = _payload(
        positions_open=1,
        daily_state={
            "active_position_meta": {"BTC": {"symbol": "BTC", "last_synced_sl": 47167.0}}
        },
    )
    assert crypto._should_broadcast_scan(breakeven, 1010.0) is True


def test_error_broadcasts_immediately():
    assert crypto._should_broadcast_scan(_payload(), 1000.0) is True
    assert crypto._should_broadcast_scan(_payload(error="boom"), 1005.0) is True
