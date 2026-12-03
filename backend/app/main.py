from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI
from sqlalchemy import update
from .database import Base, engine, SessionLocal, Account, migrate_email_columns
from .api.routes import r

logging.basicConfig(level=logging.INFO)

@asynccontextmanager
async def lifespan(_):
    Base.metadata.create_all(engine)
    migrate_email_columns()
    with SessionLocal() as db:  # syncs interrupted by a restart
        db.execute(update(Account).where(Account.status == "syncing").values(status="error", error="Sync interrupted. Run it again.")); db.commit()
    yield

app = FastAPI(title="MailMind AI", lifespan=lifespan)
app.include_router(r)
