"""A link in the release notes is a link in What's New."""

import unittest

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


if __name__ == "__main__":
    unittest.main()
