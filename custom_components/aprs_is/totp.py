"""TOTP (RFC 6238) authentication of inbound APRS messages.

Pure stdlib TOTP plus ``TotpStore``, which keeps each enrolled base callsign's
secret, last accepted time step and failure/lockout state in a private
(mode 0600) Home Assistant Store, the same way HA's own login TOTP does.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import struct
import time
from typing import Any, NamedTuple
from urllib.parse import quote, urlencode

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    DEFAULT_TOTP_WINDOW,
    DOMAIN,
    TOTP_DIGITS,
    TOTP_FAILURE_WINDOW,
    TOTP_FUTURE_STEPS,
    TOTP_ISSUER,
    TOTP_LOCKOUT_DURATIONS,
    TOTP_MAX_FAILURES,
    TOTP_STATUS_INVALID,
    TOTP_STATUS_LOCKED_OUT,
    TOTP_STATUS_NOT_CONFIGURED,
    TOTP_STATUS_REPLAYED,
    TOTP_STATUS_VALID,
    TOTP_STEP,
    TOTP_STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)

_CODE_RE = re.compile(rf"^\d{{{TOTP_DIGITS}}}$")
_SAVE_DELAY = 1


def _now() -> float:
    """Wall-clock time; a separate function so tests can patch it."""
    return time.time()


# ---------------------------------------------------------------------------
# Pure TOTP helpers
# ---------------------------------------------------------------------------

def generate_secret() -> str:
    """Random 160-bit secret, base32 without padding (authenticator app format)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    secret = secret.strip().replace(" ", "").upper()
    return base64.b32decode(secret + "=" * (-len(secret) % 8))


def hotp(secret: str, counter: int, digits: int = TOTP_DIGITS) -> str:
    """RFC 4226 HOTP value for ``counter``."""
    digest = hmac.new(_decode_secret(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def time_step(now: float) -> int:
    return int(now // TOTP_STEP)


def past_steps(window_minutes: float) -> int:
    """Number of past time steps a window of ``window_minutes`` covers."""
    return max(0, int(window_minutes * 60 // TOTP_STEP))


def matching_step(
    secret: str,
    code: str,
    now: float | None = None,
    window_minutes: float = DEFAULT_TOTP_WINDOW,
) -> int | None:
    """Newest time step in the accepted window whose code equals ``code``."""
    current = time_step(_now() if now is None else now)
    oldest = current - past_steps(window_minutes)
    for step in range(current + TOTP_FUTURE_STEPS, oldest - 1, -1):
        if hmac.compare_digest(hotp(secret, step), code):
            return step
    return None


def split_code(text: str) -> tuple[str, str | None]:
    """Split a trailing TOTP code off a message: ``"light on 123456"`` -> ``("light on", "123456")``."""
    parts = text.strip().rsplit(None, 1)
    if parts and _CODE_RE.match(parts[-1]):
        return (parts[0] if len(parts) == 2 else "").strip(), parts[-1]
    return text.strip(), None


def base_callsign(callsign: str) -> str:
    return callsign.strip().upper().split("-")[0]


def provisioning_uri(secret: str, callsign: str) -> str:
    """otpauth:// URI for authenticator apps (shown as a QR code)."""
    label = quote(f"{TOTP_ISSUER}:{callsign}")
    params = urlencode(
        {
            "secret": secret,
            "issuer": TOTP_ISSUER,
            "algorithm": "SHA1",
            "digits": TOTP_DIGITS,
            "period": TOTP_STEP,
        },
        quote_via=quote,
    )
    return f"otpauth://totp/{label}?{params}"


# ---------------------------------------------------------------------------
# Persistent per-callsign state
# ---------------------------------------------------------------------------

class VerifyResult(NamedTuple):
    """Outcome of ``TotpStore.verify``."""

    status: str
    # Seconds of the lockout this attempt started, or None if it didn't start one.
    locked_for: int | None = None


class TotpStore:
    """Secrets and replay/lockout state for enrolled base callsigns.

    ``verify`` is synchronous so that checking and marking a code as used can't
    be interleaved with another packet (e.g. the same message arriving over both
    APRS-IS and the KISS TNC).
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass,
            TOTP_STORAGE_VERSION,
            f"{DOMAIN}.{entry_id}.totp",
            private=True,
            atomic_writes=True,
        )
        self._users: dict[str, dict[str, Any]] = {}
        self._dirty = False

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self._users = {
            call.upper(): {
                "secret": user["secret"],
                "last_step": int(user.get("last_step", 0)),
                "failures": [float(ts) for ts in user.get("failures", [])],
                "locked_until": float(user.get("locked_until", 0)),
                "lockouts": int(user.get("lockouts", 0)),
            }
            for call, user in data.get("users", {}).items()
        }

    def _data(self) -> dict[str, Any]:
        return {"users": self._users}

    def _schedule_save(self) -> None:
        self._dirty = True
        self._store.async_delay_save(self._data, _SAVE_DELAY)

    async def _async_save(self) -> None:
        self._dirty = False
        await self._store.async_save(self._data())

    async def async_flush(self) -> None:
        """Write pending state now, so a reloaded entry doesn't read stale data."""
        if self._dirty:
            await self._async_save()

    async def async_remove_store(self) -> None:
        await self._store.async_remove()

    # Enrollment -----------------------------------------------------------

    def callsigns(self) -> list[str]:
        return sorted(self._users)

    def has(self, callsign: str) -> bool:
        return base_callsign(callsign) in self._users

    async def async_add(self, callsign: str, secret: str) -> None:
        self._users[base_callsign(callsign)] = {
            "secret": secret,
            "last_step": 0,
            "failures": [],
            "locked_until": 0.0,
            "lockouts": 0,
        }
        await self._async_save()

    async def async_remove(self, callsign: str) -> None:
        self._users.pop(base_callsign(callsign), None)
        await self._async_save()

    # Verification ---------------------------------------------------------

    def verify(
        self,
        callsign: str,
        code: str,
        now: float | None = None,
        window_minutes: float = DEFAULT_TOTP_WINDOW,
    ) -> VerifyResult:
        """Check ``code`` for ``callsign`` and mark it used."""
        base = base_callsign(callsign)
        user = self._users.get(base)
        if user is None:
            return VerifyResult(TOTP_STATUS_NOT_CONFIGURED)
        if now is None:
            now = _now()

        if now < user["locked_until"]:
            return VerifyResult(TOTP_STATUS_LOCKED_OUT)

        step = matching_step(user["secret"], code, now, window_minutes)
        if step is None:
            failures = [ts for ts in user["failures"] if now - ts < TOTP_FAILURE_WINDOW]
            failures.append(now)
            locked_for = None
            if len(failures) >= TOTP_MAX_FAILURES:
                # Each lockout in a row lasts longer, so slow guessing (a few
                # codes per lockout period, forever) stops paying off.
                level = min(user["lockouts"], len(TOTP_LOCKOUT_DURATIONS) - 1)
                locked_for = TOTP_LOCKOUT_DURATIONS[level]
                user["locked_until"] = now + locked_for
                user["lockouts"] += 1
                failures = []
                _LOGGER.warning(
                    "APRS TOTP: %d invalid codes for %s; locked out for %d minutes",
                    TOTP_MAX_FAILURES, base, locked_for // 60,
                )
            user["failures"] = failures
            self._schedule_save()
            return VerifyResult(TOTP_STATUS_INVALID, locked_for)

        if step <= user["last_step"]:
            return VerifyResult(TOTP_STATUS_REPLAYED)

        user["last_step"] = step
        user["failures"] = []
        user["lockouts"] = 0
        self._schedule_save()
        return VerifyResult(TOTP_STATUS_VALID)
