import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Account, Base, User
from app.services import sync_service


class AutomaticSyncTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        self.db = self.Session()
        self.user = User(email="sync@example.test", password="hashed")
        self.db.add(self.user)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add_account(self, label, status, last_sync=None):
        account = Account(
            user_id=self.user.id,
            provider="gmail",
            email=f"{label}@example.test",
            token="encrypted",
            status=status,
            last_sync=last_sync,
        )
        self.db.add(account)
        self.db.commit()
        return account.id

    @staticmethod
    def utc_now():
        return datetime.now(timezone.utc).replace(tzinfo=None)

    def test_only_due_connected_or_error_accounts_are_claimed(self):
        due_connected = self.add_account("connected", "connected")
        due_error = self.add_account(
            "error",
            "error",
            self.utc_now() - timedelta(hours=1),
        )
        recent = self.add_account(
            "recent",
            "connected",
            self.utc_now() - timedelta(minutes=1),
        )
        reauth = self.add_account(
            "reauth",
            "reauth",
            self.utc_now() - timedelta(hours=1),
        )
        already_syncing = self.add_account("syncing", "syncing")

        with (
            patch.object(sync_service, "SessionLocal", self.Session),
            patch.object(sync_service, "sync_account") as sync_account,
        ):
            started = sync_service.sync_connected_accounts(interval_minutes=15)

        self.assertEqual(started, 2)
        self.assertEqual(
            [call.args[0] for call in sync_account.call_args_list],
            [due_connected, due_error],
        )
        statuses = dict(self.db.execute(
            select(Account.id, Account.status)
        ).all())
        self.assertEqual(statuses[due_connected], "syncing")
        self.assertEqual(statuses[due_error], "syncing")
        self.assertEqual(statuses[recent], "connected")
        self.assertEqual(statuses[reauth], "reauth")
        self.assertEqual(statuses[already_syncing], "syncing")


if __name__ == "__main__":
    unittest.main()
