import hashlib
import hmac
import os


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    pwd_hash = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return f"{salt.hex()}:{pwd_hash.hex()}"


def verify_password(plain_password: str, stored_password: str) -> bool:
    salt_hex, hash_hex = stored_password.split(":")
    salt = bytes.fromhex(salt_hex)
    expected_hash = hashlib.pbkdf2_hmac(
        "sha256", plain_password.encode("utf-8"), salt, 100_000
    )
    return hmac.compare_digest(expected_hash.hex(), hash_hex)
