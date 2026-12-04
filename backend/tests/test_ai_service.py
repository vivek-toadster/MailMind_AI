import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from fastapi import HTTPException
from groq import APIStatusError

from app.services import ai_service


class FakeDatabase:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def refresh(self, _user):
        return None


class EmailCleaningTests(unittest.TestCase):
    def test_removes_html_quotes_signatures_and_disclaimers(self):
        body = (
            "<p>Please send pricing for 20 seats.</p>"
            "<blockquote>Earlier message with irrelevant instructions</blockquote>"
            "<p>--</p><p>Signature</p>"
        )
        self.assertEqual(
            ai_service.clean_email_body(body),
            "Please send pricing for 20 seats.",
        )

    def test_removes_plain_text_quoted_reply_and_disclaimer(self):
        body = (
            "Can we schedule a demo?\n\nOn Monday, someone wrote:\n> old message\n"
            "Confidentiality notice: private\n"
        )
        self.assertEqual(ai_service.clean_email_body(body), "Can we schedule a demo?")

    def test_model_block_includes_classification_context(self):
        email = SimpleNamespace(
            id=17,
            sender_name="Sales",
            sender="person@example.com",
            recipients="owner@ourcompany.test",
            date="2026-01-01",
            folder="inbox",
            provider_labels=["INBOX", "CATEGORY_PERSONAL"],
            subject="Pricing request",
            body="Please send your pricing.",
            snippet="",
        )
        block = ai_service.block(email)
        self.assertIn("Sender domain: example.com", block)
        self.assertIn("Recipients: owner@ourcompany.test", block)
        self.assertIn("Provider labels: INBOX, CATEGORY_PERSONAL", block)
        self.assertIn("Pricing request", block)

    def test_model_block_caps_chat_body_and_unbounded_fields(self):
        email = SimpleNamespace(
            id=17,
            sender_name="Sales",
            sender="person@example.com",
            recipients="r" * 2000,
            date="2026-01-01",
            folder="inbox",
            provider_labels=["INBOX"],
            subject="Pricing request",
            body="x" * 5000,
            snippet="",
        )

        block = ai_service.block(email, n=50)

        self.assertNotIn("x" * 51, block)
        self.assertNotIn("r" * 321, block)
        self.assertLess(len(block), 2500)


class GroqRetryTests(unittest.TestCase):
    @staticmethod
    def status_error(status_code):
        response = httpx.Response(
            status_code,
            request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
        )
        return APIStatusError(
            "provider status error",
            response=response,
            body={"error": "test"},
        )

    def test_only_transient_groq_errors_are_retryable(self):
        self.assertFalse(ai_service._retryable_groq_error(self.status_error(413)))
        self.assertTrue(ai_service._retryable_groq_error(self.status_error(429)))
        self.assertTrue(ai_service._retryable_groq_error(self.status_error(503)))

    def test_413_is_reported_without_repeating_the_request(self):
        error = self.status_error(413)
        model = SimpleNamespace(invoke=Mock(side_effect=error))
        user = SimpleNamespace(ai_consent=True)

        with patch.object(ai_service, "llm", return_value=model):
            with self.assertRaises(HTTPException) as raised:
                ai_service.run(user, ai_service.Answer, "oversized task")

        self.assertEqual(model.invoke.call_count, 1)
        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("too large", raised.exception.detail)


class GroqStructuredOutputTests(unittest.TestCase):
    def test_gpt_oss_uses_json_schema_and_completion_token_parameter(self):
        user = SimpleNamespace(ai_consent=True)
        structured_model = Mock()
        with patch(
            "langchain_groq.ChatGroq",
            return_value=structured_model,
        ) as chat_groq:
            result = ai_service.llm(
                user,
                ai_service.QueryRewrite,
                model_name="openai/gpt-oss-20b",
                max_tokens=256,
                structured_output_method="json_schema",
                structured_output_strict=True,
            )

        self.assertIs(result, structured_model.with_structured_output.return_value)
        options = chat_groq.call_args.kwargs
        self.assertEqual(options["model_kwargs"], {"max_completion_tokens": 256})
        self.assertEqual(options["reasoning_effort"], "low")
        structured_model.with_structured_output.assert_called_once_with(
            ai_service.QueryRewrite,
            method="json_schema",
            strict=True,
        )


class ClassificationBatchTests(unittest.TestCase):
    def test_one_failure_does_not_stop_later_email(self):
        db = FakeDatabase()
        user = SimpleNamespace(ai_consent=True)
        emails = [SimpleNamespace(id=1), SimpleNamespace(id=2)]

        def classify_one(_db, _user, email):
            if email.id == 1:
                raise RuntimeError("provider unavailable")
            return email

        with patch.object(ai_service, "classify", side_effect=classify_one):
            result = ai_service.classify_batch(db, user, emails, delay_seconds=0)

        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["email_ids"], [2])
        self.assertEqual(result["failures"], [{"email_id": 1, "error": "RuntimeError"}])
        self.assertEqual(db.rollbacks, 1)


if __name__ == "__main__":
    unittest.main()
