"""One shared shop account with salted PBKDF2 password hashing."""
import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timezone

ITERATIONS = 480_000


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash(password: str, *, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${value.hex()}"


def _verify(password: str, saved: str) -> bool:
    try:
        algo, rounds, salt_hex, digest_hex = saved.split("$")
        rounds = int(rounds)
        if algo != "pbkdf2_sha256" or not 100_000 <= rounds <= 2_000_000:
            return False
        expected = bytes.fromhex(digest_hex)
        calculated = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), rounds)
        return hmac.compare_digest(expected, calculated)
    except (TypeError, ValueError):
        return False


def has_shop_account(conn) -> bool:
    return conn.execute("SELECT EXISTS(SELECT 1 FROM shop_user)").fetchone()[0] == 1


def create_initial_account(conn, username: str, password: str) -> None:
    username = username.strip()
    if len(username) < 3 or len(username) > 60:
        raise ValueError("Username must be 3 to 60 characters.")
    if len(password) < 10 or len(password) > 1024:
        raise ValueError("Password must have at least 10 characters.")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if has_shop_account(conn):
            raise ValueError("The shared shop account already exists.")
        now = timestamp()
        conn.execute(
            "INSERT INTO shop_user (id,username,password_hash,created_at,updated_at) VALUES (?,?,?,?,?)",
            (str(uuid.uuid4()), username, _hash(password), now, now),
        )


def authenticate(conn, username: str, password: str) -> bool:
    row = conn.execute("SELECT password_hash FROM shop_user WHERE username=?", (username.strip(),)).fetchone()
    return row is not None and _verify(password, row[0])
