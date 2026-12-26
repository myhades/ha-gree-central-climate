from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

CIPER_KEY = "a3K8Bx%2r8Y7#xDh"


def _cipher(key: str) -> Cipher:
    """Use Home Assistant's built-in backend for the gateway's AES-ECB format."""
    return Cipher(algorithms.AES(key.encode("utf-8")), modes.ECB())


def ciperEncrypt(data: dict | list | str, key: str = CIPER_KEY) -> str:
    """Encrypt a protocol payload using the device AES key."""
    payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"))
    padder = padding.PKCS7(algorithms.AES.block_size).padder()
    padded = padder.update(payload.encode("utf-8")) + padder.finalize()
    encryptor = _cipher(key).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("utf-8")


def ciperDecrypt(data: str, key: str = CIPER_KEY) -> str:
    """Decrypt a protocol payload using the device AES key."""
    decryptor = _cipher(key).decryptor()
    padded = decryptor.update(base64.b64decode(data)) + decryptor.finalize()
    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")
