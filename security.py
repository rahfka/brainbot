import os
import base64
import hashlib
import bcrypt
from cryptography.fernet import Fernet
from itsdangerous import URLSafeTimedSerializer

_fernet = None
_serializer = None


def init_fernet():
    global _fernet
    secret = os.environ["APP_SECRET"].encode()
    key = base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    _fernet = Fernet(key)


def init_serializer():
    global _serializer
    _serializer = URLSafeTimedSerializer(os.environ["APP_SECRET"])


def encrypt(plain: str) -> str:
    return _fernet.encrypt(plain.encode()).decode()


def decrypt(cipher: str) -> str:
    return _fernet.decrypt(cipher.encode()).decode()


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def create_session() -> str:
    return _serializer.dumps({"auth": True})


def verify_session(token: str) -> None:
    _serializer.loads(token, max_age=60 * 60 * 24 * 30)
