"""Checks that a webhook POST really came from Meta."""

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def is_valid_signature(body: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Check Meta's X-Hub-Signature-256 header, an HMAC SHA256 of the raw body keyed with the app secret."""
    if not app_secret or not signature_header or not signature_header.startswith(SIGNATURE_PREFIX):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    received = signature_header.removeprefix(SIGNATURE_PREFIX)
    return hmac.compare_digest(expected.encode(), received.encode())
