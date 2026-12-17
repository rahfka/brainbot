"""Régression : les imports de main.py doivent être valides.

Le 2026-12-17, un remplacement de sous-chaîne a transformé
« from bots.registry import manager, redact_bot_state, ... » en
« import github_dispatch, redact_bot_state, ... » : brainbot ne
démarrait plus et Render gardait l'ancien déploiement. Ce test
vérifie structurellement les lignes d'import critiques.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "main.py"


def _imports():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    plain, froms = {}, {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for a in node.names:
                plain[a.name] = True
        elif isinstance(node, ast.ImportFrom):
            froms.setdefault(node.module, set()).update(a.name for a in node.names)
    return plain, froms


def test_redact_importes_depuis_registry():
    _, froms = _imports()
    assert {"manager", "redact_bot_state", "redact_bots_state"} <= froms.get(
        "bots.registry", set()
    )


def test_github_dispatch_importe_seul():
    plain, _ = _imports()
    assert "github_dispatch" in plain
    assert "redact_bot_state" not in plain
    assert "redact_bots_state" not in plain
