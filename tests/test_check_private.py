import unittest

from tools.check_private import findings


class CheckPrivateTests(unittest.TestCase):
    def test_flags_synthetic_private_values(self):
        examples = {
            "private key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
            "token": "ghp_" + "a" * 36,
            "home directory": "/home/" + "example-user/demo",
            "UUID": "-".join(("12345678", "1234", "1234", "1234", "0123456789ab")),
            "tailnet": "lab.synthetic-tailnet" + ".ts.net",
            "email": "operator@" + "synthetic.invalid",
            "LAN address": "192.168." + "50.20",
        }
        for rule, line in examples.items():
            with self.subTest(rule=rule):
                self.assertIn(rule, findings(line))
        self.assertIn("LAN address", findings("fd00" + "::10"))

    def test_accepts_public_examples(self):
        self.assertEqual([], list(findings(
            "http://127.0.0.1:8790 192.0.2.20 198.51.100.20 203.0.113.20 "
            "https://agents.example-tailnet.ts.net you@example.com you@lab.example.org "
            "/home/<user>/demo 2001:db8::10"
        )))
