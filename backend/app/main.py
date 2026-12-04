import asyncio
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI
from sqlalchemy import update
from .core.config import settings
from .database import Base, engine, SessionLocal, Account, migrate_email_columns
from .api.routes import r
from .services.sync_service import sync_connected_accounts

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mailmind.sync")


async def _automatic_sync_cycle():
    cycle = asyncio.create_task(asyncio.to_thread(sync_connected_accounts))
    try:
        started = await asyncio.shield(cycle)
        if started:
            log.info("Automatic sync completed for %s account(s)", started)
    except asyncio.CancelledError:
        try:
            await cycle
        except Exception:
            log.exception("Automatic sync cycle failed while the server was shutting down")
        raise
    except Exception:
        log.exception("Automatic sync cycle failed")


async def _automatic_sync_loop():
    if settings.auto_sync_on_startup:
        await _automatic_sync_cycle()
    while True:
        await asyncio.sleep(settings.auto_sync_interval_minutes * 60)
        await _automatic_sync_cycle()

@asynccontextmanager
async def lifespan(_):
    Base.metadata.create_all(engine)
    migrate_email_columns()
    with SessionLocal() as db:  # syncs interrupted by a restart
        db.execute(
            update(Account)
            .where(Account.status == "syncing")
            .values(status="error", error="Sync interrupted. Automatic retry pending.")
        )
        db.commit()
    scheduler = asyncio.create_task(_automatic_sync_loop())
    try:
        yield
    finally:
        scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass

app = FastAPI(title="MailMind AI", lifespan=lifespan)
app.include_router(r)
