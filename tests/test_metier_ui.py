"""Tests PR C : vues métier BMED/ActuTV09 + alerte limites crypto."""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
    encoding="utf-8"
)


def test_carte_metier_presente():
    assert 'id="planet-metier-box"' in HTML
    assert "renderPlanetMetier" in HTML


def test_bmed_mesure():
    assert "MESURE DES PRONOSTICS" in HTML
    assert "Shadow tennis" in HTML
    assert "metrics" in HTML


def test_actu_quotas():
    assert "PUBLICATIONS DU JOUR" in HTML
    assert "quotas" in HTML
    assert "Faits divers" in HTML


def test_alerte_limites_crypto():
    assert "limites du jour atteintes" in HTML
    assert "consecutive_losses" in HTML
