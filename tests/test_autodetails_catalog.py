"""Tests structurels : autodetails enregistré partout où il doit l'être.

Lecture des fichiers sources (aucun import lourd) : le catalogue serveur,
KNOWN_BOTS, les alias et le catalogue initial de l'interface doivent
contenir autodetails, sinon la tuile n'apparaît pas ou les rapports du
bot sont rejetés.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_autodetails_dans_known_bots():
    assert '"autodetails"' in (ROOT / "db.py").read_text(encoding="utf-8")


def test_autodetails_dans_catalogue_serveur():
    src = (ROOT / "bots" / "registry.py").read_text(encoding="utf-8")
    assert '"key": "autodetails"' in src
    assert '"bot-autodetails": "autodetails"' in src


def test_autodetails_dans_catalogue_initial_interface():
    src = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "key: 'autodetails'" in src
    # Carte métier + chiffre clé branchés sur les quotas du bot.
    assert "botKey === 'autodetails'" in src
    assert "key === 'autodetails'" in src
