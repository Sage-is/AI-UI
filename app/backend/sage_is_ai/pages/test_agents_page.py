"""The Agents page's Archive, Favorites and views (pages/agents_panel.py).

Runs inside the image or the dev container with a throwaway key and database:
    python3 -B -m unittest sage_is_ai.pages.test_agents_page
"""

import json
import re
import types
import unittest
import uuid
from html import unescape
from unittest import mock

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.users import Users
from sage_is_ai.pages import agents_panel, auth, router as pages_router
from sage_is_ai.routers import models as models_router
from sage_is_ai.routers.test_embed import EmbedCase
from sage_is_ai.utils.auth import get_verified_user

BASE = "/pages/workshop/agents"
PUBLIC = None  # everybody may chat with it; only its owner and an admin may edit it


def person(role="user"):
    ident = "u-" + uuid.uuid4().hex[:8]
    return Users.insert_new_user(ident, ident.title(), f"{ident}@example.invalid", role=role)


def config():
    return types.SimpleNamespace(
        USER_PERMISSIONS={"workshop": {"models": True}},
        ENABLE_COMMUNITY_SHARING=False, COMMUNITY_HUB_URL="", SPRIG_ACTIVE_UI="", SPRIG_ACTIVE_THEME="", BRANDING={},
        ENABLE_BASE_MODELS_CACHE=True, ENABLE_EVALUATION_ARENA_MODELS=False, PRIVACY_CONFIG={},
    )


class PageCase(unittest.TestCase):
    """The page's routes and the JSON API over one database; no tests of its own."""

    def setUp(self):
        Models.delete_all_models()
        self.admin, self.ana, self.ben = person("admin"), person(), person()
        self.app = FastAPI()
        self.app.include_router(pages_router.router, prefix="/pages")
        self.app.include_router(models_router.router, prefix="/api/v1/models")
        self.app.state.config = config()
        self.app.state.BASE_MODELS = [{"id": "base-model", "name": "Base", "owned_by": "openai", "urlIdx": 0}]
        self.app.state.MODELS = {}
        self.client = TestClient(self.app)
        self.sign_in(self.admin)

    def sign_in(self, user):
        self.app.dependency_overrides = {auth.require_agents_reader: lambda: user, get_verified_user: lambda: user}

    def agent(self, name, owner=None, tags=(), access=PUBLIC, **meta):
        ident = name.lower().replace(" ", "-")
        Models.insert_new_model(
            ModelForm(id=ident, base_model_id="base-model", name=name, access_control=access, params={},
                      meta={"tags": [{"name": tag} for tag in tags], **meta}),
            (owner or self.admin).id,
        )
        return ident

    def meta(self, ident):
        return Models.get_model_by_id(ident).meta.model_dump()

    def page(self, **query):
        reply = self.client.get(BASE, params=query)
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        return reply.text

    def press(self, verb, ident, **query):
        reply = self.client.post(f"{BASE}/{verb}/{ident}", params=query)
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        return reply.text

    @staticmethod
    def rows(html):
        return re.findall(r'data-agent-id="([^"]+)"', html)

    @staticmethod
    def counts(html):
        return {view: int(count) for view, count in re.findall(r'data-view="(\w+)" data-count="(\d+)"', html)}

    @staticmethod
    def said(html):
        found = re.search(r'data-cy="agents-message"[^>]*>\s*<span>(.*?)</span>', html, re.S)
        return unescape(found.group(1)) if found else ""

    @staticmethod
    def addresses(html, hook):
        """Every href or action on the elements that carry this hook."""
        tags = re.findall(rf'<[^>]*data-cy="{hook}"[^>]*>', html)
        return [unescape(re.search(r'(?:href|action)="([^"]*)"', tag).group(1)) for tag in tags]


class Archive(PageCase):
    def test_an_archived_agent_leaves_every_list_for_everyone(self):
        gone, kept = self.agent("Old Helper", tags=["old"], team_favorite=True), self.agent("Helper", tags=["now"])
        self.press("star", gone)
        self.assertIn("Old Helper is archived.", self.said(self.press("archive", gone)))
        self.assertEqual(self.rows(self.page()), [kept])
        self.assertEqual(self.rows(self.page(view="favorites")), [])
        self.assertEqual(self.rows(self.page(view="archived")), [gone])
        self.assertEqual(self.addresses(self.page(), "agents-tag"), [f"{BASE}?lang=en-US&tag=now"])
        # What the chat's picker and @-mentions read: still served, so its chats
        # go on, and marked, which is what both of them leave out.
        self.assertTrue(self.app.state.MODELS[gone]["info"]["meta"]["hidden"])

    def test_archive_and_bring_back_say_what_they_do_and_never_flip(self):
        ident = self.agent("Helper")
        for verb, stored in (("archive", True), ("archive", True), ("restore", False), ("restore", False)):
            self.press(verb, ident)
            self.assertEqual(self.meta(ident)["hidden"], stored)
        self.assertRegex(self.page(), r'data-cy="agents-menu-hide"[^>]*>Archive<')
        self.press("archive", ident)
        self.assertRegex(self.page(view="archived"), r'data-cy="agents-menu-hide"[^>]*>Bring back<')

    def test_undo_posts_the_opposite_and_keeps_the_place(self):
        ident = self.agent("Helper", tags=["now"])
        html = self.press("archive", ident, q="help", tag="now", lang="en-US")
        (undo,) = self.addresses(html, "agents-undo")
        self.assertEqual(undo, f"{BASE}/restore/{ident}?lang=en-US&q=help&tag=now")
        html = self.client.post(undo).text
        self.assertEqual((self.said(html), self.rows(html)), ("Helper is back.", [ident]))

    def test_disable_is_still_its_own_thing(self):
        ident = self.agent("Helper")
        self.assertNotIn('data-cy="agents-disabled"', self.page())
        html = self.press("toggle", ident)
        self.assertEqual((Models.get_model_by_id(ident).is_active, self.rows(html)), (False, [ident]))
        self.assertEqual(self.said(html), "Helper is disabled.")
        self.assertEqual(html.count('data-cy="agents-disabled"'), 1)  # its card says so
        self.assertEqual(self.said(self.press("toggle", ident)), "Helper is enabled.")

    def test_nobody_archives_someone_else_s_agent(self):
        theirs = self.agent("Helper", owner=self.ana)
        self.sign_in(self.ben)
        self.press("archive", theirs)
        body = {"id": theirs, "base_model_id": "base-model", "name": "Helper", "params": {}, "meta": {"hidden": True}}
        self.assertEqual(self.client.post("/api/v1/models/model/update", params={"id": theirs}, json=body).status_code, 400)
        self.assertFalse(self.meta(theirs).get("hidden"))
        self.sign_in(self.ana)
        self.press("archive", theirs)
        self.assertTrue(self.meta(theirs)["hidden"])


class ArchivedStillAnswers(EmbedCase):
    def test_an_archived_agent_still_answers_its_website_and_the_message_says_so(self):
        self.app.include_router(pages_router.router, prefix="/pages")
        self.app.dependency_overrides[auth.require_agents_reader] = lambda: person("admin")
        vars(self.app.state.config).update(vars(config()))
        with mock.patch.object(agents_panel, "ENABLE_EMBED", True):
            on_site = self.client.post(f"{BASE}/archive/{self.team}").text
            elsewhere = self.client.post(f"{BASE}/archive/{self.other}?view=archived").text
        self.assertEqual(PageCase.said(on_site), "Guide is archived. Its website keeps working.")
        self.assertEqual(PageCase.said(elsewhere), "Guide is archived.")
        # The card a website uses is marked, and only that one.
        card = {c.split('"', 1)[0]: "agents-on-site" in c for c in elsewhere.split('data-agent-id="')[1:]}
        self.assertEqual((card[self.team], card[self.other]), (True, False))
        self.assertTrue(Models.get_model_by_id(self.team).meta.model_dump()["hidden"])
        reply, _ = self.turn(self.ticket())
        self.assertEqual((reply.status_code, reply.json()["message"]["content"]), (200, "Hello."))


class Favorites(PageCase):
    SETTINGS = {"ui": {"theme": "dark", "pinnedModels": ["base-model"], "notifications": {"webhook_url": "x"}}, "calendars": ["feed"]}

    def settings(self, user):
        return Users.get_user_by_id(user.id).settings.model_dump()

    def test_a_star_is_one_person_s_and_touches_one_key(self):
        ident, last = self.agent("Helper"), self.agent("Last")
        for user in (self.admin, self.ana):
            Users.update_user_settings_by_id(user.id, json.loads(json.dumps(self.SETTINGS)))
        self.assertIn("Helper is in your favorites.", self.said(self.press("star", ident)))
        self.press("star", last)
        self.press("star", ident)  # twice is still once, and in its place
        pinned = {**self.SETTINGS, "ui": {**self.SETTINGS["ui"], "pinnedModels": ["base-model", ident, last]}}
        self.assertEqual(self.settings(self.admin), pinned)
        self.assertEqual(self.settings(self.ana), self.SETTINGS)
        self.press("unstar", ident)
        self.press("unstar", last)
        self.assertEqual(self.settings(self.admin), self.SETTINGS)

    def test_a_first_star_needs_no_settings(self):
        ident = self.agent("Helper")
        self.press("star", ident)
        self.assertEqual(self.settings(self.admin)["ui"], {"pinnedModels": [ident]})

    def test_the_star_says_its_state(self):
        ident = self.agent("Helper")
        self.assertRegex(self.page(), r'aria-pressed="false"\s+aria-label="Add to favorites: Helper"')
        self.press("star", ident)
        self.assertRegex(self.page(), r'aria-pressed="true"\s+aria-label="Remove from favorites: Helper"')

    def test_one_view_holds_your_stars_and_the_team_s(self):
        mine, team = self.agent("Mine", owner=self.ana), self.agent("Team Pick", team_favorite=True)
        self.agent("Neither")
        secret = self.agent("Private Pick", access={}, team_favorite=True)
        self.sign_in(self.ana)
        self.press("star", mine)
        html = self.page(view="favorites")
        self.assertEqual(self.rows(html), [mine, team])  # never one she may not chat with
        self.assertNotIn(secret, html)
        self.assertEqual(html.count('data-cy="agents-team-favorite"'), 1)
        self.assertEqual(self.rows(self.page()), [mine])  # All is still what she may edit

    def test_an_agent_you_may_only_chat_with_offers_a_star_and_nothing_else(self):
        face = "data:image/png;base64,iVBORw0KGgo="
        team = self.agent("Team Pick", team_favorite=True, profile_image_url=face)
        secret = self.agent("Private", access={}, profile_image_url=face)
        self.sign_in(self.ana)
        self.assertEqual([self.client.get(f"{BASE}/avatar/{ident}").status_code for ident in (team, secret)], [200, 404])
        html = self.page(view="favorites")
        for hook in ("agents-edit", "agents-toggle", "agents-menu", "agents-menu-hide"):
            self.assertNotIn(f'data-cy="{hook}"', html)
        self.press("star", team)
        self.assertEqual(self.settings(self.ana)["ui"]["pinnedModels"], [team])
        self.assertEqual(self.client.get(f"{BASE}/export/{team}").status_code, 404)  # its prompt stays its owner's

    def test_a_star_needs_an_agent_you_may_chat_with(self):
        secret = self.agent("Private", access={})
        self.sign_in(self.ana)
        for ident in (secret, "no-such-agent"):
            self.assertEqual(self.said(self.press("star", ident)), "No such agent")
        self.assertIsNone(Users.get_user_by_id(self.ana.id).settings)


class TeamFavorites(PageCase):
    def test_an_admin_sets_and_clears_one(self):
        ident = self.agent("Helper")
        self.assertIn('data-cy="agents-team-favorite"', self.press("team", ident))
        self.assertTrue(self.meta(ident)["team_favorite"])
        self.press("unteam", ident)
        self.assertFalse(self.meta(ident)["team_favorite"])

    def test_a_non_admin_is_refused_at_every_door(self):
        ident = self.agent("Helper", owner=self.ana)
        self.sign_in(self.ana)
        self.assertNotIn('data-cy="agents-menu-team"', self.page())
        self.assertIn("permission", self.said(self.press("team", ident)))
        self.assertFalse(self.meta(ident).get("team_favorite"))
        body = {"id": ident, "base_model_id": "base-model", "name": "Renamed", "params": {}, "meta": {"team_favorite": True}}
        # The editor's save lands without the flag, and so do a create and an import.
        self.assertEqual(self.client.post("/api/v1/models/model/update", params={"id": ident}, json=body).status_code, 200)
        self.assertEqual(Models.get_model_by_id(ident).name, "Renamed")
        self.assertEqual(self.client.post("/api/v1/models/create", json={**body, "id": "made"}).status_code, 200)
        file = {"file": ("a.json", json.dumps([body, {**body, "id": "brought"}]), "application/json")}
        self.assertEqual(self.client.post(f"{BASE}/import", files=file).status_code, 200)
        for each in (ident, "made", "brought"):
            self.assertFalse(self.meta(each).get("team_favorite"), each)

    def test_an_owner_s_save_never_loses_the_admin_s_mark(self):
        ident = self.agent("Helper", owner=self.ana, team_favorite=True)
        self.sign_in(self.ana)
        body = {"id": ident, "base_model_id": "base-model", "name": "Renamed", "params": {}, "meta": {}}
        self.client.post("/api/v1/models/model/update", params={"id": ident}, json=body)
        self.press("archive", ident)
        self.assertTrue(self.meta(ident)["team_favorite"])

    def test_a_copy_is_not_a_team_favorite(self):
        ident = self.agent("Helper", team_favorite=True)
        self.press("clone", ident)
        self.assertFalse(self.meta(f"{ident}-copy").get("team_favorite"))


class Delete(PageCase):
    def test_delete_asks_first_and_offers_the_safe_way_out(self):
        ident = self.agent("Helper & Co")
        html = self.page()
        ask = html.split('data-cy="agents-delete-ask"', 1)[1].split("</li>", 1)[0]
        self.assertIn("Delete Helper &amp; Co?", ask)
        self.assertIn("Archive takes it out of every list and keeps it.", ask)
        self.assertRegex(ask, r'data-cy="agents-delete-cancel" autofocus')
        # The menu's Delete posts nothing: only the question's own button does.
        (opener,) = re.findall(r'<button[^>]*data-cy="agents-menu-delete"[^>]*>', html)
        self.assertIn('type="button"', opener)
        target = re.search(r'popovertarget="([^"]+)"', opener).group(1)
        self.assertRegex(html, rf'<div popover id="{target}"')
        self.assertEqual(html.count(f"{BASE}/delete/"), 1)
        self.assertEqual(self.rows(self.press("delete", ident)), [])


class Views(PageCase):
    def setUp(self):
        super().setUp()
        self.many = [self.agent(f"Writer {n:02}", tags=["writing"]) for n in range(30)]
        self.old = self.agent("Old Writer", tags=["writing"], hidden=True)
        self.other = self.agent("Coder", tags=["code"], team_favorite=True)

    def test_each_count_is_what_its_view_shows(self):
        self.assertEqual(self.counts(self.page()), {"favorites": 1, "all": 31, "archived": 1})
        self.assertEqual(self.counts(self.page(q="writer")), {"favorites": 0, "all": 30, "archived": 1})
        html = self.press("archive", self.many[0], tag="writing", view="all")
        self.assertEqual(self.counts(html), {"favorites": 0, "all": 29, "archived": 2})
        self.assertIn("29 agents", html)

    def test_export_all_counts_what_it_exports(self):
        html = self.page(view="favorites")
        self.assertIn("(32)", html)
        self.assertEqual(len(self.client.get(f"{BASE}/export").json()), 32)

    def test_search_tag_and_language_survive_a_switch_and_it_starts_at_page_1(self):
        html = self.page(q="writer", tag="writing", page=2, lang="es-ES")
        self.assertEqual(self.addresses(html, "agents-view"), [
            f"{BASE}?lang=es-ES&q=writer&tag=writing&view=favorites",
            f"{BASE}?lang=es-ES&q=writer&tag=writing",
            f"{BASE}?lang=es-ES&q=writer&tag=writing&view=archived",
        ])

    def test_an_action_answers_with_the_page_it_was_pressed_on(self):
        html = self.page(q="writer", page=2)
        second = self.rows(html)
        self.assertEqual(len(second), 6)
        self.assertIn(f"{BASE}/toggle/{second[0]}?lang=en-US&q=writer&page=2", self.addresses(html, "agents-toggle"))
        self.assertEqual(self.rows(self.press("toggle", second[0], q="writer", page=2)), second)

    def test_search_finds_an_owner_s_name(self):
        theirs = self.agent("Plain", owner=self.ana)
        self.assertEqual(self.rows(self.page(q=self.ana.name)), [theirs])

    def test_an_action_a_tag_and_a_search_stay_in_the_view(self):
        html = self.page(q="writer", view="archived", lang="en-US")
        self.assertEqual(self.addresses(html, "agents-toggle"), [f"{BASE}/toggle/{self.old}?lang=en-US&q=writer&view=archived"])
        self.assertIn(f"{BASE}?lang=en-US&q=writer&tag=code&view=archived", self.addresses(html, "agents-tag"))
        self.assertEqual(self.addresses(html, "agents-search-clear"), [f"{BASE}?lang=en-US&view=archived"])
        self.assertIn('<input type="hidden" name="view" value="archived"', html)
        self.assertIn('<input type="hidden" name="lang" value="en-US"', html)
        self.assertEqual(self.rows(self.press("toggle", self.old, q="writer", view="archived")), [self.old])

    def test_exactly_one_view_is_current(self):
        for view in ("favorites", "all", "archived"):
            current = re.findall(r'data-view="(\w+)" data-count="\d+" aria-current="page"', self.page(view=view))
            self.assertEqual(current, [view])

    def test_a_view_nobody_declared_is_refused(self):
        self.assertEqual(self.client.get(BASE, params={"view": "folders"}).status_code, 422)

    def test_archiving_a_tag_s_last_agent_leaves_a_way_out(self):
        for ident in self.many:
            Models.delete_model_by_id(ident)
        html = self.press("archive", self.other, tag="code")
        self.assertEqual((self.rows(html), self.addresses(html, "agents-tag-all")), ([], [f"{BASE}?lang=en-US"]))


if __name__ == "__main__":
    unittest.main()
