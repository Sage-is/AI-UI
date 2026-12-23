"""What's New stays away once dismissed, until the next version (2026-12-22).

Closing the window with its X recorded nothing, so it came back at every login.
    python3 -B -m unittest sage_is_ai.routers.test_whats_new
"""

import asyncio
import types
import unittest
from unittest import mock

from starlette.requests import Request

from sage_is_ai.pages import changelog_panel, router


def request(body=b""):
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http", "method": "POST", "path": "/", "query_string": b"",
            "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
        },
        receive,
    )


class WhatsNew(unittest.TestCase):
    def post(self, body):
        with mock.patch.object(router, "mark_changelog_read", mock.AsyncMock()) as mark:
            user = types.SimpleNamespace(id="u1", role="admin")
            answer = asyncio.run(router.setup_changelog_seen(request(body), user))
        self.assertEqual(answer.status_code, 303)
        return mark.await_count

    def test_the_tick_decides(self):
        self.assertEqual(self.post(b"seen=on"), 1)
        self.assertEqual(self.post(b""), 0)

    def test_an_admin_gets_it_ticked_and_others_do_not_get_it(self):
        self.assertRegex(changelog_panel.render_changelog(request()), r'name="seen" value="on" checked form="changelog-seen"')
        self.assertNotIn('name="seen"', changelog_panel.render_changelog(request(), base="/pages/changelog"))


if __name__ == "__main__":
    unittest.main()
