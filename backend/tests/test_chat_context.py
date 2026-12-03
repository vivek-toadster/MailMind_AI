import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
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

    def test_chat_sends_only_five_bounded_email_records_to_groq(self):
        captured = {}

        def fake_run(_user, _schema, task, **_kwargs):
            captured["task"] = task
            return SimpleNamespace(answer="Summary", email_ids=[self.email_ids[0]])

        with (
            patch.object(
                routes.vector_service,
                "semantic_search",
                return_value=[(email_id, 1.0) for email_id in self.email_ids],
            ),
            patch.object(routes.ai_service, "run", side_effect=fake_run),
        ):
            result = routes.chat(
                routes.Chat(question="summarize these messages"),
                u=self.user,
                db=self.db,
            )

        task = captured["task"]
        self.assertEqual(task.count("<email id="), routes.CHAT_MAX_EMAILS)
        self.assertIn(f"<email id={self.email_ids[0]}>", task)
        self.assertNotIn(f"<email id={self.email_ids[5]}>", task)
        self.assertNotIn("x" * (routes.CHAT_EMAIL_BODY_CHARS + 1), task)
        self.assertTrue(result["answer"].startswith("Summary"))


if __name__ == "__main__":
    unittest.main()
