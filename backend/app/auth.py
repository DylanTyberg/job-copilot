"""Cognito access-token verification and the owner/demo profile mapping."""
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import settings


class TokenError(Exception):
    pass


@dataclass(frozen=True)
class User:
    sub: str
    username: str
    groups: tuple[str, ...]
    profile_id: str


class TokenVerifier:
    """Verifies a Cognito access token. The JWKS client is injectable so tests can use their own key."""

    def __init__(self, issuer: str, client_id: str, jwks_client: Any):
        self._issuer = issuer
        self._client_id = client_id
        self._jwks = jwks_client

    def verify(self, token: str) -> dict:
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                issuer=self._issuer,
                options={"require": ["exp", "iss", "sub"], "verify_aud": False},
            )
        except jwt.PyJWTError as error:
            raise TokenError(str(error)) from error
        # Access tokens carry client_id instead of aud.
        if claims.get("token_use") != "access":
            raise TokenError("not an access token")
        if claims.get("client_id") != self._client_id:
            raise TokenError("token was issued to a different client")
        return claims


@lru_cache(maxsize=1)
def get_verifier() -> TokenVerifier:
    cfg = settings()
    jwks = jwt.PyJWKClient(f"{cfg.cognito_issuer}/.well-known/jwks.json", cache_keys=True)
    return TokenVerifier(cfg.cognito_issuer, cfg.cognito_client_id, jwks)


def profile_for_groups(groups: tuple[str, ...]) -> str | None:
    if "owner" in groups:
        return settings().default_profile
    if "demo" in groups:
        return "demo"
    return None


_bearer = HTTPBearer(auto_error=False)


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    verifier: TokenVerifier = Depends(get_verifier),
) -> User:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = verifier.verify(credentials.credentials)
    except TokenError as error:
        raise HTTPException(status_code=401, detail=f"Invalid token: {error}", headers={"WWW-Authenticate": "Bearer"})
    groups = tuple(claims.get("cognito:groups", []))
    profile_id = profile_for_groups(groups)
    if profile_id is None:
        raise HTTPException(status_code=403, detail="This account has no access to a profile")
    return User(
        sub=claims["sub"],
        username=str(claims.get("username", claims["sub"])),
        groups=groups,
        profile_id=profile_id,
    )
