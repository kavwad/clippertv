"""Verify Cloudflare Access identity tokens.

Cloudflare Access sits in front of the public hostname and handles sign-in
(one-time email code, Google, ...). Every request it lets through carries a
signed JWT in the ``Cf-Access-Jwt-Assertion`` header (and the
``CF_Authorization`` cookie). The app trusts the email in that token only after
checking its signature against the team's public keys and its audience tag, so
requests that reach the ``*.modal.run`` origin directly are not authenticated.
"""

from __future__ import annotations

import jwt

from clippertv import logs

HEADER_NAME = "cf-access-jwt-assertion"
COOKIE_NAME = "CF_Authorization"


class AccessVerifier:
    """Check a Cloudflare Access JWT and return the signed-in email."""

    def __init__(self, team_domain: str, audience: str) -> None:
        team_domain = team_domain.removeprefix("https://").rstrip("/")
        self.issuer = f"https://{team_domain}"
        self.audience = audience
        # PyJWKClient caches the signing keys, so only the first request (and a
        # key rotation) pays for the fetch.
        self._jwks = jwt.PyJWKClient(
            f"{self.issuer}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600
        )

    def prepare(self) -> None:
        """Fetch the signing keys now, so the first visitor doesn't wait for them."""
        for key in self._jwks.get_signing_keys():
            if key.key_id:
                self._jwks.get_signing_key(key.key_id)

    def email_from_token(self, token: str) -> str | None:
        """Return the token's email if it is valid for this app, else None."""
        try:
            key = self._jwks.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
            )
        except jwt.PyJWTError as e:
            logs.annotate(auth={"rejected": f"{type(e).__name__}: {e}"})
            return None
        email = claims.get("email")
        return email.strip().lower() if isinstance(email, str) and email else None
