"""The chat on AI-UI's own no-build pages: a ticket for the person signed in here."""

import types
import unittest
from unittest import mock

from sage_is_ai import env
from sage_is_ai.models.embed import EmbedTickets
from sage_is_ai.pages import shell
from sage_is_ai.routers import embed as embed_router
from sage_is_ai.routers.test_embed import SAY, EmbedCase
from sage_is_ai.utils.auth import get_verified_user

ME = types.SimpleNamespace(id="u-1", role="admin", name="Isa", email="isa@example.test")


class SelfChat(EmbedCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(embed_router, "EMBED_SELF_SITE", self.site_id)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sign_in(self):
        self.app.dependency_overrides[get_verified_user] = lambda: ME
        self.addCleanup(self.app.dependency_overrides.clear)

    def mint(self, marker="page:/pages/admin/sites", **headers):
        headers = {"sec-fetch-site": "same-origin", **headers}
        return self.client.post("/api/embed/v1/self/tickets", json={"subject": marker, "conversation": "c_1"}, headers=headers)

    def test_off_answers_404_before_asking_who_you_are(self):
        with mock.patch.object(embed_router, "ENABLE_EMBED", False):
            self.assertEqual(self.mint().status_code, 404)
        self.sign_in()
        with mock.patch.object(embed_router, "EMBED_SELF_SITE", ""):
            self.assertEqual(self.mint().status_code, 404)

    def test_only_a_signed_in_person_on_this_box_s_own_page_gets_one(self):
        self.assertIn(self.mint().status_code, (401, 403))
        self.sign_in()
        self.assertEqual(self.mint(**{"sec-fetch-site": "cross-site"}).status_code, 403)

    def test_the_ticket_is_the_person_s_on_the_page_they_are_on(self):
        self.sign_in()
        reply = self.mint()
        self.assertEqual(reply.status_code, 200, reply.text)
        ticket = EmbedTickets.resolve(reply.json()["ticket"])
        self.assertEqual((ticket.actor, ticket.agent_id), ("aiui:u-1", self.team))
        self.assertEqual(ticket.subject["ref"], "page:/pages/admin/sites")
        self.assertEqual(ticket.tools, [])
        self.assertEqual(ticket.ui, ["navigate", "highlight"])
        odd = EmbedTickets.resolve(self.mint(marker="lead:12").json()["ticket"])
        self.assertEqual(odd.subject["ref"], "page:/pages/")
        answered, _ = self.turn({"Authorization": "Bearer " + reply.json()["ticket"]}, SAY)
        self.assertEqual(answered.status_code, 200, answered.text)

    def test_the_shell_draws_the_chat_only_behind_sign_in_with_the_setting_on(self):
        def request(user):
            return types.SimpleNamespace(state=types.SimpleNamespace(page_user=user),
                                         url=types.SimpleNamespace(path="/pages/admin/sites"), base_url="http://box.test/")

        with mock.patch.object(env, "ENABLE_EMBED", True), mock.patch.object(env, "EMBED_SELF_SITE", self.site_id):
            marker, chat = shell._self_chat(request(ME))
            self.assertIn('data-sage-subject="page:/pages/admin/sites"', marker)
            self.assertIn('data-ticket-url="/api/embed/v1/self/tickets"', chat)
            self.assertIn(f'data-agent="{self.team}"', chat)
            self.assertEqual(shell._self_chat(request(None)), ("", ""))
        with mock.patch.object(env, "ENABLE_EMBED", True), mock.patch.object(env, "EMBED_SELF_SITE", ""):
            self.assertEqual(shell._self_chat(request(ME)), ("", ""))


if __name__ == "__main__":
    unittest.main()
