import hashlib
import json
import unittest
import re
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from qdrant_client import QdrantClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Account, Base, Email, User
from app.services import vector_service


class FakeTokenizer:
    def __init__(self):
        self.truncated = vector_service.MODEL_TOKEN_LIMIT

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
        self.tokenizer = FakeTokenizer()
        fake_model = SimpleNamespace(model=SimpleNamespace(tokenizer=self.tokenizer))
        self.embed_function = vector_service._embed
        self.patches = [
            patch.object(vector_service, "_client", return_value=self.qdrant),
            patch.object(vector_service, "_embedding_model", return_value=fake_model),
            patch.object(
                vector_service,
                "_embed",
                side_effect=lambda texts, *_args, **_kwargs: [
                    [0.1] * vector_service.MODEL_DIMENSION for _ in texts
                ],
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
        with patch.object(vector_service, "_chunks", side_effect=lambda text, *_args: [text]):
            first = vector_service.index_emails(self.db, self.user)
            second = vector_service.index_emails(self.db, self.user)
        count = self.qdrant.count(vector_service.COLLECTION, exact=True).count

        self.assertEqual(first["indexed"], 1)
        self.assertEqual(second["indexed"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(count, 2)
        points = self.qdrant.scroll(
            vector_service.COLLECTION,
            with_payload=True,
            with_vectors=False,
        )[0]
        header_point = next(point for point in points if point.payload["chunk_text"].startswith("Sender:"))
        body_point = next(point for point in points if point.payload["chunk_text"].startswith("Subject:"))
        self.assertIn("Date:", header_point.payload["chunk_text"])
        self.assertIn(f"Subject: {self.email.subject} | Sender: {self.email.sender}", body_point.payload["chunk_text"])
        for point in points:
            self.assertIn("chunk_text", point.payload)
            self.assertIn("chunk_index", point.payload)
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
        with patch.object(vector_service, "_chunks", side_effect=lambda text, *_args: [text]):
            vector_service.index_emails(self.db, self.user)
            self.email.body = "The quote request has been updated."
            self.email.category = "transactional"
            self.email.is_read = True
            vector_service.index_emails(self.db, self.user)

        self.assertEqual(
            self.qdrant.count(vector_service.COLLECTION, exact=True).count,
            2,
        )
        points = self.qdrant.scroll(
            vector_service.COLLECTION,
            with_payload=True,
            with_vectors=False,
        )[0]
        body_point = next(point for point in points if point.payload["chunk_text"].startswith("Subject:"))
        self.assertEqual(body_point.payload["category"], "transactional")
        self.assertTrue(body_point.payload["is_read"])
        self.assertIn("updated", body_point.payload["chunk_text"])

    def test_existing_document_hash_is_invalidated_by_chunk_format_change(self):
        header = (
            f"Sender: {self.email.sender}\n"
            f"Subject: {self.email.subject}\n"
            f"Date: 2026-01-01T00:00:00+00:00"
        )
        old_content = f"{header}\n\n{self.email.body}".strip()
        old_hash = hashlib.sha256(
            json.dumps(
                {"content": old_content, "model": vector_service.MODEL_NAME},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        self.email.vector_hash = old_hash
        self.db.commit()

        with patch.object(vector_service, "_chunks", side_effect=lambda text, *_args: [text]):
            result = vector_service.index_emails(self.db, self.user)

        self.assertEqual(result["indexed"], 1)
        self.assertEqual(result["skipped"], 0)

    def test_delete_filters_do_not_remove_another_users_vectors(self):
        other_user = self.db.get(User, self.other_email.user_id)
        with patch.object(vector_service, "_chunks", side_effect=lambda text, *_args: [text]):
            vector_service.index_emails(self.db, self.user)
            vector_service.index_emails(self.db, other_user)

        vector_service.delete_vectors(self.user.id, account_id=self.account.id)

        remaining = self.qdrant.scroll(
            vector_service.COLLECTION,
            with_payload=True,
            with_vectors=False,
        )[0]
        self.assertEqual(len(remaining), 2)
        self.assertTrue(all(point.payload["user_id"] == other_user.id for point in remaining))

    def test_chunks_respect_token_budget_with_overlap_and_long_unbroken_tokens(self):
        model = SimpleNamespace(model=SimpleNamespace(tokenizer=FakeTokenizer()))
        with patch.object(vector_service, "_embedding_model", return_value=model):
            chunks = vector_service._chunks(("email " * 1200) + ("x" * 6000))

        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(
                vector_service._token_count(FakeTokenizer(), chunk),
                vector_service.CHUNK_TOKEN_LIMIT,
            )
        self.assertTrue(
            set(chunks[0].split()[-2:]).intersection(chunks[1].split()[:2])
        )

    def test_each_body_chunk_repeats_subject_and_sender_within_token_limit(self):
        header = "Subject: Project quote | Sender: sender@example.test"
        with patch.object(
            vector_service,
            "_embedding_model",
            return_value=SimpleNamespace(model=SimpleNamespace(tokenizer=FakeTokenizer())),
        ):
            chunks = vector_service._body_chunks_with_header(
                ("Please send a detailed quote. " * 300) + ("x" * 2500),
                header,
            )

        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertTrue(chunk.startswith(header + " "))
            self.assertLessEqual(
                vector_service._token_count(FakeTokenizer(), chunk),
                vector_service.CHUNK_TOKEN_LIMIT,
            )

    def test_e5_embedding_uses_query_and_passage_prefixes(self):
        class FakeVector:
            def tolist(self):
                return [0.0] * vector_service.MODEL_DIMENSION

        model = SimpleNamespace(
            embed=Mock(
                side_effect=lambda texts, batch_size: [FakeVector() for _ in texts]
            )
        )
        with patch.object(vector_service, "_embedding_model", return_value=model):
            passage_vectors = self.embed_function(["email content"])
            query_vectors = self.embed_function(["question"], query=True)

        self.assertEqual(len(passage_vectors[0]), vector_service.MODEL_DIMENSION)
        self.assertEqual(len(query_vectors[0]), vector_service.MODEL_DIMENSION)
        self.assertEqual(model.embed.call_args_list[0].args[0], ["passage: email content"])
        self.assertEqual(model.embed.call_args_list[1].args[0], ["query: question"])

    def test_semantic_search_uses_configured_threshold_and_drops_lower_scores(self):
        client = SimpleNamespace(
            collection_exists=Mock(return_value=True),
            query_points=Mock(
                return_value=SimpleNamespace(
                    points=[
                        SimpleNamespace(
                            payload={"email_id": self.email.id, "chunk_text": "relevant"},
                            score=0.72,
                        ),
                        SimpleNamespace(
                            payload={"email_id": self.other_email.id, "chunk_text": "weak"},
                            score=0.41,
                        ),
                    ]
                )
            ),
        )
        with (
            patch.object(vector_service, "_client", return_value=client),
            patch.object(vector_service.settings, "vector_score_threshold", 0.5),
        ):
            matches = vector_service.semantic_search(
                self.user.id,
                "project quote",
                include_chunks=True,
            )

        self.assertEqual(matches, [(self.email.id, 0.72, "relevant", None)])
        self.assertEqual(client.query_points.call_args.kwargs["score_threshold"], 0.5)

    def test_semantic_search_returns_top_three_chunks_in_document_order(self):
        points = [
            SimpleNamespace(
                payload={
                    "email_id": self.email.id,
                    "chunk_index": chunk_index,
                    "chunk_text": f"chunk-{chunk_index}",
                },
                score=score,
            )
            for chunk_index, score in ((6, 0.98), (1, 0.85), (4, 0.94), (2, 0.90))
        ]
        client = SimpleNamespace(
            collection_exists=Mock(return_value=True),
            query_points=Mock(return_value=SimpleNamespace(points=points)),
        )
        with patch.object(vector_service, "_client", return_value=client):
            matches = vector_service.semantic_search(
                self.user.id,
                "project quote",
                include_chunks=True,
                limit=20,
            )

        self.assertEqual(
            matches,
            [
                (self.email.id, 0.90, "chunk-2", 2),
                (self.email.id, 0.94, "chunk-4", 4),
                (self.email.id, 0.98, "chunk-6", 6),
            ],
        )
        self.assertEqual(client.query_points.call_args.kwargs["limit"], 60)


if __name__ == "__main__":
    unittest.main()
