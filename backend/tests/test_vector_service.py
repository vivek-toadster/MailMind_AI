import unittest
from datetime import datetime
from unittest.mock import patch

from qdrant_client import QdrantClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Account, Base, Email, User
from app.services import vector_service


class VectorServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        self.db = self.Session()
        self.user = User(email="one@example.test", password="hashed", ai_consent=True)
        other_user = User(email="two@example.test", password="hashed", ai_consent=True)
        self.db.add_all([self.user, other_user])
        self.db.commit()
        self.account = Account(
            user_id=self.user.id,
            provider="gmail",
            email="one@example.test",
            token="encrypted",
        )
        other_account = Account(
            user_id=other_user.id,
            provider="gmail",
            email="two@example.test",
            token="encrypted",
        )
        self.db.add_all([self.account, other_account])
        self.db.commit()
        self.email = Email(
            user_id=self.user.id,
            account_id=self.account.id,
            provider_id="provider-one",
            sender="sender@example.test",
            subject="Project quote",
            body="Please send a quote for the project.",
            date=datetime(2026, 1, 1),
            folder="inbox",
            category="lead",
            provider_labels=["INBOX"],
        )
        self.other_email = Email(
            user_id=other_user.id,
            account_id=other_account.id,
            provider_id="provider-two",
            sender="sender@example.test",
            subject="Private project",
            body="Private message.",
            date=datetime(2026, 1, 2),
            folder="inbox",
            category="personal",
        )
        self.db.add_all([self.email, self.other_email])
        self.db.commit()
        self.qdrant = QdrantClient(":memory:")
        self.patches = [
            patch.object(vector_service, "_client", return_value=self.qdrant),
            patch.object(vector_service.settings, "embedding_api_key", "test-key"),
            patch.object(
                vector_service,
                "_embed",
                side_effect=lambda texts, _task: [[0.1] * 768 for _ in texts],
            ),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.db.close()
        self.engine.dispose()
        self.qdrant.close()

    def test_indexing_is_idempotent_and_search_is_user_scoped(self):
        first = vector_service.index_emails(self.db, self.user)
        second = vector_service.index_emails(self.db, self.user)
        count = self.qdrant.count(vector_service.COLLECTION, exact=True).count

        self.assertEqual(first["indexed"], 1)
        self.assertEqual(second["indexed"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(count, 1)

        matches = vector_service.semantic_search(self.user.id, "project quote")
        self.assertEqual([email_id for email_id, _ in matches], [self.email.id])

    def test_delete_filters_do_not_remove_another_users_vectors(self):
        other_user = self.db.get(User, self.other_email.user_id)
        vector_service.index_emails(self.db, self.user)
        vector_service.index_emails(self.db, other_user)

        vector_service.delete_vectors(self.user.id, account_id=self.account.id)

        remaining = self.qdrant.scroll(
            vector_service.COLLECTION,
            with_payload=True,
            with_vectors=False,
        )[0]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].payload["user_id"], other_user.id)


if __name__ == "__main__":
    unittest.main()
