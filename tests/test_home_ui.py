"""Tests PR A : accueil brainbot v2 (alertes + chiffres clés, sans décor)."""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
    encoding="utf-8"
)


def test_bloc_alertes_present():
    assert 'id="hud-alerts"' in HTML
    assert "ÉTAT DU SYSTÈME" in HTML


def test_decor_retire():
    assert 'id="hud-live-canvas"' not in HTML
    assert 'id="hud-terminal-feed"' not in HTML
    assert "SYSTEM TELEMETRY" not in HTML
    assert "TERMINAL FLUX" not in HTML


def test_chiffres_cles_et_dernier_signal():
    assert "botKeyFigure" in HTML
    assert "hud-bot-figure" in HTML
    assert "Dernier signal" in HTML
    assert "renderHudAlerts" in HTML


def test_cartes_bots_conservees():
    assert 'id="hud-bots-grid"' in HTML
    assert "openBotFromHud" in HTML
