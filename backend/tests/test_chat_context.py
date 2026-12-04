import asyncio
import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import routes
from app.database import Account, Base, Email, User


class ChatContextTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        self.db = self.Session()
        self.user = User(
            email="chat@example.test",
            password="hashed",
            ai_consent=True,
        )
        self.db.add(self.user)
        self.db.commit()
        self.account = Account(
            user_id=self.user.id,
            provider="gmail",
            email="chat@example.test",
            token="encrypted",
        )
        self.db.add(self.account)
        self.db.flush()
        emails = [
            Email(
                user_id=self.user.id,
                account_id=self.account.id,
                provider_id=f"message-{index}",
                sender="sender@example.test",
                subject=f"Subject {index}",
                body=f"Body {index} " + ("x" * 2000),
                date=datetime(2026, 1, index + 1),
                folder="inbox",
                category="general",
            )
            for index in range(8)
        ]
        self.db.add_all(emails)
        self.db.commit()
        self.email_ids = [email.id for email in emails]

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_chat_sends_more_than_five_bounded_relevant_records_to_groq(self):
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Summary", email_ids=[self.email_ids[0]])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[
                    (email_id, 1.0, f"Relevant excerpt for {email_id}")
                    for email_id in self.email_ids
                ],
            ),
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="summarize these messages"),
                u=self.user,
                db=self.db,
            )

        task = captured["task"]
        self.assertGreater(routes.CHAT_MAX_EMAILS, 5)
        self.assertEqual(task.count("<email id="), len(self.email_ids))
        self.assertIn(f"<email id={self.email_ids[0]}>", task)
        self.assertIn(f"<email id={self.email_ids[5]}>", task)
        self.assertIn(f"Relevant excerpt for {self.email_ids[0]}", task)
        self.assertNotIn("x" * (routes.CHAT_EMAIL_BODY_CHARS + 1), task)
        self.assertTrue(result["answer"].startswith("Summary"))
        self.assertEqual(result["retrieval"]["sources_sent"], len(self.email_ids))

    def test_statistics_use_postgres_without_vector_search(self):
        for email in self.db.scalars(
            select(Email).order_by(Email.id).limit(2)
        ):
            email.is_read = False
        self.db.commit()

        with (
            patch.object(routes.vector_service, "semantic_search") as semantic_search,
            patch.object(
                routes.ai_service,
                "run",
                return_value=SimpleNamespace(answer="2 unread", email_ids=[]),
            ) as run,
        ):
            result = routes.chat(
                routes.Chat(question="How many unread emails?"),
                u=self.user,
                db=self.db,
            )

        semantic_search.assert_not_called()
        self.assertEqual(result["statistics"]["unread"], 2)
        self.assertEqual(result["references"], [])
        self.assertIn('"unread": 2', run.call_args.args[2])

    def test_question_filters_apply_to_sql_and_vector_search(self):
        target = self.db.get(Email, self.email_ids[0])
        target.category = "lead"
        target.is_read = False
        self.db.commit()

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[(target.id, 0.9)],
            ) as semantic_search,
            patch.object(
                routes.ai_service,
                "run",
                return_value=SimpleNamespace(answer="Found it", email_ids=[target.id]),
            ),
        ):
            result = routes.chat(
                routes.Chat(
                    question=(
                        "Show unread leads from sender@example.test on 2026-01-01 "
                        "in account chat@example.test"
                    )
                ),
                u=self.user,
                db=self.db,
            )

        search_filters = semantic_search.call_args.kwargs
        self.assertEqual(search_filters["account_id"], self.account.id)
        self.assertEqual(search_filters["category"], "lead")
        self.assertEqual(search_filters["sender"], ["sender@example.test"])
        self.assertIs(search_filters["is_read"], False)
        self.assertEqual(search_filters["start"], datetime(2026, 1, 1, tzinfo=routes.timezone.utc))
        self.assertEqual(search_filters["end"], datetime(2026, 1, 2, tzinfo=routes.timezone.utc))
        self.assertEqual([item["id"] for item in result["references"]], [target.id])

    def test_vector_failure_falls_back_to_keyword_search_with_warning(self):
        target = self.db.get(Email, self.email_ids[0])
        target.subject = "Project quote"
        self.db.commit()

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                side_effect=RuntimeError("Qdrant unavailable"),
            ),
            patch.object(
                routes.ai_service,
                "run",
                return_value=SimpleNamespace(answer="Found it", email_ids=[target.id]),
            ),
        ):
            result = routes.chat(
                routes.Chat(question="Tell me about project quote details"),
                u=self.user,
                db=self.db,
            )

        self.assertEqual(result["retrieval"]["mode"], "keyword_fallback")
        self.assertGreater(result["retrieval"]["keyword_matches"], 0)
        self.assertIn("Vector search failed", result["retrieval_warning"])
        self.assertEqual([item["id"] for item in result["references"]], [target.id])

    def test_vector_failure_without_keyword_evidence_returns_clear_service_error(self):
        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                side_effect=RuntimeError("Qdrant unavailable"),
            ),
            patch.object(routes.ai_service, "run") as run,
        ):
            with self.assertRaises(routes.HTTPException) as raised:
                routes.chat(
                    routes.Chat(question="Tell me more"),
                    u=self.user,
                    db=self.db,
                )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("Qdrant connectivity", raised.exception.detail)
        run.assert_not_called()

    def test_chat_stream_emits_answer_metadata_and_cited_references(self):
        target = self.db.get(Email, self.email_ids[0])

        async def response_text(response):
            return "".join([part async for part in response.body_iterator])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[(target.id, 0.9, "The relevant offer")],
            ),
            patch.object(
                routes.ai_service,
                "stream_text",
                return_value=iter(["A relevant offer ", f"[#{target.id}]."]),
            ),
        ):
            response = routes.chat(
                routes.Chat(question="Tell me about the offer", stream=True),
                u=self.user,
                db=self.db,
            )
            body = asyncio.run(response_text(response))

        self.assertEqual(response.media_type, "text/event-stream")
        events = [
            json.loads(line[6:])
            for line in body.splitlines()
            if line.startswith("data: ")
        ]
        self.assertEqual(events[0]["type"], "meta")
        self.assertEqual(events[1], {"type": "delta", "text": "A relevant offer "})
        self.assertEqual(events[2]["type"], "delta")
        self.assertEqual(events[-1]["type"], "done")
        self.assertIn("A relevant offer", events[-1]["answer"])
        self.assertEqual([item["id"] for item in events[-1]["references"]], [target.id])

    def test_chat_stream_reports_provider_failure_as_sse_error(self):
        target = self.db.get(Email, self.email_ids[0])

        async def response_text(response):
            return "".join([part async for part in response.body_iterator])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[(target.id, 0.9, "The relevant offer")],
            ),
            patch.object(
                routes.ai_service,
                "stream_text",
                side_effect=routes.HTTPException(502, "Groq rate limit reached"),
            ),
        ):
            response = routes.chat(
                routes.Chat(question="Tell me about the offer", stream=True),
                u=self.user,
                db=self.db,
            )
            body = asyncio.run(response_text(response))

        self.assertIn('"type": "error"', body)
        self.assertIn("Groq rate limit reached", body)

    def test_accounts_response_exposes_embedding_progress(self):
        self.account.vector_indexing = True
        self.account.vector_indexed = 7
        self.account.vector_index_total = 19
        self.db.commit()

        result = routes.accounts(u=self.user, db=self.db)

        self.assertEqual(
            result[0]["indexing"],
            {"running": True, "indexed": 7, "total": 19},
        )


if __name__ == "__main__":
    unittest.main()
