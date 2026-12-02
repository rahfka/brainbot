import base64
import hashlib
import os
from typing import Optional

import bcrypt
from cryptography.fernet import Fernet
from itsdangerous import URLSafeTimedSerializer

_fernet: Optional[Fernet] = None
_serializer: Optional[URLSafeTimedSerializer] = None


def init_fernet() -> None:
    global _fernet
    secret = os.environ["APP_SECRET"].encode()
    key = base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    _fernet = Fernet(key)


def init_serializer() -> None:
    global _serializer
    _serializer = URLSafeTimedSerializer(os.environ["APP_SECRET"])


def _require_fernet() -> Fernet:
    if _fernet is None:
        raise RuntimeError("Fernet non initialisé : appelle init_fernet() au démarrage.")
    return _fernet


def _require_serializer() -> URLSafeTimedSerializer:
    if _serializer is None:
        raise RuntimeError("Serializer non initialisé : appelle init_serializer() au démarrage.")
    return _serializer


def encrypt(plain: str) -> str:
    return _require_fernet().encrypt(plain.encode()).decode()


def decrypt(cipher: str) -> str:
    return _require_fernet().decrypt(cipher.encode()).decode()


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def create_session() -> str:
    return _require_serializer().dumps({"auth": True})


def verify_session(token: str) -> None:
    _require_serializer().loads(token, max_age=60 * 60 * 24 * 30)
