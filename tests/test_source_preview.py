import asyncio
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from starlette.requests import Request

from app.main import add_source, app, preview_source


class SourcePreviewTests(unittest.TestCase):
    def setUp(self):
        self.user = SimpleNamespace(id=uuid.uuid4(), email="user@example.test")
        self.request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/sources/preview",
                "headers": [],
                "query_string": b"",
                "server": ("testserver", 80),
                "client": ("testclient", 1234),
                "scheme": "http",
                "app": app,
            }
        )

    def test_confirmed_source_is_saved_with_a_silent_baseline(self):
        url = "https://example.org/scholarships"
        snapshot = {
            "hash": "baseline-hash",
            "clean_text": "Initial page content",
        }

        class FakeSession:
            def __init__(self):
                self.added = []
                self.commits = 0

            def add(self, value):
                self.added.append(value)

            async def commit(self):
                self.commits += 1

        session = FakeSession()
        with (
            patch("app.main.fetch_source", return_value=snapshot) as fetch_source,
            patch("app.main.send_email") as send_email,
        ):
            response = asyncio.run(
                add_source(
                    self.request,
                    name="Scholarships",
                    url=url,
                    keywords="deadline",
                    user=self.user,
                    session=session,
                )
            )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/sources")
        self.assertEqual(session.commits, 1)
        self.assertEqual(len(session.added), 1)
        self.assertEqual(session.added[0].last_hash, "baseline-hash")
        self.assertEqual(session.added[0].last_content, "Initial page content")
        self.assertIsNotNone(session.added[0].last_checked)
        fetch_source.assert_called_once_with(url)
        send_email.assert_not_called()

    def test_preview_renders_source_details_and_confirmation(self):
        url = "https://example.org/scholarships"
        preview = {
            "url": url,
            "kind": "html",
            "feed_url": None,
            "clean_text": "Applications are open.",
            "items": [],
        }
        with patch("app.main.fetch_source", return_value=preview) as fetch_source:
            response = asyncio.run(
                preview_source(
                    self.request,
                    name="Scholarships",
                    url=url,
                    keywords="deadline",
                    user=self.user,
                )
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        body = response.body.decode("utf-8")
        self.assertIn("Applications are open.", body)
        self.assertIn("Add this source", body)
        self.assertIn('action="/sources"', body)
        fetch_source.assert_called_once_with(url)

    def test_invalid_url_shows_html_error_without_fetching(self):
        with patch("app.main.fetch_source") as fetch_source:
            response = asyncio.run(
                preview_source(
                    self.request,
                    name="Other source",
                    url="http://example.com/scholarships",
                    keywords="",
                    user=self.user,
                )
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("Use a public HTTPS page URL", response.body.decode("utf-8"))
        fetch_source.assert_not_called()

    def test_private_ip_url_is_rejected_without_fetching(self):
        with patch("app.main.fetch_source") as fetch_source:
            response = asyncio.run(
                preview_source(
                    self.request,
                    name="Local source",
                    url="https://127.0.0.1/private",
                    keywords="",
                    user=self.user,
                )
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Private and local network addresses", response.body.decode("utf-8"))
        fetch_source.assert_not_called()

if __name__ == "__main__":
    unittest.main()
