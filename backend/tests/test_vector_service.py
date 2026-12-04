import unittest
import re
from datetime import datetime
from types import SimpleNamespace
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
            is_read=False,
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
            patch.object(
                vector_service,
                "_embed",
                side_effect=lambda texts, *_args: [[0.1] * 384 for _ in texts],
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
        with patch.object(vector_service, "_chunks", side_effect=lambda text: [text]):
            first = vector_service.index_emails(self.db, self.user)
            second = vector_service.index_emails(self.db, self.user)
        count = self.qdrant.count(vector_service.COLLECTION, exact=True).count

        self.assertEqual(first["indexed"], 1)
        self.assertEqual(second["indexed"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(count, 1)
        point = self.qdrant.scroll(
            vector_service.COLLECTION,
            with_payload=True,
            with_vectors=False,
        )[0][0]
        self.assertIn("chunk_text", point.payload)
        self.assertEqual(point.payload["sender"], self.email.sender)
        self.assertEqual(point.payload["subject"], self.email.subject)
        self.assertIn("date", point.payload)
        self.assertEqual(point.payload["category"], "lead")
        self.assertFalse(point.payload["is_read"])
        self.assertEqual(point.payload["folder"], "inbox")

        matches = vector_service.semantic_search(self.user.id, "project quote")
        self.assertEqual([email_id for email_id, _ in matches], [self.email.id])
        chunk_matches = vector_service.semantic_search(
            self.user.id,
            "project quote",
            include_chunks=True,
        )
        self.assertEqual(chunk_matches[0][0], self.email.id)
        self.assertIn("Please send a quote", chunk_matches[0][2])
        unread_matches = vector_service.semantic_search(
            self.user.id,
            "project quote",
            is_read=False,
        )
        read_matches = vector_service.semantic_search(
            self.user.id,
            "project quote",
            is_read=True,
        )
        self.assertEqual([email_id for email_id, _ in unread_matches], [self.email.id])
        self.assertEqual(read_matches, [])

    def test_changed_email_updates_existing_deterministic_vector_payload(self):
        with patch.object(vector_service, "_chunks", side_effect=lambda text: [text]):
            vector_service.index_emails(self.db, self.user)
            self.email.body = "The quote request has been updated."
            self.email.category = "transactional"
            self.email.is_read = True
            vector_service.index_emails(self.db, self.user)

        self.assertEqual(
            self.qdrant.count(vector_service.COLLECTION, exact=True).count,
            1,
        )
        point = self.qdrant.scroll(
            vector_service.COLLECTION,
            with_payload=True,
            with_vectors=False,
        )[0][0]
        self.assertEqual(point.payload["category"], "transactional")
        self.assertTrue(point.payload["is_read"])
        self.assertIn("updated", point.payload["chunk_text"])

    def test_delete_filters_do_not_remove_another_users_vectors(self):
        other_user = self.db.get(User, self.other_email.user_id)
        with patch.object(vector_service, "_chunks", side_effect=lambda text: [text]):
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

    def test_chunks_respect_token_budget_with_overlap_and_long_unbroken_tokens(self):
        class FakeTokenizer:
            def __init__(self):
                self.truncated = 128

            def no_truncation(self):
                self.truncated = False

            def enable_truncation(self, max_length):
                self.truncated = max_length

            def encode(self, text):
                offsets = [(0, 0)]
                for match in re.finditer(r"\S+", text):
                    for start in range(match.start(), match.end(), 10):
                        offsets.append((start, min(start + 10, match.end())))
                offsets.append((0, 0))
                ids = [0] * len(offsets)
                if self.truncated:
                    offsets = offsets[:self.truncated]
                    ids = ids[:self.truncated]
                return SimpleNamespace(ids=ids, offsets=offsets)

        model = SimpleNamespace(model=SimpleNamespace(tokenizer=FakeTokenizer()))
        with patch.object(vector_service, "_embedding_model", return_value=model):
            chunks = vector_service._chunks(("email " * 250) + ("x" * 2500))

        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(
                vector_service._token_count(FakeTokenizer(), chunk),
                vector_service.CHUNK_TOKEN_LIMIT,
            )
        self.assertTrue(
            set(chunks[0].split()[-2:]).intersection(chunks[1].split()[:2])
        )


if __name__ == "__main__":
    unittest.main()
