import asyncio
import hashlib
import unittest
import uuid
from unittest.mock import patch
from types import SimpleNamespace

from app.check_sources import added_lines, check_one_source, matching_new_lines
from app.db import async_database_url
from app.models import Item, Notification


class FakeSession:
    def __init__(self, existing_item_id=None):
        self.added = []
        self.commits = 0
        self.existing_item_id = existing_item_id

    def add(self, value):
        if isinstance(value, Item) and value.id is None:
            value.id = uuid.uuid4()
        if isinstance(value, Notification) and value.id is None:
            value.id = uuid.uuid4()
        self.added.append(value)

    async def execute(self, statement):
        items = {value.id: value for value in self.added if isinstance(value, Item)}
        pending = [
            (notification, items[notification.item_id])
            for notification in self.added
            if isinstance(notification, Notification)
            and notification.sent_at is None
            and notification.item_id in items
        ]
        return FakeResult(pending)

    async def scalar(self, statement):
        return self.existing_item_id

    async def flush(self):
        return None

    async def commit(self):
        self.commits += 1


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


def make_source(**overrides):
    values = {
        "id": uuid.uuid4(),
        "user_id": uuid.uuid4(),
        "name": "Scholarships",
        "url": "https://erasmus-plus.ec.europa.eu/scholarships",
        "keywords": "",
        "last_hash": None,
        "last_content": None,
        "last_checked": None,
        "last_error": None,
        "last_error_email_sent_at": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class ChangeDetectionTests(unittest.TestCase):
    def test_async_database_url_accepts_standard_postgresql_urls(self):
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://user:pass@host/db"}, clear=False):
            self.assertEqual(
                async_database_url(),
                "postgresql+asyncpg://user:pass@host/db",
            )

        with patch.dict("os.environ", {"DATABASE_URL": "postgres://user:pass@host/db"}, clear=False):
            self.assertEqual(
                async_database_url(),
                "postgresql+asyncpg://user:pass@host/db",
            )

    def test_diff_returns_only_added_lines(self):
        self.assertEqual(
            added_lines("Existing\nRemoved", "Existing\nAdded"),
            ["Added"],
        )

    def test_change_without_keywords_includes_removed_text(self):
        source = make_source(
            last_hash="old-hash",
            last_content="Removed detail",
        )
        session = FakeSession()
        emails = []
        email_commit_counts = []
        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: {"hash": "new-hash", "clean_text": "Replacement detail"},
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(result, "alerted")
        self.assertEqual(len(emails), 1)
        self.assertIn("-Removed detail", emails[0][3])
        self.assertIn("+Replacement detail", emails[0][3])

    def test_keywords_match_case_insensitively_and_accept_commas_or_newlines(self):
        self.assertEqual(
            matching_new_lines(
                ["A new deadline is published", "General update"],
                "scholarship,\nDEADLINE",
            ),
            ["A new deadline is published"],
        )

    def test_first_check_saves_baseline_without_email(self):
        source = make_source()
        session = FakeSession()
        emails = []
        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: {"hash": "first-hash", "clean_text": "Initial page"},
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(result, "baseline")
        self.assertEqual(source.last_hash, "first-hash")
        self.assertEqual(source.last_content, "Initial page")
        self.assertEqual(emails, [])
        self.assertEqual(session.commits, 1)

    def test_source_error_emails_once_until_a_successful_fetch(self):
        source = make_source()
        session = FakeSession()
        emails = []

        def fail_fetch(_):
            raise RuntimeError("DNS lookup failed")

        first_result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=fail_fetch,
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(first_result, "source_error")
        self.assertEqual(source.last_error, "DNS lookup failed")
        self.assertIsNotNone(source.last_error_email_sent_at)
        self.assertEqual(len(emails), 1)
        self.assertIn("DNS lookup failed", emails[0][3])
        self.assertIn("Sorry, we couldn't access", emails[0][3])

        second_result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=fail_fetch,
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(second_result, "source_error")
        self.assertEqual(len(emails), 1)

        recovery_result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: {"hash": "baseline-hash", "clean_text": "Page content"},
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(recovery_result, "baseline")
        self.assertIsNone(source.last_error)
        self.assertIsNone(source.last_error_email_sent_at)

        next_outage_result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=fail_fetch,
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(next_outage_result, "source_error")
        self.assertEqual(len(emails), 2)

    def test_failed_source_error_email_remains_pending_for_retry(self):
        source = make_source()
        session = FakeSession()

        def fail_fetch(_):
            raise RuntimeError("Connection timed out")

        def fail_email(*args):
            raise RuntimeError("Email delivery failed")

        with self.assertRaisesRegex(RuntimeError, "Email delivery failed"):
            asyncio.run(
                check_one_source(
                    source,
                    "user@example.test",
                    session,
                    fetcher=fail_fetch,
                    email_sender=fail_email,
                )
            )

        self.assertEqual(source.last_error, "Connection timed out")
        self.assertIsNone(source.last_error_email_sent_at)

        emails = []
        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=fail_fetch,
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(result, "source_error")
        self.assertEqual(len(emails), 1)
        self.assertIn("Connection timed out", emails[0][3])
        self.assertIsNotNone(source.last_error_email_sent_at)

    def test_matching_change_sends_only_added_text_and_records_notification(self):
        source = make_source(
            keywords="scholarship",
            last_hash="old-hash",
            last_content="Existing item\nOld closing date",
        )
        session = FakeSession()
        emails = []
        email_commit_counts = []

        def send_and_record_commit_count(*args):
            emails.append(args)
            email_commit_counts.append(session.commits)

        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: {
                    "hash": "new-hash",
                    "clean_text": "Existing item\nNew scholarship deadline",
                },
                email_sender=send_and_record_commit_count,
            )
        )
        self.assertEqual(result, "alerted")
        self.assertEqual(len(emails), 1)
        self.assertIn("+ New scholarship deadline", emails[0][3])
        self.assertEqual(source.last_hash, "new-hash")
        item = next(value for value in session.added if isinstance(value, Item))
        self.assertEqual(
            item.fingerprint,
            hashlib.sha256(item.content.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(item.link, f"{source.url}#update-{item.fingerprint}")
        notification = next(
            value for value in session.added if isinstance(value, Notification)
        )
        self.assertIsNotNone(notification.sent_at)
        self.assertEqual(email_commit_counts, [1])

    def test_failed_email_remains_pending_and_is_retried(self):
        source = make_source(
            last_hash="old-hash",
            last_content="Existing item\nOld closing date",
        )
        session = FakeSession()
        snapshot = {"hash": "new-hash", "clean_text": "Existing item\nNew closing date"}

        def fail_email(*args):
            raise RuntimeError("Email delivery failed.")

        with self.assertRaisesRegex(RuntimeError, "Email delivery failed"):
            asyncio.run(
                check_one_source(
                    source,
                    "user@example.test",
                    session,
                    fetcher=lambda _: snapshot,
                    email_sender=fail_email,
                )
            )

        notification = next(
            value for value in session.added if isinstance(value, Notification)
        )
        self.assertIsNone(notification.sent_at)
        self.assertEqual(session.commits, 1)

        emails = []
        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: snapshot,
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(result, "unchanged")
        self.assertEqual(len(emails), 1)
        self.assertIsNotNone(notification.sent_at)

    def test_existing_fingerprint_skips_duplicate_email(self):
        source = make_source(
            last_hash="old-hash",
            last_content="Existing item\nOld closing date",
        )
        session = FakeSession(existing_item_id=uuid.uuid4())
        emails = []
        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: {
                    "hash": "new-hash",
                    "clean_text": "Existing item\nNew closing date",
                },
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(result, "duplicate")
        self.assertEqual(emails, [])
        self.assertEqual(session.added, [])
        self.assertEqual(source.last_hash, "new-hash")
        self.assertEqual(session.commits, 1)

    def test_unmatched_change_updates_baseline_without_sending(self):
        source = make_source(
            keywords="deadline",
            last_hash="old-hash",
            last_content="Previous text",
        )
        session = FakeSession()
        emails = []
        result = asyncio.run(
            check_one_source(
                source,
                "user@example.test",
                session,
                fetcher=lambda _: {"hash": "new-hash", "clean_text": "Unrelated new text"},
                email_sender=lambda *args: emails.append(args),
            )
        )
        self.assertEqual(result, "changed_without_keyword_match")
        self.assertEqual(source.last_hash, "new-hash")
        self.assertEqual(emails, [])
        self.assertEqual(session.added, [])


if __name__ == "__main__":
    unittest.main()
