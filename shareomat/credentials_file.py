# -*- coding: utf-8 -*-
"""
File: shareomat/credentials_file.py

Purpose:
    «Zugangsdaten sichern» (ADR-0012 pt. 10, concept 14.6): the secrets
    entered in the web UI as one file encrypted with a passphrase, for moving
    Shareomat to another computer. Credentials are never part of the data
    backup; this file is the only way they travel.

Part of:
    Shareomat — Swiss LEG/ZEV Settlement Engine

Notes:
    * Proven building blocks only, no own algorithm: the key comes from the
      passphrase with scrypt (Python standard library, hashlib.scrypt;
      N=2^15, r=8, p=1, 16-byte random salt); the content is sealed with
      AES-256-GCM from the `cryptography` library (12-byte random nonce,
      the file format as associated data, so a changed header fails too).
    * The file is JSON with base64 fields; nothing in it is readable without
      the passphrase but the format, the KDF parameters and the time.
    * A wrong passphrase and a changed file give the same error; values never
      appear in an error, a log line or a repr.
    * Only the web UI store is exported. Secrets from the add-on options or
      the environment live there and come back with them.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT = "shareomat-zugangsdaten-1"
MIN_PASSPHRASE = 12
FILE_NAME = re.compile(r"^shareomat-zugangsdaten-(\d{8}T\d{6}Z)\.json$")

_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
_MAX_FILE_BYTES = 64 * 1024


class CredentialsFileError(Exception):
    """The file can't be written or read: wrong passphrase, changed or unknown file. Never contains a value."""


def _key(passphrase: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=params["n"], r=params["r"], p=params["p"],
                          maxmem=128 * 1024 * 1024, dklen=32)


def _aad(params: dict, created_at: str) -> bytes:
    return json.dumps({"format": FORMAT, "kdf": "scrypt", **params, "created_at": created_at},
                      sort_keys=True).encode("utf-8")


def file_name(now: datetime | None = None) -> str:
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return f"shareomat-zugangsdaten-{moment:%Y%m%dT%H%M%SZ}.json"


def seal(values: dict[str, str], passphrase: str, *, now: datetime | None = None) -> bytes:
    """The encrypted file content for `values` (key -> secret)."""
    if len(passphrase) < MIN_PASSPHRASE:
        raise CredentialsFileError(f"Die Passphrase muss mindestens {MIN_PASSPHRASE} Zeichen lang sein.")
    created_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0).isoformat()
    salt, nonce = os.urandom(16), os.urandom(12)
    plain = json.dumps({"secrets": values}, sort_keys=True).encode("utf-8")
    sealed = AESGCM(_key(passphrase, salt, _SCRYPT)).encrypt(nonce, plain, _aad(_SCRYPT, created_at))
    return json.dumps({
        "format": FORMAT, "kdf": "scrypt", **_SCRYPT, "created_at": created_at,
        "salt": base64.b64encode(salt).decode("ascii"), "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(sealed).decode("ascii"),
    }, indent=2).encode("utf-8")


def open_sealed(content: bytes, passphrase: str) -> dict[str, str]:
    """The secrets of a file made by seal(); CredentialsFileError on a wrong passphrase or a changed file."""
    if len(content) > _MAX_FILE_BYTES:
        raise CredentialsFileError("Die Datei ist zu gross für eine Zugangsdaten-Datei.")
    try:
        data = json.loads(content.decode("utf-8"))
        if data.get("format") != FORMAT or data.get("kdf") != "scrypt":
            raise CredentialsFileError("Keine Zugangsdaten-Datei von Shareomat.")
        params = {k: int(data[k]) for k in ("n", "r", "p")}
        if params != _SCRYPT:
            raise CredentialsFileError("Unbekannte Parameter der Zugangsdaten-Datei.")
        salt, nonce, sealed = (base64.b64decode(data[k], validate=True) for k in ("salt", "nonce", "ciphertext"))
        plain = AESGCM(_key(passphrase, salt, params)).decrypt(nonce, sealed, _aad(params, str(data["created_at"])))
        secrets = json.loads(plain.decode("utf-8")).get("secrets")
    except CredentialsFileError:
        raise
    except InvalidTag as exc:
        raise CredentialsFileError("Passphrase falsch oder Datei verändert.") from exc
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
        raise CredentialsFileError("Die Zugangsdaten-Datei ist nicht lesbar.") from exc
    if not isinstance(secrets, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in secrets.items()):
        raise CredentialsFileError("Die Zugangsdaten-Datei ist nicht lesbar.")
    return secrets
