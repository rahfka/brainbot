"""Identité PWA (20/12/2026) : l'app installée sur l'écran d'accueil
s'appelle Brainbot, avec le monogramme B — plus « Cerveau » ni le
crâne néon illisible en petit format.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")


def test_manifest_name_brainbot():
    assert MANIFEST["name"] == "Brainbot"
    assert MANIFEST["short_name"] == "Brainbot"


def test_manifest_icons_exist():
    for icon in MANIFEST["icons"]:
        path = ROOT / icon["src"].lstrip("/")
        assert path.exists() and path.stat().st_size > 0, icon["src"]


def test_apple_title_brainbot():
    assert '<meta name="apple-mobile-web-app-title" content="Brainbot">' in HTML
    assert 'content="Cerveau"' not in HTML


def test_icon_is_b_monogram():
    svg = (ROOT / "static" / "icon.svg").read_text(encoding="utf-8")
    assert "Monogramme B" in svg


def test_no_generated_ring_icon_shadowing_static_files():
    # Défaut du 20/12/2026 : une route générait un anneau cyan en code
    # et masquait les fichiers statiques — l'écran d'accueil montrait
    # un rond générique. Les icônes servies sont les fichiers du dépôt.
    main_py = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "_generate_icon_png" not in main_py
    assert '"/static/icon-512.png"' not in main_py
