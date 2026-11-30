"""Security helpers: encryption, passwords, verification codes, CSRF, rate limits.

Demo stand-ins for production services:
  FieldCipher (key in a local file) -> AWS KMS + AWS Encryption SDK
  RateLimiter (in memory)           -> AWS WAF rate-based rules
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from cryptography.fernet import Fernet
from werkzeug.security import check_password_hash, generate_password_hash


# ---------------------------------------------------------------- keys

def _load_or_create(path: Path, factory) -> bytes:
    path = Path(path)
    if path.exists():
        return path.read_bytes().strip()
    value = factory()
    path.write_bytes(value)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


def load_or_create_secret(path: Path) -> bytes:
    return _load_or_create(path, lambda: secrets.token_hex(32).encode())


def load_or_create_fernet_key(path: Path) -> bytes:
    return _load_or_create(path, Fernet.generate_key)


class FieldCipher:
    """Encrypts SSN/EIN values and signed PDFs before they are stored."""

    def __init__(self, key: bytes):
        self._f = Fernet(key)

    def encrypt(self, value: str) -> str:
        return self._f.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self._f.decrypt(token.encode()).decode()

    def encrypt_bytes(self, data: bytes) -> bytes:
        return self._f.encrypt(data)

    def decrypt_bytes(self, data: bytes) -> bytes:
        return self._f.decrypt(data)


# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    return generate_password_hash(password)  # scrypt with a random salt


def password_ok(stored_hash: str | None, password: str) -> bool:
    if not stored_hash:
        # Same amount of work as a real check, so timing doesn't reveal unknown users.
        check_password_hash(_DUMMY_HASH, password)
        return False
    return check_password_hash(stored_hash, password)


_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


def password_problems(password: str, confirm: str, user_id: str, min_length: int) -> str | None:
    if len(password) < min_length:
        return f"Use at least {min_length} characters."
    if password != confirm:
        return "The two passwords don't match."
    if user_id and user_id.lower() in password.lower():
        return "Don't include your User ID in your password."
    if len(set(password)) < 5:
        return "Choose a less predictable password."
    return None


# ---------------------------------------------------------------- verification codes

def new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_code(secret_key: bytes, scope: str, code: str) -> str:
    """Keyed hash bound to its purpose and person, so a leaked row is useless."""
    return hmac.new(secret_key, f"{scope}:{code}".encode(), hashlib.sha256).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a or "", b or "")


# ---------------------------------------------------------------- CSRF

def csrf_token(session) -> str:
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def csrf_ok(session, submitted: str | None) -> bool:
    expected = session.get("_csrf")
    return bool(expected) and same(expected, submitted or "")


# ---------------------------------------------------------------- rate limiting

class RateLimiter:
    def __init__(self):
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window_seconds:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    def reset(self):
        with self._lock:
            self._hits.clear()


# ---------------------------------------------------------------- display

def mask_email(email: str) -> str:
    name, _, domain = (email or "").partition("@")
    shown = name[:1] + "*" * max(len(name) - 2, 1) + (name[-1:] if len(name) > 2 else "")
    return f"{shown}@{domain}"


def mask_tin(tin_type: str | None, last4: str | None) -> str:
    if not last4:
        return "—"
    return f"***-**-{last4}" if tin_type == "ssn" else f"**-***{last4}"
