from __future__ import annotations

import base64
import json

from Crypto.Cipher import AES

CIPER_KEY = "a3K8Bx%2r8Y7#xDh"

_BLOCK_SIZE = 16


def _pad(value: str) -> bytes:
    padding = _BLOCK_SIZE - (len(value) % _BLOCK_SIZE)
    return (value + chr(padding) * padding).encode("utf-8")


def _unpad(value: bytes) -> str:
    padding = value[-1]
    if padding < 1 or padding > _BLOCK_SIZE:
        raise ValueError("Invalid padding received from Gree device")
    return value[:-padding].decode("utf-8")


def ciperEncrypt(data: dict | list | str, key: str = CIPER_KEY) -> str:
    """Encrypt a protocol payload using the device AES key."""
    cipher = AES.new(key.encode("utf-8"), AES.MODE_ECB)
    payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"))
    encrypted = cipher.encrypt(_pad(payload))
    return base64.b64encode(encrypted).decode("utf-8")


def ciperDecrypt(data: str, key: str = CIPER_KEY) -> str:
    """Decrypt a protocol payload using the device AES key."""
    cipher = AES.new(key.encode("utf-8"), AES.MODE_ECB)
    decoded = base64.b64decode(data)
    return _unpad(cipher.decrypt(decoded))
