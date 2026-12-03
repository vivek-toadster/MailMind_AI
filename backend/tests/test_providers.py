import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.integrations import providers


class ProviderPaginationTests(unittest.TestCase):
    def test_gmail_fetch_follows_every_page(self):
        account = SimpleNamespace(provider="gmail")
        db = object()
        pages = [
            {"messages": [{"id": "message-1"}], "nextPageToken": "next-page"},
            {"messages": [{"id": "message-2"}]},
        ]
        detail = {
            "payload": {
                "headers": [
                    {"name": "From", "value": "Sender <sender@example.test>"},
                    {"name": "To", "value": "Owner <owner@example.test>"},
                    {"name": "Subject", "value": "Hello"},
                ],
                "mimeType": "text/plain",
                "body": {"data": "SGVsbG8"},
            },
            "internalDate": "1767225600000",
            "labelIds": ["INBOX"],
        }
        listing_calls = []

        def fake_call(_db, _account, method, url, **kwargs):
            if url == providers.GMAIL + "/messages":
                listing_calls.append(kwargs["params"])
                return pages[len(listing_calls) - 1]
            return detail

        with patch.object(providers, "call", side_effect=fake_call):
            results = list(providers.fetch(db, account))

        self.assertEqual([provider_id for provider_id, _ in results], ["message-1", "message-2"])
        self.assertEqual(listing_calls[0]["maxResults"], 100)
        self.assertEqual(listing_calls[1]["pageToken"], "next-page")
        self.assertEqual(results[0][1]["provider_labels"], ["INBOX"])


if __name__ == "__main__":
    unittest.main()
