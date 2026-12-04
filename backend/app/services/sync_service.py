import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update

from ..core.config import settings
from ..database import SessionLocal, Account, Email, User
from ..integrations import providers
from . import ai_service, vector_service

log = logging.getLogger("mailmind.sync")


def sync_account(account_id: int):
    with SessionLocal() as db:
        acc = db.get(Account, account_id)
        if not acc:
            return
        user = db.get(User, acc.user_id)
        try:
            for i, (pid, data) in enumerate(providers.fetch(db, acc), 1):
                row = db.scalar(
                    select(Email).where(
                        Email.account_id == acc.id,
                        Email.provider_id == pid,
                    )
                )
                if not row:
                    db.add(
                        Email(
                            user_id=acc.user_id,
                            account_id=acc.id,
                            provider_id=pid,
                            classification_pending=bool(user and user.ai_consent),
                            **data,
                        )
                    )
                else:
                    if row.ai:
                        data.pop("category")
                        data.pop("important")
                    for key, value in data.items():
                        setattr(row, key, value)
                acc.progress = i
                if i % 10 == 0:
                    db.commit()
            db.commit()
            if user and user.ai_consent:
                last_id = 0
                while True:
                    pending = list(
                        db.scalars(
                            select(Email)
                            .where(
                                Email.account_id == acc.id,
                                Email.user_id == user.id,
                                Email.classification_pending == True,
                                Email.id > last_id,
                            )
                            .order_by(Email.id)
                            .limit(10)
                        )
                    )
                    if not pending:
                        break
                    last_id = pending[-1].id
                    result = ai_service.classify_batch(db, user, pending)
                    if result["email_ids"]:
                        db.execute(
                            update(Email)
                            .where(
                                Email.id.in_(result["email_ids"]),
                                Email.user_id == user.id,
                            )
                            .values(classification_pending=False)
                        )
                        db.commit()
                    db.refresh(user)
                    if not user.ai_consent:
                        break
                db.refresh(user)
                if user.ai_consent:
                    vector_service.index_emails(db, user, account_id=acc.id)
            acc.status, acc.error, acc.last_sync = "connected", "", datetime.utcnow()
        except providers.ReauthRequired as ex:
            db.rollback()
            acc.status, acc.error = "reauth", str(ex)
        except Exception as ex:
            log.exception("sync failed")
            db.rollback()
            acc.status = "error"
            acc.error = f"Sync failed: {type(ex).__name__}. Check server logs."
        db.commit()


def sync_connected_accounts(interval_minutes: int | None = None):
    """Claim and sync connected or retryable accounts that are due."""
    interval = (
        settings.auto_sync_interval_minutes
        if interval_minutes is None
        else interval_minutes
    )
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=interval)
    due = or_(Account.last_sync.is_(None), Account.last_sync <= cutoff)
    eligible_statuses = ("connected", "error")
    with SessionLocal() as db:
        account_ids = list(
            db.scalars(
                select(Account.id)
                .where(Account.status.in_(eligible_statuses), due)
                .order_by(Account.id)
            )
        )

    started = 0
    for account_id in account_ids:
        with SessionLocal() as db:
            claim = db.execute(
                update(Account)
                .where(
                    Account.id == account_id,
                    Account.status.in_(eligible_statuses),
                    due,
                )
                .values(status="syncing", progress=0, error="")
            )
            claimed = claim.rowcount == 1
            db.commit()
        if not claimed:
            continue

        started += 1
        try:
            sync_account(account_id)
        except Exception as ex:
            log.exception("Automatic sync failed for account_id=%s", account_id)
            with SessionLocal() as db:
                db.execute(
                    update(Account)
                    .where(
                        Account.id == account_id,
                        Account.status == "syncing",
                    )
                    .values(
                        status="error",
                        error=(
                            f"Automatic sync failed: {type(ex).__name__}. "
                            "Check server logs."
                        ),
                    )
                )
                db.commit()
    return started
