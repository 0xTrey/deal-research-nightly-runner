import shlex
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from runner import _rerun_command, send_alert


class AlertOutputTests(unittest.TestCase):
    def test_calendar_name_cannot_append_a_shell_command(self):
        target = {
            "company_name": 'Buyer"; touch /tmp/attacker-marker; echo "',
            "domain": "example.com",
            "champion_name": "O'Reilly",
        }

        command = _rerun_command(target)

        self.assertEqual(
            shlex.split(command)[1:],
            ["company", target["company_name"], "example.com", "--force", "O'Reilly"],
        )

    def test_alert_body_is_safe_inside_html_pre(self):
        captured = {}
        fake_gmail = SimpleNamespace(send_email=lambda **kwargs: captured.update(kwargs))
        fake_workspace = SimpleNamespace(gmail=fake_gmail)
        logger = SimpleNamespace(log=lambda **kwargs: None)

        with patch.dict(sys.modules, {"google_workspace": fake_workspace}):
            with patch("runner.subprocess.run"):
                send_alert("failed", "<a href='https://attacker.example'>Buyer</a>", logger=logger)

        self.assertNotIn("<a href=", captured["body_html"])
        self.assertIn("&lt;a href=", captured["body_html"])


if __name__ == "__main__":
    unittest.main()
