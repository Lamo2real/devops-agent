"""Check the Cognito access token sent with every API call.

The token's claims are checked locally (issuer = our user pool, client = our
app client, token_use = access, not expired), then Cognito itself confirms the
token with GetUser, which also rejects revoked tokens and forged signatures.
Confirmed tokens are cached for a few minutes per container.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from typing import Any, Callable

CACHE_SECONDS = 300
_CACHE: dict[str, tuple[float, str]] = {}


class Unauthorized(Exception):
    pass


def _claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError) as exc:
        raise Unauthorized("malformed token") from exc


def verify(authorization: str | None, get_user: Callable[[str], dict[str, Any]], now: float | None = None) -> str:
    """Return the signed-in user's e-mail (or user name), else raise Unauthorized."""
    if not authorization or not authorization.startswith("Bearer "):
        raise Unauthorized("missing token")
    token = authorization[len("Bearer "):].strip()
    now = time.time() if now is None else now

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", "")
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{os.environ['USER_POOL_ID']}"
    claims = _claims(token)
    if claims.get("iss") != issuer:
        raise Unauthorized("wrong issuer")
    if claims.get("client_id") != os.environ["USER_POOL_CLIENT_ID"]:
        raise Unauthorized("wrong client")
    if claims.get("token_use") != "access":
        raise Unauthorized("not an access token")
    expires = float(claims.get("exp", 0))
    if expires <= now:
        raise Unauthorized("expired")

    key = hashlib.sha256(token.encode()).hexdigest()
    hit = _CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]

    try:
        user = get_user(token)
    except Exception as exc:  # NotAuthorizedException, revoked, network
        raise Unauthorized("token rejected by Cognito") from exc
    attrs = {a["Name"]: a["Value"] for a in user.get("UserAttributes", [])}
    who = attrs.get("email") or user.get("Username", "operator")

    if len(_CACHE) > 500:
        _CACHE.clear()
    _CACHE[key] = (min(now + CACHE_SECONDS, expires), who)
    return who
