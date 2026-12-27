"""Weryfikacja RFC 6238 i ochrona przed ponownym użyciem kodu."""

import hmac
from datetime import UTC, datetime
from uuid import UUID

import pyotp
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.crypto_retention.cipher import encrypt_fragment, open_fragment
from app.models import TotpUse


def seal_totp(secret: str, user_id: UUID) -> str:
    if len(pyotp.TOTP(secret).byte_secret()) < 16:
        raise ValueError("Wymagany jest klucz TOTP o długości co najmniej 128 bitów.")
    return encrypt_fragment(secret.encode(), associated_data=f"totp:{user_id}".encode())


def provision_totp(secret: str, username: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(
        name=username, issuer_name=settings.app_name
    )


def consume_totp(session: Session, user_id: UUID, ciphertext: str, code: str) -> bool:
    if not ciphertext or len(code) != 6 or not code.isascii() or not code.isdigit():
        return False
    secret = open_fragment(
        ciphertext, associated_data=f"totp:{user_id}".encode()
    ).decode()
    totp = pyotp.TOTP(secret)
    now = datetime.now(UTC)
    for offset in (0, -1, 1):
        if hmac.compare_digest(totp.at(now, counter_offset=offset), code):
            counter = totp.timecode(now) + offset
            break
    else:
        return False

    updated = session.execute(
        update(TotpUse)
        .where(TotpUse.user_id == user_id, TotpUse.counter < counter)
        .values(counter=counter)
    )
    if updated.rowcount:
        return True
    try:
        with session.begin_nested():
            session.add(TotpUse(user_id=user_id, counter=counter))
            session.flush()
    except IntegrityError:
        return False
    return True
