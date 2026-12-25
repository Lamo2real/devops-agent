"""Check the Cognito access token sent with every API call.

1. Claims: issuer = our user pool, client = our app client, token_use =
   access, not expired.
2. Signature: RS256 against the user pool's published keys (JWKS), checked
   here, so a forged token is refused without calling any AWS API.
3. Revocation: Cognito GetUser confirms the token is still valid (signed out
   or revoked tokens fail). Confirmed tokens are cached for a few minutes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.request
from typing import Any, Callable

from botocore.exceptions import ClientError

CACHE_SECONDS = 300
JWKS_SECONDS = 3600
JWKS_RETRY_SECONDS = 60
# GetUser errors that mean the token or its user is no longer good (revoked, signed out, removed).
REJECTED = {"NotAuthorizedException", "UserNotFoundException", "UserNotConfirmedException", "PasswordResetRequiredException"}
# DER prefix of a SHA-256 DigestInfo (RFC 8017, EMSA-PKCS1-v1_5).
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

_CACHE: dict[str, tuple[float, str]] = {}
_JWKS: dict[str, Any] = {"keys": {}, "at": 0.0}
_LOCK = threading.Lock()


class Unauthorized(Exception):
    pass


def _b64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _segments(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    try:
        head, body, sig = token.split(".")
        header, claims = json.loads(_b64(head)), json.loads(_b64(body))
        signed, signature = f"{head}.{body}".encode(), _b64(sig)
    except (ValueError, TypeError) as exc:  # wrong part count, bad base64 or JSON
        raise Unauthorized("malformed token") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise Unauthorized("malformed token")
    return header, claims, signed, signature


def rsa_sha256_verify(n: int, e: int, signed: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (what Cognito's RS256 tokens use)."""
    size = (n.bit_length() + 7) // 8
    if len(signature) != size or size < 256:  # 2048-bit keys or larger
        return False
    decoded = pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big")
    digest = SHA256_PREFIX + hashlib.sha256(signed).digest()
    expected = b"\x00\x01" + b"\xff" * (size - 3 - len(digest)) + b"\x00" + digest
    return hmac.compare_digest(decoded, expected)


def fetch_jwks(issuer: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{issuer}/.well-known/jwks.json", timeout=5) as res:  # noqa: S310 (fixed https host)
        return json.loads(res.read())


def _public_key(issuer: str, kid: str, fetch: Callable[[str], dict[str, Any]], now: float) -> tuple[int, int] | None:
    with _LOCK:
        keys = _JWKS["keys"]
        stale = now - _JWKS["at"] > JWKS_SECONDS
        # Unknown kid: Cognito rotated keys. Refetch, but not more than once a minute.
        if stale or (kid not in keys and now - _JWKS["at"] > JWKS_RETRY_SECONDS):
            try:
                data = fetch(issuer)
                keys = {
                    k["kid"]: (int.from_bytes(_b64(k["n"]), "big"), int.from_bytes(_b64(k["e"]), "big"))
                    for k in data.get("keys", []) if k.get("kty") == "RSA"
                }
                _JWKS.update(keys=keys, at=now)
            except Exception:
                if kid not in keys:  # not the token's fault: the API answers 503, not 401
                    raise
        return keys.get(kid)


def jwks_signature_check(fetch: Callable[[str], dict[str, Any]] = fetch_jwks) -> Callable[[str, dict, bytes, bytes, float], bool]:
    def check(issuer: str, header: dict[str, Any], signed: bytes, signature: bytes, now: float) -> bool:
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            return False
        key = _public_key(issuer, header["kid"], fetch, now)
        return bool(key) and rsa_sha256_verify(key[0], key[1], signed, signature)
    return check


def subject(authorization: str | None) -> str:
    """The `sub` of a token that verify() accepted: the person for good, also when the address changes."""
    claims = _segments((authorization or "").removeprefix("Bearer ").strip())[1]
    who = claims.get("sub")
    if not isinstance(who, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,128}", who):
        raise Unauthorized("no subject")
    return who


def verify(
    authorization: str | None,
    get_user: Callable[[str], dict[str, Any]],
    check_signature: Callable[[str, dict, bytes, bytes, float], bool],
    now: float | None = None,
) -> str:
    """Return the signed-in operator (verified e-mail, else Cognito user name)."""
    if not authorization or not authorization.startswith("Bearer "):
        raise Unauthorized("missing token")
    token = authorization[len("Bearer "):].strip()
    if len(token) > 8192:  # Cognito's are about 1,000 characters; do not decode or hash whatever is sent
        raise Unauthorized("malformed token")
    now = time.time() if now is None else now

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", "")
    issuer = f"https://cognito-idp.{region}.amazonaws.com/{os.environ['USER_POOL_ID']}"
    header, claims, signed, signature = _segments(token)
    if claims.get("iss") != issuer:
        raise Unauthorized("wrong issuer")
    if claims.get("client_id") != os.environ["USER_POOL_CLIENT_ID"]:
        raise Unauthorized("wrong client")
    if claims.get("token_use") != "access":
        raise Unauthorized("not an access token")
    expires = claims.get("exp")
    if not isinstance(expires, (int, float)) or isinstance(expires, bool):
        raise Unauthorized("malformed token")
    if expires <= now:
        raise Unauthorized("expired")

    key = hashlib.sha256(token.encode()).hexdigest()
    hit = _CACHE.get(key)
    if hit and hit[0] > now:
        return hit[1]

    if not check_signature(issuer, header, signed, signature, now):
        raise Unauthorized("bad signature")
    try:
        user = get_user(token)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in REJECTED:  # throttling, an outage: the API answers 503
            raise
        raise Unauthorized("token rejected by Cognito") from exc
    attrs = {a["Name"]: a["Value"] for a in user.get("UserAttributes", [])}
    # The e-mail is only an identity once verified; otherwise use the immutable user name.
    who = attrs["email"] if attrs.get("email") and attrs.get("email_verified") == "true" else user.get("Username", "operator")

    if len(_CACHE) > 500:
        _CACHE.clear()
    _CACHE[key] = (min(now + CACHE_SECONDS, expires), who)
    return who
