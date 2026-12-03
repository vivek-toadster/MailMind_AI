import base64, hashlib, hmac, json, os
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Header, HTTPException
from .config import settings
from ..database import get_db, User

_f = Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest()))

def seal(data: dict) -> str:
    return _f.encrypt(json.dumps(data).encode()).decode()

def unseal(token: str, ttl: int | None = None) -> dict:
    return json.loads(_f.decrypt(token.encode(), ttl=ttl))

def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    return salt.hex() + ":" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 300_000).hex()

def check_password(pw: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(pw, bytes.fromhex(stored.split(":")[0])), stored)

def current_user(authorization: str = Header(""), db=Depends(get_db)) -> User:
    try:
        data = unseal(authorization.removeprefix("Bearer "), ttl=7 * 86400)
        user = db.get(User, data["session"])
    except (InvalidToken, KeyError, ValueError):
        user = None
    if not user:
        raise HTTPException(401, "Please sign in again")
    return user
