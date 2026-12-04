import asyncio
import json
import re
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql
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
        self.rewrite_function = routes._rewrite_chat_query
        self.rewrite_patch = patch.object(
            routes,
            "_rewrite_chat_query",
            return_value=SimpleNamespace(
                english_query="search emails",
                hindi_query="ईमेल खोजें",
                keywords=["project"],
            ),
        )
        self.rewrite_patch.start()
        self.rerank_patch = patch.object(
            routes.vector_service,
            "rerank",
            side_effect=lambda _query, documents: [1.0] * len(documents),
        )
        self.rerank_patch.start()

    def tearDown(self):
        self.rerank_patch.stop()
        self.rewrite_patch.stop()
        self.db.close()
        self.engine.dispose()

    def test_query_rewrite_uses_compact_structured_groq_model(self):
        rewrite = SimpleNamespace(
            standalone_question="Find launch emails",
            english_query="Find launch emails",
            hindi_query="लॉन्च ईमेल खोजें",
            keywords=["launch"],
        )
        history = [
            routes.ChatHistoryMessage(role="user", content="Find emails about launch"),
            routes.ChatHistoryMessage(role="assistant", content="I found two."),
        ]
        with patch.object(routes.ai_service, "run", return_value=rewrite) as run:
            result = self.rewrite_function(
                self.user,
                "launch wali mail dikhao",
                history,
            )

        self.assertIs(result, rewrite)
        self.assertIs(run.call_args.args[1], routes.ai_service.QueryRewrite)
        self.assertEqual(run.call_args.kwargs["model_name"], routes.settings.groq_query_model)
        self.assertEqual(run.call_args.kwargs["max_tokens"], 512)
        self.assertEqual(run.call_args.kwargs["structured_output_method"], "json_schema")
        self.assertIs(run.call_args.kwargs["structured_output_strict"], True)
        self.assertIn("Find emails about launch", run.call_args.args[2])
        self.assertIn("launch wali mail dikhao", run.call_args.args[2])

    def test_follow_up_standalone_question_drives_filters_and_final_prompt(self):
        target = self.db.get(Email, self.email_ids[0])
        target.is_read = False
        self.db.commit()
        rewrite = SimpleNamespace(
            standalone_question="Show unread project messages from sender@example.test",
            english_query="Unread project messages from sender@example.test",
            hindi_query="प्रोजेक्ट के अपठित संदेश sender@example.test से",
            keywords=["project"],
        )
        history = [
            routes.ChatHistoryMessage(
                role="user",
                content="Show me project messages from sender@example.test",
            ),
            routes.ChatHistoryMessage(role="assistant", content="I found the messages."),
        ]
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Found it", email_ids=[target.id])

        with (
            patch.object(routes, "_rewrite_chat_query", return_value=rewrite) as rewrite_call,
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[(target.id, 0.9, "Project evidence", 0)],
            ) as semantic_search,
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="What about unread ones?", history=history),
                u=self.user,
                db=self.db,
            )

        rewrite_call.assert_called_once_with(
            self.user,
            "What about unread ones?",
            history,
        )
        self.assertEqual(semantic_search.call_count, 2)
        self.assertTrue(all(call.kwargs["is_read"] is False for call in semantic_search.call_args_list))
        self.assertTrue(all(
            call.kwargs["sender"] == ["sender@example.test"]
            for call in semantic_search.call_args_list
        ))
        self.assertIn("Question: What about unread ones?", captured["task"])
        self.assertIn(
            "Standalone question for mailbox search: "
            "Show unread project messages from sender@example.test",
            captured["task"],
        )
        self.assertIn("Conversation history (context only; not evidence)", captured["task"])
        self.assertEqual(result["references"][0]["id"], target.id)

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

    def test_chat_sends_top_three_chunks_per_email_in_document_order(self):
        target_id = self.email_ids[0]
        chunks = [
            (target_id, 0.80, "Chunk 2: lower-ranked body detail", 2),
            (target_id, 0.95, "Chunk 0: first body detail", 0),
            (target_id, 0.90, "Chunk 1: second body detail", 1),
            (target_id, 0.99, "Chunk 3: fourth body detail", 3),
        ]
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Summary", email_ids=[target_id])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=chunks,
            ),
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="What details are in this email?"),
                u=self.user,
                db=self.db,
            )

        task = captured["task"]
        first = task.index("Chunk 0: first body detail")
        second = task.index("Chunk 1: second body detail")
        third = task.index("Chunk 3: fourth body detail")
        self.assertLess(first, second)
        self.assertLess(second, third)
        self.assertNotIn("Chunk 2: lower-ranked body detail", task)
        self.assertEqual(result["retrieval"]["sources_sent"], 1)

    def test_read_specific_email_sends_cleaned_body_up_to_four_thousand_chars(self):
        target_id = self.email_ids[0]
        target = self.db.get(Email, target_id)
        target.is_read = False
        target.body = "BODY_START " + ("bodyword " * 600) + "BODY_END"
        self.db.commit()
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Read", email_ids=[target_id])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[
                    (target_id, 0.9, "Matching chunk", 0),
                    (target_id, 0.8, "Another matching chunk", 1),
                ],
            ) as semantic_search,
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="Read the email from sender@example.test"),
                u=self.user,
                db=self.db,
            )

        task = captured["task"]
        self.assertEqual(task.count("<email id="), 1)
        self.assertIn("BODY_START", task)
        self.assertNotIn("BODY_END", task)
        self.assertTrue(all(
            call.kwargs["is_read"] is None
            for call in semantic_search.call_args_list
        ))
        self.assertLessEqual(
            len(task.split("Evidence: ", 1)[1].split("</email>", 1)[0]),
            routes.CHAT_FULL_EMAIL_BODY_CHARS + 3,
        )
        self.assertEqual(result["retrieval"]["sources_sent"], 1)

    def test_multi_chunk_context_stays_within_existing_character_budget(self):
        results = [
            (
                email_id,
                0.9 - chunk_index / 100,
                f"Email {email_id} chunk {chunk_index} " + ("x" * 420),
                chunk_index,
            )
            for email_id in self.email_ids
            for chunk_index in range(3)
        ]
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Summary", email_ids=self.email_ids)

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=results,
            ),
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            routes.chat(
                routes.Chat(question="Give details across these emails"),
                u=self.user,
                db=self.db,
            )

        email_blocks = re.findall(
            r"<email id=.*?</email>",
            captured["task"],
            flags=re.DOTALL,
        )
        self.assertLessEqual(
            sum(map(len, email_blocks)),
            routes.CHAT_CONTEXT_CHAR_BUDGET,
        )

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
        routes._rewrite_chat_query.assert_not_called()

    def test_sqlite_keyword_search_ranks_subject_above_body_not_by_date(self):
        subject_match = self.db.get(Email, self.email_ids[0])
        body_match = self.db.get(Email, self.email_ids[-1])
        subject_match.subject = "Project proposal"
        body_match.body = "Details about the project"
        self.db.commit()

        results = routes._keyword_search_ids(
            self.db,
            [Email.user_id == self.user.id],
            ["project"],
        )

        self.assertEqual(results, [subject_match.id, body_match.id])

    def test_postgresql_keyword_search_uses_ranked_full_text_query(self):
        predicate, rank = routes._keyword_search_parts(
            ["project", "quote"],
            "postgresql",
        )
        statement = select(Email.id).where(predicate).order_by(rank.desc())
        sql = str(statement.compile(dialect=postgresql.dialect()))

        self.assertIn("to_tsvector", sql)
        self.assertIn("websearch_to_tsquery", sql)
        self.assertIn("ts_rank_cd", sql)
        self.assertIn("@@", sql)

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

        self.assertEqual(semantic_search.call_count, 2)
        self.assertEqual(
            [call.kwargs["query"] for call in semantic_search.call_args_list],
            ["search emails", "ईमेल खोजें"],
        )
        search_filters = semantic_search.call_args.kwargs
        self.assertEqual(search_filters["account_id"], self.account.id)
        self.assertEqual(search_filters["category"], "lead")
        self.assertEqual(search_filters["sender"], ["sender@example.test"])
        self.assertIs(search_filters["is_read"], False)
        self.assertEqual(search_filters["start"], datetime(2026, 1, 1, tzinfo=routes.timezone.utc))
        self.assertEqual(search_filters["end"], datetime(2026, 1, 2, tzinfo=routes.timezone.utc))
        self.assertEqual([item["id"] for item in result["references"]], [target.id])

    def test_rewritten_keywords_and_bilingual_vector_results_use_rrf(self):
        english_only = self.db.get(Email, self.email_ids[0])
        keyword_match = self.db.get(Email, self.email_ids[1])
        bilingual_match = self.db.get(Email, self.email_ids[2])
        english_only.subject = "Launch plan"
        keyword_match.subject = "Launch alpha"
        bilingual_match.subject = "Launch proposal"
        self.db.commit()
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Found it", email_ids=[keyword_match.id])

        def semantic_results(**kwargs):
            if kwargs["query"] == "Find launch plans":
                return [
                    (english_only.id, 0.95, "English result"),
                    (bilingual_match.id, 0.80, "English overlap"),
                ]
            return [
                (keyword_match.id, 0.93, "Hindi result"),
                (bilingual_match.id, 0.85, "Hindi overlap"),
            ]

        with (
            patch.object(
                routes,
                "_rewrite_chat_query",
                return_value=SimpleNamespace(
                    english_query="Find launch plans",
                    hindi_query="लॉन्च योजनाएं खोजें",
                    keywords=["alpha"],
                ),
            ) as rewrite,
            patch.object(
                routes.vector_service,
                "semantic_search",
                side_effect=semantic_results,
            ) as semantic_search,
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="kal ka naya sandesh batao"),
                u=self.user,
                db=self.db,
            )

        rewrite.assert_called_once_with(
            self.user,
            "kal ka naya sandesh batao",
            [],
        )
        self.assertEqual(
            [call.kwargs["query"] for call in semantic_search.call_args_list],
            ["Find launch plans", "लॉन्च योजनाएं खोजें"],
        )
        self.assertEqual(result["retrieval"]["semantic_matches"], 3)
        task = captured["task"]
        self.assertIn("Question: kal ka naya sandesh batao", task)
        self.assertLess(
            task.index(f"<email id={keyword_match.id}>"),
            task.index(f"<email id={bilingual_match.id}>"),
        )
        self.assertEqual([item["id"] for item in result["references"]], [keyword_match.id])

    def test_no_vector_results_passing_threshold_skip_reranking_and_groq(self):
        target = self.db.get(Email, self.email_ids[0])
        target.subject = "Project alpha"
        self.db.commit()

        with (
            patch.object(routes.vector_service, "semantic_search", return_value=[]),
            patch.object(routes.ai_service, "run") as run,
        ):
            result = routes.chat(
                routes.Chat(question="Tell me about project alpha"),
                u=self.user,
                db=self.db,
            )

        self.assertEqual(result["answer"], "not found")
        self.assertGreater(result["retrieval"]["keyword_matches"], 0)
        self.assertIn("relevance threshold", result["retrieval_warning"])
        routes.vector_service.rerank.assert_not_called()
        run.assert_not_called()

    def test_fused_candidates_are_reranked_and_limited_to_eight(self):
        extra_emails = [
            Email(
                user_id=self.user.id,
                account_id=self.account.id,
                provider_id=f"extra-{index}",
                sender="sender@example.test",
                subject=f"Extra subject {index}",
                body=f"Extra body {index}",
                date=datetime(2026, 2, index + 1),
                folder="inbox",
                category="general",
            )
            for index in range(2)
        ]
        self.db.add_all(extra_emails)
        self.db.commit()
        email_ids = [*self.email_ids, *(email.id for email in extra_emails)]
        captured = {}

        def fake_rerank(query, documents):
            captured["query"] = query
            captured["document_count"] = len(documents)
            return [float(index) for index in range(len(documents))]

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Found it", email_ids=[email_ids[-1]])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[
                    (email_id, 0.9 - index / 100, f"Relevant excerpt {email_id}")
                    for index, email_id in enumerate(email_ids)
                ],
            ),
            patch.object(
                routes.vector_service,
                "rerank",
                side_effect=fake_rerank,
            ) as rerank,
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="Summarize these emails"),
                u=self.user,
                db=self.db,
            )

        self.assertEqual(rerank.call_count, 1)
        self.assertEqual(captured["query"], "search emails")
        self.assertEqual(captured["document_count"], 10)
        self.assertEqual(captured["task"].count("<email id="), 8)
        self.assertLess(
            captured["task"].index(f"<email id={email_ids[-1]}>"),
            captured["task"].index(f"<email id={email_ids[-2]}>"),
        )
        self.assertNotIn(f"<email id={email_ids[0]}>", captured["task"])
        self.assertEqual(result["retrieval"]["sources_sent"], 8)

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
