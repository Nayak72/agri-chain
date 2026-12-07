from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
import uuid
from jose import jwt, JWTError
from passlib.context import CryptContext
from app.core.config import get_settings

settings = get_settings()

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

BCRYPT_MAX_BYTES = 72


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not isinstance(plain_password, str) or not isinstance(hashed_password, str) or not plain_password or not hashed_password:
        return False
    if len(plain_password.encode("utf-8")) > BCRYPT_MAX_BYTES:
        return False
    try:
        return pwd_context.verify(plain_password, hashed_password)
    except ValueError:
        return False


def get_password_hash(password: str) -> str:
    if not isinstance(password, str) or not password or not password.strip():
        raise ValueError("Password cannot be blank")
    if len(password.encode("utf-8")) > BCRYPT_MAX_BYTES:
        raise ValueError("Password must not exceed 72 UTF-8 bytes")
    return pwd_context.hash(password)


def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    now = datetime.now(timezone.utc)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.jwt_access_token_expire_minutes)
    tv = to_encode.get("tv", 0)
    to_encode.update({
        "exp": expire,
        "iat": now,
        "jti": to_encode.get("jti") or uuid.uuid4().hex,
        "tv": int(tv) if isinstance(tv, int) and not isinstance(tv, bool) else 0,
        "type": "access",
    })
    encoded_jwt = jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return encoded_jwt


def decode_token(token: str) -> Optional[Dict[str, Any]]:
    if not isinstance(token, str) or not token.strip():
        return None
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require_exp": True, "require_sub": True},
        )
        return payload
    except JWTError:
        return None


def create_token_pair(user_id: str, email: str, role: str, *, token_version: int = 0) -> Dict[str, str]:
    return {
        "access_token": create_access_token({
            "sub": user_id,
            "email": email,
            "role": role,
            "tv": int(token_version) if isinstance(token_version, int) and not isinstance(token_version, bool) else 0,
        }),
        "token_type": "bearer",
    }
