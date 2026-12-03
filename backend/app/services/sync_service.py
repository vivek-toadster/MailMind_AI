import logging
from datetime import datetime
from sqlalchemy import select, update
from ..core.config import settings
from ..database import SessionLocal, Account, Email, User
from ..integrations import providers
from . import ai_service, vector_service

log = logging.getLogger("mailmind.sync")

def sync_account(account_id: int):
    with SessionLocal() as db:
        acc = db.get(Account, account_id)
        if not acc: return
        user = db.get(User, acc.user_id)
        try:
            for i, (pid, data) in enumerate(providers.fetch(db, acc), 1):
                row = db.scalar(select(Email).where(Email.account_id == acc.id, Email.provider_id == pid))
                if not row:
                    db.add(Email(
                        user_id=acc.user_id,
                        account_id=acc.id,
                        provider_id=pid,
                        classification_pending=bool(user and user.ai_consent),
                        **data,
                    ))
                else:  # keep AI results, refresh provider state
                    if row.ai:
                        data.pop("category"); data.pop("important")
                    for k, v in data.items(): setattr(row, k, v)
                acc.progress = i
                if i % 10 == 0: db.commit()
            db.commit()
            if user and user.ai_consent:
                last_id = 0
                while True:
                    pending = list(db.scalars(
                        select(Email)
                        .where(
                            Email.account_id == acc.id,
                            Email.user_id == user.id,
                            Email.classification_pending == True,
                            Email.id > last_id,
                        )
                        .order_by(Email.id)
                        .limit(10)
                    ))
                    if not pending:
                        break
                    last_id = pending[-1].id
                    result = ai_service.classify_batch(db, user, pending)
                    if result["email_ids"]:
                        db.execute(
                            update(Email)
                            .where(Email.id.in_(result["email_ids"]), Email.user_id == user.id)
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
        except providers.ReauthRequired as e:
            db.rollback(); acc.status, acc.error = "reauth", str(e)
        except Exception as e:
            log.exception("sync failed")
            db.rollback(); acc.status, acc.error = "error", f"Sync failed: {type(e).__name__}. Check server logs."
        db.commit()
