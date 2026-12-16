"""Tests PR D : vues métier nailsbypam, Assistant-Perso, Amigo."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
REGISTRY = (ROOT / "bots" / "registry.py").read_text(encoding="utf-8")
DB = (ROOT / "db.py").read_text(encoding="utf-8")


def test_amigo_au_catalogue():
    assert '"key": "amigo"' in REGISTRY
    assert '"bot-amigo": "amigo"' in REGISTRY
    known_line = next(l for l in DB.splitlines() if l.startswith("KNOWN_BOTS"))
    assert '"amigo"' in known_line


def test_vues_metier():
    assert "RENDEZ-VOUS" in HTML
    assert "SESSIONS DE DEVOIRS" in HTML
    assert "MESURE DES TIRAGES" in HTML
    assert "fetchAmigoSummary" in HTML
    assert "summary.json" in HTML


def test_pas_de_contenu_devoirs():
    # La vue Assistant ne montre que des compteurs, jamais de contenu.
    assert "Sessions (24 h)" in HTML
    assert "Fournisseurs utilisés" in HTML
