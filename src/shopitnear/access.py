from hashlib import sha256
from uuid import UUID

from itsdangerous import BadData, URLSafeSerializer
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from shopitnear.models import Invitation, StaffMember, Store

passwords = PasswordHash.recommended()
DEMO_STORE_SLUG = "dahiya-traders"
DEMO_USERNAME = "counter"
_dummy_password_hash = passwords.hash("local-unknown-user-check")


def invitation_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def find_invitation(db: Session, token: str) -> Invitation | None:
    return db.scalar(
        select(Invitation).where(
            Invitation.token_digest == invitation_digest(token), Invitation.active
        )
    )


def demo_staff_member(db: Session, username: str = DEMO_USERNAME) -> StaffMember | None:
    return db.scalar(
        select(StaffMember)
        .join(Store)
        .where(Store.slug == DEMO_STORE_SLUG, StaffMember.username == username, StaffMember.active)
    )


def authenticate_staff(db: Session, username: str, password: str) -> StaffMember | None:
    member = demo_staff_member(db, username)
    if passwords.verify(password, member.password_hash if member else _dummy_password_hash):
        return member
    return None


def receipt_token(secret: str, order_id: UUID) -> str:
    return URLSafeSerializer(secret, salt="shopitnear-web-receipt-v1").dumps(str(order_id))


def read_receipt_token(secret: str, token: str) -> UUID | None:
    try:
        return UUID(URLSafeSerializer(secret, salt="shopitnear-web-receipt-v1").loads(token))
    except (BadData, ValueError, TypeError):
        return None
