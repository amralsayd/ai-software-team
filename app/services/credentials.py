"""Encryption at rest for repository access tokens, and Git auth without leaking them.

Tokens are encrypted with Fernet (AES-128-CBC + HMAC) using CREDENTIALS_ENCRYPTION_KEY.
They are passed to git through GIT_CONFIG_* environment variables as an HTTP
Authorization header, so they never appear in the clone URL, process arguments,
or the workspace's .git/config.
"""
import base64

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app.core.config import settings

# Username that each host expects alongside a personal/project access token.
TOKEN_USERNAMES = {"github.com": "x-access-token", "gitlab.com": "oauth2", "bitbucket.org": "x-token-auth"}


def validate_encryption_key() -> None:
    if settings.credentials_encryption_key:
        try:
            Fernet(settings.credentials_encryption_key.encode())
        except (ValueError, TypeError) as exc:
            raise RuntimeError("CREDENTIALS_ENCRYPTION_KEY is not a valid Fernet key") from exc


def _fernet() -> Fernet:
    if not settings.credentials_encryption_key:
        raise HTTPException(status_code=503,
                            detail="Repository credentials are disabled: set CREDENTIALS_ENCRYPTION_KEY")
    return Fernet(settings.credentials_encryption_key.encode())


def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def decrypt_token(encrypted: str) -> str:
    try:
        return _fernet().decrypt(encrypted.encode()).decode()
    except InvalidToken as exc:
        raise HTTPException(status_code=500,
                            detail="Stored credential cannot be decrypted; was CREDENTIALS_ENCRYPTION_KEY changed?") from exc


def git_auth_env(host: str, token: str) -> dict[str, str]:
    basic = base64.b64encode(f"{TOKEN_USERNAMES[host]}:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.https://{host}/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }
