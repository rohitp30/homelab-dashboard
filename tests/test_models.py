"""HuJSON edits of the Aperture provider model list. Run: python3 -m unittest discover tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dashboard_models as dm  # noqa: E402

CONFIG = """{
  // the owner's Aperture config
  "providers": {
    "foundry": {
      "name": "Azure Foundry",
      "baseurl": "https://demo-foundry.openai.azure.com/openai",
      "models": [
        "gpt-6.1-sol", // the default
        "gpt-6.2-sol",
      ],
    },
    "inline": {"baseurl": "https://x.example", "models": ["a", "b"]},
    "empty": {"baseurl": "https://y.example", "models": []},
    "none": {
      "baseurl": "https://z.example",
    },
    "nocomma": {
      "models": [
        "one",
        "two"
      ]
    },
  },
  /* grants keep working */
  "grants": [{"src": ["*"], "app": {"tailscale.com/cap/aperture": [{"models": "foundry/**"}]}}],
}
"""


def models(text, p):
    return dm.loads(text)["providers"][p].get("models")


class HuJSON(unittest.TestCase):
    def test_reads_comments_and_trailing_commas(self):
        self.assertEqual(models(CONFIG, "foundry"), ["gpt-6.1-sol", "gpt-6.2-sol"])

    def test_add_keeps_comments_and_style(self):
        out = dm.add_model(CONFIG, "foundry", "gpt-7")
        self.assertEqual(models(out, "foundry"), ["gpt-6.1-sol", "gpt-6.2-sol", "gpt-7"])
        self.assertIn('"gpt-6.1-sol", // the default', out)
        self.assertIn('        "gpt-7",\n', out)
        self.assertIn("// the owner's Aperture config", out)
        self.assertEqual(dm.add_model(out, "foundry", "gpt-7"), out)

    def test_add_other_shapes(self):
        self.assertEqual(models(dm.add_model(CONFIG, "inline", "c"), "inline"), ["a", "b", "c"])
        self.assertEqual(models(dm.add_model(CONFIG, "empty", "c"), "empty"), ["c"])
        self.assertEqual(models(dm.add_model(CONFIG, "none", "c"), "none"), ["c"])
        out = dm.add_model(CONFIG, "nocomma", "three")
        self.assertEqual(models(out, "nocomma"), ["one", "two", "three"])
        self.assertIn('        "two",\n        "three"\n', out)

    def test_remove(self):
        out = dm.remove_model(CONFIG, "foundry", "gpt-6.1-sol")
        self.assertEqual(models(out, "foundry"), ["gpt-6.2-sol"])
        self.assertNotIn("the default", out)
        for p, m, want in (("foundry", "gpt-6.2-sol", ["gpt-6.1-sol"]), ("inline", "a", ["b"]),
                           ("inline", "b", ["a"]), ("nocomma", "two", ["one"]), ("nocomma", "one", ["two"])):
            self.assertEqual(models(dm.remove_model(CONFIG, p, m), p), want, (p, m))
        self.assertEqual(dm.remove_model(CONFIG, "foundry", "missing"), CONFIG)
        one = dm.remove_model(dm.remove_model(CONFIG, "inline", "a"), "inline", "b")
        self.assertEqual(models(one, "inline"), [])

    def test_unknown_provider(self):
        with self.assertRaises(LookupError):
            dm.add_model(CONFIG, "nope", "x")

    def test_first_party(self):
        page = ('<table><tr><td><code>DeepSeek-V4-Pro</code></td><td><code>en</code></td></tr>'
                '<tr><td><a href="x"><code>MAI-Thinking-1</code></a></td></tr></table>\n| `grok-4.7` | chat |')
        sold = dm.parse_sold_by_azure(page)
        self.assertTrue({"deepseek-v4-pro", "mai-thinking-1", "grok-4.7"} <= sold)
        self.assertTrue(dm.is_first_party({"name": "gpt-6-astra", "format": "OpenAI"}, set()))
        self.assertTrue(dm.is_first_party({"name": "DeepSeek-V4-Pro", "format": "DeepSeek"}, sold))
        self.assertFalse(dm.is_first_party({"name": "Codestral-2501", "format": "Mistral AI"}, sold))
        self.assertFalse(dm.is_first_party({"name": "claude-opus-5", "format": "Anthropic"}, {"claude-opus-5"}))
        import json
        bundled = json.loads((Path(dm.__file__).parent / "foundry_first_party.json").read_text())["models"]
        self.assertGreater(len(bundled), 10)

    def test_version_key(self):
        self.assertGreater(dm.version_key("10"), dm.version_key("9"))
        self.assertGreater(dm.version_key("2025-04-14"), dm.version_key("2024-11-20"))


if __name__ == "__main__":
    unittest.main()
