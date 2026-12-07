#!/usr/bin/env python3
"""Print the Tauri updater public key that belongs to a Tauri signing key.

Tauri signing keys are base64-wrapped minisign/rsign secret keys. The
Ed25519 public key is stored inside the (password-encrypted) secret key, so
the matching public key can be recomputed without the original ``.pub`` file:

    TAURI_SIGNING_PRIVATE_KEY=... TAURI_SIGNING_PRIVATE_KEY_PASSWORD=... \\
        python scripts/tauri_pubkey_from_private.py

Prints the value for ``plugins.updater.pubkey`` in tauri.conf.json (the same
text `tauri signer generate` writes to the ``.pub`` file). Only the public key
is printed. Exits 1 with a message on stderr if the key cannot be decoded or
the password is wrong.
"""

from __future__ import annotations

import base64
import hashlib
import os
import struct
import sys

_SECRET_LEN = 2 + 2 + 2 + 32 + 8 + 8 + 104


def _scrypt_params(opslimit: int, memlimit: int):
    """libsodium crypto_pwhash_scryptsalsa208sha256 'pickparams'."""
    opslimit = max(opslimit, 32768)
    r = 8
    if opslimit < memlimit // 32:
        p = 1
        max_n = opslimit // (r * 4)
        n_log2 = 1
        while n_log2 < 63 and (1 << n_log2) <= max_n // 2:
            n_log2 += 1
    else:
        max_n = memlimit // (r * 128)
        n_log2 = 1
        while n_log2 < 63 and (1 << n_log2) <= max_n // 2:
            n_log2 += 1
        max_rp = min((opslimit // 4) // (1 << n_log2), 0x3FFFFFFF)
        p = max(1, max_rp // r)
    return 1 << n_log2, r, p


def _decode_wrapped(text: str) -> bytes:
    """Accept the base64 Tauri form or the raw minisign two-line form."""
    text = text.strip()
    if not text.startswith("untrusted comment:"):
        text = base64.b64decode(text).decode("utf-8")
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2 or not lines[0].startswith("untrusted comment:"):
        raise ValueError("not a minisign secret key")
    return base64.b64decode(lines[1])


def public_key_from_secret(secret: str, password: str = "") -> str:
    blob = _decode_wrapped(secret)
    if len(blob) != _SECRET_LEN:
        raise ValueError(f"unexpected secret key length {len(blob)}")
    sig_alg, kdf_alg, chk_alg = blob[0:2], blob[2:4], blob[4:6]
    salt = blob[6:38]
    opslimit, memlimit = struct.unpack("<QQ", blob[38:54])
    keynum_sk = blob[54:]
    if sig_alg != b"Ed":
        raise ValueError("unsupported signature algorithm")
    if kdf_alg == b"Sc":
        n, r, p = _scrypt_params(opslimit, memlimit)
        stream = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                                maxmem=128 * r * n * p + 128 * r * (n + p + 2) + 64 * 1024 * 1024,
                                dklen=len(keynum_sk))
        keynum_sk = bytes(a ^ b for a, b in zip(keynum_sk, stream))
    elif kdf_alg != b"\0\0":
        raise ValueError("unsupported key derivation algorithm")
    key_id, sk, checksum = keynum_sk[0:8], keynum_sk[8:72], keynum_sk[72:104]
    if chk_alg == b"B2":
        expected = hashlib.blake2b(sig_alg + key_id + sk, digest_size=32).digest()
        if expected != checksum:
            raise ValueError("wrong password or damaged key")
    public = sk[32:64]
    key_id_hex = key_id[::-1].hex().upper()
    pub_text = (f"untrusted comment: minisign public key: {key_id_hex}\n"
                + base64.b64encode(sig_alg + key_id + public).decode("ascii") + "\n")
    return base64.b64encode(pub_text.encode("utf-8")).decode("ascii")


def main() -> int:
    secret = os.environ.get("TAURI_SIGNING_PRIVATE_KEY", "")
    password = os.environ.get("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "")
    if not secret.strip():
        print("TAURI_SIGNING_PRIVATE_KEY is not set", file=sys.stderr)
        return 1
    if os.path.isfile(secret.strip()):
        with open(secret.strip(), encoding="utf-8") as fh:
            secret = fh.read()
    try:
        print(public_key_from_secret(secret, password))
    except Exception as exc:  # report, never print key material
        print(f"Could not derive the updater public key: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
