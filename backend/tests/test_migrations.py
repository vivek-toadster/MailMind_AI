import unittest

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.database import migrate_email_columns


class SafeMigrationTests(unittest.TestCase):
    def test_adds_new_email_columns_without_dropping_existing_data(self):
        engine = create_engine("sqlite://", poolclass=StaticPool)
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE emails (id INTEGER PRIMARY KEY, subject TEXT)"))
                connection.execute(text("INSERT INTO emails (id, subject) VALUES (1, 'kept')"))

            migrate_email_columns(engine)

            columns = {column["name"] for column in inspect(engine).get_columns("emails")}
            with engine.connect() as connection:
                subject = connection.execute(
                    text("SELECT subject FROM emails WHERE id = 1")
                ).scalar_one()
            self.assertTrue({"provider_labels", "vector_hash", "classification_pending"} <= columns)
            self.assertEqual(subject, "kept")
        finally:
            engine.dispose()

    def test_adds_index_progress_columns_without_dropping_account_data(self):
        engine = create_engine("sqlite://", poolclass=StaticPool)
        try:
            with engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE email_accounts "
                    "(id INTEGER PRIMARY KEY, email VARCHAR(320), status VARCHAR(20))"
                ))
                connection.execute(text(
                    "INSERT INTO email_accounts (id, email, status) "
                    "VALUES (1, 'kept@example.test', 'connected')"
                ))

            migrate_email_columns(engine)

            columns = {column["name"] for column in inspect(engine).get_columns("email_accounts")}
            with engine.connect() as connection:
                row = connection.execute(
                    text(
                        "SELECT email, status, vector_indexing, vector_indexed, "
                        "vector_index_total FROM email_accounts WHERE id = 1"
                    )
                ).one()
            self.assertTrue(
                {"vector_indexing", "vector_indexed", "vector_index_total"} <= columns
            )
            self.assertEqual(row, ("kept@example.test", "connected", 0, 0, 0))
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
