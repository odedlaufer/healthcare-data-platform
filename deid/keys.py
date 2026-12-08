"""Pseudonyms and date shifts, keyed with a secret held outside the database (FR-DE1, FR-DE2).

Everything is an HMAC-SHA256 under one key (``DEID_HMAC_KEY``, created by `make secrets`):

- ``person_key``: the hex HMAC of the golden id. Stable across rebuilds, and without the key
  nobody can recompute it from a golden id, so the pseudonym cannot be reversed by guessing.
- ``date_shift``: a per-person offset from -365 to +365 days, never 0, from an HMAC of the
  golden id under its own label. Derived rather than drawn, so every rebuild shifts a person
  the same way and nothing but the key needs to be kept to reproduce it.
- ``record_key``: the first 63 bits of the HMAC of a source record (source, type, id), a
  positive bigint usable as an OMOP id. Encounter, practitioner and other references are keyed
  the same way, so joins survive de-identification.

The key never reaches Postgres: keys are computed here and written as values.
"""

import hashlib
import hmac

from hdp_env import secret

KEY_NAME = "DEID_HMAC_KEY"
MIN_KEY_BYTES = 32
MAX_SHIFT_DAYS = 365
_BIGINT_MASK = (1 << 63) - 1


def load_key() -> bytes:
    """The HMAC key from the secrets (hex); at least 32 bytes."""
    value = secret(KEY_NAME)
    try:
        key = bytes.fromhex(value)
    except ValueError as error:
        raise ValueError(f"{KEY_NAME} must be hex") from error
    if len(key) < MIN_KEY_BYTES:
        raise ValueError(f"{KEY_NAME} must be at least {MIN_KEY_BYTES} bytes, got {len(key)}")
    return key


class Keys:
    def __init__(self, key: bytes) -> None:
        if len(key) < MIN_KEY_BYTES:
            raise ValueError(f"the HMAC key must be at least {MIN_KEY_BYTES} bytes")
        self._key = key

    def _mac(self, label: str, value: str) -> bytes:
        return hmac.digest(self._key, f"{label}\x1f{value}".encode(), hashlib.sha256)

    def person_key(self, golden_id: str) -> str:
        return self._mac("person", golden_id).hex()

    def date_shift(self, golden_id: str) -> int:
        """Days from -365 to +365, never 0 (730 values, near uniform)."""
        draw = int.from_bytes(self._mac("date_shift", golden_id)[:8], "big") % (2 * MAX_SHIFT_DAYS)
        return draw - MAX_SHIFT_DAYS if draw < MAX_SHIFT_DAYS else draw - MAX_SHIFT_DAYS + 1

    def record_key(self, source: str, kind: str, record_id: str) -> int:
        mac = self._mac("record", f"{source}\x1f{kind}\x1f{record_id}")
        return int.from_bytes(mac[:8], "big") & _BIGINT_MASK
