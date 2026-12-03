import importlib
import os
import unittest
from unittest.mock import Mock, patch


class MailerTests(unittest.TestCase):
    def tearDown(self):
        import app.mailer

        importlib.reload(app.mailer)

    def test_recipient_domain_does_not_expose_full_address(self):
        from app.mailer import recipient_domain

        self.assertEqual(recipient_domain("person@example.org"), "example.org")

    def test_demo_mode_sends_to_demo_recipient_and_prefixes_subject(self):
        from app import mailer

        env = {
            "MAIL_PROVIDER": "resend",
            "MAIL_FROM": "Newsight <sender@example.org>",
            "RESEND_API_KEY": "re_test",
            "MAIL_DEMO_MODE": "true",
            "DEMO_RECIPIENT": "demo@demo.example",
        }
        with patch.dict(os.environ, env, clear=False):
            mailer = importlib.reload(mailer)
            provider = Mock()
            provider.send.return_value = "message-123"
            mailer.EMAIL_PROVIDER = provider

            result = mailer.send_email(
                "real-user@private.example",
                "Scholarship update",
                "<p>Body</p>",
                "Body",
            )

        self.assertEqual(result, "message-123")
        provider.send.assert_called_once_with(
            "demo@demo.example",
            "[DEMO intended for real-user@private.example] Scholarship update",
            "<p>Body</p>",
            "Body",
        )

    def test_provider_error_messages_are_specific(self):
        from app.mailer import _provider_error

        forbidden = Mock(status_code=403)
        forbidden.__str__ = Mock(return_value="domain not verified")
        limited = Mock(status_code=429)
        limited.__str__ = Mock(return_value="rate limit exceeded")

        self.assertIn("403", _provider_error(forbidden))
        self.assertIn("429", _provider_error(limited))

    def test_missing_mail_from_fails_during_mailer_import(self):
        import app.mailer
        import dotenv

        env = dict(os.environ)
        env.pop("MAIL_FROM", None)
        env.pop("MAIL_PROVIDER", None)
        env["RESEND_API_KEY"] = "re_test"
        env["MAIL_DEMO_MODE"] = "false"
        with patch.dict(os.environ, env, clear=True), patch.object(dotenv, "load_dotenv", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Missing required environment variable: MAIL_FROM"):
                importlib.reload(app.mailer)


if __name__ == "__main__":
    unittest.main()
