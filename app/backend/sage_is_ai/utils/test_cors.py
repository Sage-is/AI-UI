"""No other origin calls the API with a login unless it is named (utils/cors.py).

The old default was `*` with credentials (audit H6). Standard library only:
    python3 -B -m unittest sage_is_ai.utils.test_cors
"""

import unittest
from pathlib import Path

from sage_is_ai.utils.cors import cors_policy

HERE = Path(__file__).resolve().parents[1]


class CorsPolicy(unittest.TestCase):
    def test_unset_allows_no_other_origin(self):
        self.assertEqual(cors_policy(None), ([], True))
        self.assertEqual(cors_policy(" ; "), ([], True))

    def test_a_star_never_carries_a_login(self):
        self.assertEqual(cors_policy("*"), (["*"], False))
        self.assertEqual(cors_policy("https://a.example;*"), (["*"], False))

    def test_named_origins_carry_one(self):
        self.assertEqual(
            cors_policy("https://a.example; https://b.example"),
            (["https://a.example", "https://b.example"], True),
        )

    def test_the_app_uses_the_policy(self):
        self.assertIn("cors_policy(", (HERE / "config.py").read_text())
        main = (HERE / "main.py").read_text()
        self.assertIn("allow_credentials=CORS_ALLOW_CREDENTIALS", main)
        self.assertNotIn("allow_credentials=True", main)


if __name__ == "__main__":
    unittest.main()
