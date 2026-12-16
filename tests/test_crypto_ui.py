"""Tests PR B : vue crypto v2 (position, limites, journal en R)."""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
    encoding="utf-8"
)


def test_blocs_v2_presents():
    assert 'id="crypto-position-box"' in HTML
    assert 'id="crypto-limits-box"' in HTML
    assert 'id="crypto-journal-box"' in HTML
    assert "renderCryptoV2" in HTML


def test_donnees_reelles_du_bot():
    # Champs réellement émis par mon-bot-crypto dans ses rapports de scan.
    assert "daily_state" in HTML
    assert "trade_journal_recent" in HTML
    assert "active_position_meta" in HTML
    assert "daily_start_equity" in HTML


def test_anciens_libelles_retires():
    assert "HTF + ADX" not in HTML
    assert "1D · 4H · 15m" in HTML
    assert 'id="risk-pos">0/2' not in HTML
    assert "Risque / trade" in HTML
