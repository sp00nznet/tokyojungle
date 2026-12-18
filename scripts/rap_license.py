"""RAP derivation using pinned, external reference material; never logs keys.

Round ordering/borrow follow RPCS3 b8ca6d9 Crypto/key_vault.cpp:765.
Reference material stays in the user's ignored local reference file.
"""
import hashlib
import os
from pathlib import Path
import re
from Crypto.Cipher import AES

HEADER_SHA256 = "d5d0cede74c7900bb23ca8d60066194648ed4b976eaee60315c0bcbed7dc2aaf"

def reference_header(path=None):
    root = Path(__file__).resolve().parents[2]
    path = Path(path or os.environ.get("PS3_KEY_VAULT", root / "experiments/key_vault.h"))
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ValueError("Pinned local key-vault reference is missing; provide --key-vault-h") from error
    if hashlib.sha256(data).hexdigest() != HEADER_SHA256:
        raise ValueError("Key-vault reference identity mismatch; refusing unreviewed material")
    return data.decode("utf-8")

def material_array(source, name):
    match = re.search(r"\b" + re.escape(name) + r"\s*\[.*?\]\s*=\s*\{([^}]+)\}", source, re.S)
    if not match:
        raise ValueError("Required named reference array is missing")
    result = bytes(int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{2})", match.group(1)))
    if len(result) != 16:
        raise ValueError("Reference array has the wrong length")
    return result

def rap_to_klicensee(rap_bytes, key_vault=None):
    if len(rap_bytes) != 16:
        raise ValueError("A RAP must contain exactly 16 bytes")
    source = reference_header(key_vault)
    material = {name: material_array(source, name) for name in
                ("RAP_KEY", "RAP_PBOX", "RAP_E1", "RAP_E2")}
    box = material["RAP_PBOX"]
    if sorted(box) != list(range(16)):
        raise ValueError("Reference permutation is invalid")
    key = bytearray(AES.new(material["RAP_KEY"], AES.MODE_CBC, bytes(16)).decrypt(rap_bytes))
    for _ in range(5):
        for p in box:
            key[p] ^= material["RAP_E1"][p]
        for i in range(15, 0, -1):
            key[box[i]] ^= key[box[i - 1]]
        borrow = 0
        for p in box:
            value = (key[p] - borrow) & 255
            subtract = material["RAP_E2"][p]
            if borrow != 1 or value != 255:
                borrow = int(value < subtract)
            key[p] = (value - subtract) & 255
    return bytes(key)
