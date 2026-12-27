"""What's New shows the release notes as written: links are links, and no space is added."""

import unittest

from sage_is_ai.env import CHANGELOG
from sage_is_ai.pages.changelog_panel import _runs
from sage_is_ai.pages.templates import render

GUIDE = "https://github.com/Sage-is/AI-UI/blob/master/docs/api-server.md"


def shown(raw: str) -> str:
    entry = {"sections": [{"name": "added", "rows": [{"title": "T", "runs": _runs(raw, "")}]}]}
    return render("changelog.html", base="", lang="", versions=[entry])


class NotesLinks(unittest.TestCase):
    def test_a_link_opens_beside_the_app(self):
        page = shown(f'<p><strong>T</strong> See <a href="{GUIDE}">the guide</a>.</p>')
        self.assertIn(f'<a href="{GUIDE}" target="_blank" rel="noopener">the guide</a>.', page)

    def test_a_link_in_a_list_stays(self):
        page = shown(f'<li><strong>T:</strong> <a href="{GUIDE}">the guide</a></li>')
        self.assertIn(f'<a href="{GUIDE}"', page)

    def test_only_web_addresses_are_links(self):
        for address in ("javascript:alert(1)", "http://example.com", "docs/privacy.md"):
            page = shown(f'<p><strong>T</strong> <a href="{address}">words</a></p>')
            self.assertNotIn(address, page)
            self.assertIn("words", page)

    def test_every_entry_reads_the_same_in_the_panel_and_the_api(self):
        for version, data in CHANGELOG.items():
            for name, entries in data.items():
                for entry in entries if name != "date" else ():
                    panel = "".join(r["text"] for r in _runs(entry["raw"], entry["content"]))
                    with self.subTest(version=version, title=entry["title"]):
                        self.assertEqual(" ".join(panel.split()), " ".join(entry["content"].split()))


if __name__ == "__main__":
    unittest.main()
