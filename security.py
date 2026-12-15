import base64
import hashlib
import os
import secrets
import time
import warnings
from typing import Optional

import bcrypt
from cryptography.fernet import Fernet
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

_fernet: Optional[Fernet] = None
_serializer: Optional[URLSafeTimedSerializer] = None
_fallback_secret: Optional[str] = None

DELEGATION_SALT = "delegation"
DELEGATION_DEFAULT_TTL = 900  # 15 minutes
DELEGATION_MAX_TTL = 3600  # 1 heure


def _is_production_env() -> bool:
    """Production = base de données configurée ou plateforme Render détectée."""
    return bool(os.environ.get("DATABASE_URL", "").strip()) or bool(
        os.environ.get("RENDER", "").strip()
    )


def _get_app_secret() -> str:
    global _fallback_secret
    env_secret = os.environ.get("APP_SECRET", "").strip()
    if env_secret:
        return env_secret
    if _is_production_env():
        # Fail-closed : sans APP_SECRET stable, les clés chiffrées du coffre
        # deviendraient illisibles au prochain redémarrage. Mieux vaut refuser
        # de démarrer que perdre le coffre en silence.
        raise RuntimeError(
            "APP_SECRET est absent de l'environnement alors qu'une base de données "
            "est configurée : démarrage refusé pour protéger les clés chiffrées. "
            "Définis APP_SECRET (valeur longue et aléatoire) dans les variables "
            "d'environnement, puis redéploie."
        )
    if _fallback_secret is None:
        _fallback_secret = secrets.token_urlsafe(32)
        warnings.warn(
            "APP_SECRET est absent de l'environnement : un secret temporaire en mémoire a été généré. "
            "Définis APP_SECRET en production pour conserver les sessions et clés chiffrées entre redémarrages.",
            RuntimeWarning,
            stacklevel=2,
        )
    return _fallback_secret


def init_fernet() -> None:
    global _fernet
    secret = _get_app_secret().encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    _fernet = Fernet(key)


def init_serializer() -> None:
    global _serializer
    _serializer = URLSafeTimedSerializer(_get_app_secret())


def _require_fernet() -> Fernet:
    if _fernet is None:
        init_fernet()
    assert _fernet is not None
    return _fernet


def _require_serializer() -> URLSafeTimedSerializer:
    if _serializer is None:
        init_serializer()
    assert _serializer is not None
    return _serializer


def encrypt(plain: str) -> str:
    return _require_fernet().encrypt(plain.encode("utf-8")).decode("utf-8")


def decrypt(cipher: str) -> str:
    return _require_fernet().decrypt(cipher.encode("utf-8")).decode("utf-8")


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def create_session() -> str:
    return _require_serializer().dumps({"auth": True})


def verify_session(token: str) -> None:
    _require_serializer().loads(token, max_age=60 * 60 * 24 * 30)


# ---------- Délégation de clés API (jetons éphémères) ----------

def create_delegation_token(
    bot_key: str,
    provider: str,
    scope: str = "read",
    ttl_seconds: int = DELEGATION_DEFAULT_TTL,
) -> str:
    """
    Génère un jeton signé de courte durée donnant au satellite `bot_key`
    le droit d'utiliser `provider` pendant `ttl_seconds`.
    Le satellite ne voit pas la clé API réelle, uniquement ce jeton.
    """
    if ttl_seconds <= 0 or ttl_seconds > DELEGATION_MAX_TTL:
        raise ValueError(f"ttl_seconds doit être entre 1 et {DELEGATION_MAX_TTL} secondes")
    now = int(time.time())
    payload = {
        "kind": "delegation",
        "bot": bot_key.strip().lower(),
        "provider": provider.strip().lower(),
        "scope": scope,
        "iat": now,
        "exp": now + ttl_seconds,
    }
    return _require_serializer().dumps(payload, salt=DELEGATION_SALT)


def verify_delegation_token(token: str, max_age: int = DELEGATION_MAX_TTL) -> dict:
    """
    Vérifie et décode un jeton de délégation.
    Lève `ValueError` si le jeton est expiré, invalide ou malformé.
    """
    try:
        data = _require_serializer().loads(token, salt=DELEGATION_SALT, max_age=max_age)
    except SignatureExpired:
        raise ValueError("Jeton de délégation expiré")
    except BadSignature:
        raise ValueError("Jeton de délégation invalide")
    if not isinstance(data, dict) or data.get("kind") != "delegation":
        raise ValueError("Ce n'est pas un jeton de délégation")
    if not data.get("bot") or not data.get("provider"):
        raise ValueError("Jeton de délégation incomplet")
    exp = data.get("exp")
    if isinstance(exp, (int, float)) and int(time.time()) > int(exp):
        raise ValueError("Jeton de délégation expiré")
    return data
