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
from sage_is_ai.pages import ASSETS_DIR, agent_folders, agents_panel, auth, router as pages_router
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

    def press(self, verb, ident, form=None, **query):
        reply = self.client.post(f"{BASE}/{verb}/{ident}", params=query, data=form)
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


class Title(PageCase):
    def test_the_tab_says_the_name_this_box_was_given(self):
        def tab():
            return unescape(re.search(r"<title>(.*?)</title>", self.page()).group(1))

        self.assertEqual(tab(), "Agents — Sage.is AI")
        self.app.state.WEBUI_NAME = "Ours"
        self.assertEqual(tab(), "Agents — Ours")
        self.app.state.config.BRANDING = {"title": "Desk & Co"}
        self.assertEqual(tab(), "Agents — Desk & Co")


class DarkLinks(unittest.TestCase):
    def test_both_sheets_lighten_the_brand_colour_the_same_way(self):
        """The kit's purple on the dark ground reads at 1.4 to 1; 30% of any colour in white passes 4.5."""
        rule = re.compile(r"""\[data-theme=['"]dark['"]\] [^{]+\{\s*--links: ([^;]+);""")
        for sheet in ("pages.css", "embed/chat.css"):
            self.assertEqual(rule.findall((ASSETS_DIR / sheet).read_text()), ["color-mix(in oklab, var(--primary) 30%, white)"], sheet)


class Archive(PageCase):
    def test_an_archived_agent_leaves_every_list_for_everyone(self):
        gone, kept = self.agent("Old Helper", tags=["old"], team_favorite=True), self.agent("Helper", tags=["now"])
        self.press("star", gone)
        self.assertIn("Old Helper is archived.", self.said(self.press("archive", gone)))
        self.assertEqual(self.rows(self.page()), [kept])
        self.assertEqual(self.rows(self.page(view="favorites")), [])
        self.assertEqual(self.rows(self.page(view="archived")), [gone])
        self.assertEqual(self.addresses(self.page(), "agents-folder"), [f"{BASE}?lang=en-US&tag=now"])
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


class Clone(PageCase):
    def clone(self, ident, **query):
        return self.client.post(f"{BASE}/clone/{ident}", params=query, follow_redirects=False)

    def test_a_copy_opens_in_the_editor(self):
        ident = self.agent("Helper", team_favorite=True, description="Helps.")
        reply = self.clone(ident, q="help", view="favorites")
        # 303, so the browser asks for the editor and a reload never copies again.
        self.assertEqual((reply.status_code, reply.headers["location"]), (303, "/workshop/models/edit?id=helper-copy"))
        copy = Models.get_model_by_id("helper-copy")
        self.assertEqual((copy.name, copy.user_id, copy.meta.description), ("Helper (copy)", self.admin.id, "Helps."))
        self.assertFalse(self.meta("helper-copy").get("team_favorite"))

    def test_each_copy_has_an_id_of_its_own(self):
        ident = self.agent("Helper")
        opened = [self.clone(ident).headers["location"].partition("=")[2] for _ in range(3)]
        self.assertEqual(opened, ["helper-copy", "helper-copy-2", "helper-copy-3"])

    def test_a_copy_that_is_refused_stays_on_the_list_and_says_so(self):
        secret = self.agent("Private", access={})
        self.sign_in(self.ana)
        for ident in (secret, "no-such-agent"):
            reply = self.clone(ident)
            self.assertEqual((reply.status_code, self.said(reply.text)), (200, "No such agent"))
        mine = self.agent("Mine", owner=self.ana)
        self.app.state.config.USER_PERMISSIONS = {"workshop": {"models": False}}
        reply = self.clone(mine)
        self.assertEqual((reply.status_code, self.rows(reply.text)), (200, [mine]))
        self.assertTrue(self.said(reply.text))


class Share(PageCase):
    PICTURE = "data:image/png;base64,iVBORw0KGgo="
    PRIVATE = ("know-1", "Price list", "tool-1", "filter-1", "action-1", "group-1", "sk-secret", "https://sink.example", "Client A", "note-1")

    def shared(self, **more):
        """An agent that has everything a file must leave behind."""
        ident = "helper"
        Models.insert_new_model(ModelForm(
            id=ident, base_model_id="base-model", name="Helper",
            access_control={"read": {"group_ids": ["group-1"], "user_ids": []}},
            params={"system": "Be kind.", "temperature": 0.2, "custom_params": {"api_key": "sk-secret"}, "unheard_of": "note-1"},
            meta={
                "description": "Helps.", "profile_image_url": self.PICTURE, "capabilities": {"vision": True},
                "suggestion_prompts": [{"content": "Hello?"}], "tags": [{"name": "Client A"}], "team_favorite": True,
                "knowledge": [{"id": "know-1", "name": "Price list"}], "toolIds": ["tool-1"], "filterIds": ["filter-1"],
                "actionIds": ["action-1"], "embed": {"enabled": True, "sink": "https://sink.example"}, "unheard_of": "note-1", **more,
            }), self.ana.id)
        return ident

    def file(self, ident):
        reply = self.client.get(f"{BASE}/share/{ident}")
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        self.assertIn("attachment", reply.headers["content-disposition"])
        return reply

    def test_share_says_what_goes_and_offers_a_link_and_a_file(self):
        ident = self.shared()
        self.assertIn(f"{BASE}/share/{ident}?lang=en-US", self.addresses(self.page(), "agents-menu-share"))
        html = self.press("share", ident)
        kind, ask = FolderCase.question(html)
        self.assertEqual((kind, "Share Helper" in ask), ("share", True))
        self.assertIn('data-copy="/?models=helper"', ask)
        self.assertEqual(self.addresses(html, "agents-share-file"), [f"{BASE}/share/{ident}"])
        for said in ("the people here who may already use it", "The instructions go word for word", "Not in the file: knowledge"):
            self.assertIn(said, ask)
        self.assertNotRegex(ask, r'(href|action)="https?:')  # nothing in it leads off this box

    def test_the_file_holds_what_was_chosen_and_nothing_else(self):
        reply = self.file(self.shared())
        for word in (*self.PRIVATE, self.ana.id, self.ana.name, self.ana.email):
            self.assertNotIn(word, reply.text)
        (agent,) = reply.json()
        self.assertRegex(agent.pop("id"), r"^helper-[0-9a-f]{6}$")
        self.assertEqual(agent, {
            "name": "Helper", "base_model_id": "base-model", "access_control": {},
            "params": {"system": "Be kind.", "temperature": 0.2},
            "meta": {"description": "Helps.", "profile_image_url": self.PICTURE, "capabilities": {"vision": True}, "suggestion_prompts": [{"content": "Hello?"}]},
        })

    def test_a_picture_that_is_an_address_stays_here(self):
        (agent,) = self.file(self.shared(profile_image_url="/api/v1/files/note-1/content")).json()
        self.assertNotIn("profile_image_url", agent["meta"])

    def test_the_file_comes_in_private_and_writes_over_nothing(self):
        ident = self.shared()
        before = Models.get_model_by_id(ident)
        upload = {"file": ("helper.json", self.file(ident).content, "application/json")}
        self.assertEqual(self.said(self.client.post(f"{BASE}/import", files=upload).text), "Imported 1 agents.")
        (new,) = [m for m in Models.get_models() if m.id != ident]
        self.assertEqual((new.name, new.params.system, new.access_control, new.user_id), ("Helper", "Be kind.", {}, self.admin.id))
        self.assertEqual(Models.get_model_by_id(ident), before)

    def test_an_agent_you_may_only_chat_with_is_not_yours_to_share(self):
        ident = self.agent("Team Pick", team_favorite=True)
        self.sign_in(self.ana)
        self.assertNotIn("agents-menu-share", self.page(view="favorites"))
        self.assertEqual(self.said(self.press("share", ident)), "No such agent")
        self.assertEqual(self.client.get(f"{BASE}/share/{ident}").status_code, 404)

    def test_any_name_makes_a_file(self):
        Models.insert_new_model(ModelForm(id="équipe/aide \"1\"", base_model_id="base-model", name="Aide", params={}, meta={}), self.admin.id)
        self.file("équipe/aide \"1\"")

    def test_any_name_makes_an_export(self):
        """A name in another script answered 500: a header holds Latin letters only."""
        ident = '先生 "1"'
        Models.insert_new_model(ModelForm(id=ident, base_model_id="base-model", name="Tutor", params={}, meta={}), self.admin.id)
        reply = self.client.get(f"{BASE}/export/{ident}")
        self.assertEqual((reply.status_code, reply.json()[0]["id"]), (200, ident))
        self.assertIn("%E5%85%88%E7%94%9F%20%221%22-export.json", reply.headers["content-disposition"])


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
        html = self.press("delete", ident)
        self.assertEqual((self.rows(html), self.said(html)), ([], "Deleted Helper & Co"))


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
        self.assertEqual(self.counts(html), {"favorites": 1, "all": 30, "archived": 2})
        self.assertIn("29 agents", html)
        self.assertIn(">1 agent<", self.page(view="favorites"))

    def test_export_all_counts_what_it_exports(self):
        html = self.page(view="favorites")
        self.assertIn("(32)", html)
        self.assertEqual(len(self.client.get(f"{BASE}/export").json()), 32)

    def test_search_and_language_survive_a_switch_and_it_starts_at_page_1(self):
        html = self.page(q="writer", tag="writing", page=2, lang="es-ES")
        self.assertEqual(self.addresses(html, "agents-view"), [
            f"{BASE}?lang=es-ES&q=writer&view=favorites",
            f"{BASE}?lang=es-ES&q=writer",
            f"{BASE}?lang=es-ES&q=writer&view=archived",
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

    def test_an_action_and_a_search_stay_in_the_view(self):
        html = self.page(q="writer", view="archived", lang="en-US")
        self.assertEqual(self.addresses(html, "agents-toggle"), [f"{BASE}/toggle/{self.old}?lang=en-US&q=writer&view=archived"])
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
        self.assertEqual((self.rows(html), self.addresses(html, "agents-view")[1]), ([], f"{BASE}?lang=en-US"))


class FolderPaths(unittest.TestCase):
    """The rules on their own: one spelling, whole parts."""

    def test_a_path_has_one_spelling(self):
        for typed, path in (
            ("Sales", "Sales"), ("  Sales / Realtors  /Leads ", "Sales/Realtors/Leads"), ("/Sales//Leads/", "Sales/Leads"),
            ("Big   Deals", "Big Deals"), ("a\tb/\n", "a b"), (" / // ", ""), ("", ""), (None, ""),
        ):  # fmt: skip
            self.assertEqual(agent_folders.clean(typed), path, typed)

    def test_only_whole_parts_match(self):
        for path, held in (("Sales", True), ("Sales/Leads", True), ("Salesforce", False), ("Salesforce/Leads", False), ("Old/Sales", False), ("", False)):
            self.assertEqual(agent_folders.inside(path, "Sales"), held, path)

    def test_a_rewrite_touches_the_prefix_and_nothing_else(self):
        names = ["Sales", " Sales / Leads", "Salesforce", "Mine", "Old/Sales"]
        self.assertEqual(agent_folders.rewrite(names, "Sales", "Team/Clients"), ["Team/Clients", "Team/Clients/Leads", "Salesforce", "Mine", "Old/Sales"])
        self.assertEqual(agent_folders.rewrite(names, "Sales", ""), ["Salesforce", "Mine", "Old/Sales"])
        self.assertEqual(agent_folders.rewrite(names, "Sales", "Mine", below=False), ["Mine", " Sales / Leads", "Salesforce", "Old/Sales"])


class FolderCase(PageCase):
    """Helpers for the folder tests; no tests of its own."""

    def tags(self, ident):
        return [tag["name"] for tag in self.meta(ident)["tags"]]

    @staticmethod
    def folders(html):
        return {unescape(path): int(count) for path, count in re.findall(r'data-cy="agents-folder" data-folder="([^"]*)" data-count="(\d+)"', html)}

    @staticmethod
    def question(html):
        found = re.search(r'<dialog open data-cy="agents-ask" data-ask="(\w+)".*?</dialog>', html, re.S)
        return (found.group(1), unescape(found.group(0))) if found else ("", "")

    def folder(self, verb, tag, **form):
        reply = self.client.post(f"{BASE}/folders/{verb}", params={"tag": tag}, data=form)
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        return reply.text

    @staticmethod
    def address(html):
        """Where the page says the reader now is, or nothing when they have not moved."""
        found = re.search(r'data-address="([^"]*)"', html)
        return unescape(found.group(1)) if found else ""

    def undo(self, html):
        (address,) = self.addresses(html, "agents-undo")
        was = re.search(r'name="was" value="([^"]*)"', html)
        reply = self.client.post(address, data={"was": unescape(was.group(1))} if was else None)
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        return reply.text


class Folders(FolderCase):
    def setUp(self):
        super().setUp()
        self.lead = self.agent("Lead", tags=["Sales/Realtors/Leads"])
        self.sales = self.agent("Seller", tags=["Sales", "website-agent"])
        self.force = self.agent("Force", tags=["Salesforce"])

    def test_the_tags_are_the_tree_with_parents_and_counts(self):
        self.agent("Messy", tags=[" Sales // Realtors/Leads/", "Sales/Realtors/Leads"])
        html = self.page()
        self.assertEqual(list(self.folders(html).items()), [
            ("Sales", 1), ("Sales/Realtors", 0), ("Sales/Realtors/Leads", 2), ("Salesforce", 1), ("website-agent", 1),
        ])
        self.assertIn(f"{BASE}?lang=en-US&tag=Sales%2FRealtors%2FLeads", self.addresses(html, "agents-folder"))

    def test_a_folder_with_no_agents_of_its_own_shows_no_number(self):
        def read(hook, path):
            """What a screen reader is told, and what the eye reads."""
            (link,) = [a for a in re.findall(rf'<a class="btn" data-cy="{hook}".*?</a>', html, re.S) if f"tag={path}\"" in a]
            label = re.search(r'aria-label="([^"]*)"', link)
            return label and label.group(1), " ".join(re.sub(r"<[^>]*>", " ", link).split())

        html = self.page(tag="Sales")
        self.assertEqual(read("agents-folder", "Sales%2FRealtors"), ("Sales / Realtors", "Realtors"))
        self.assertEqual(read("agents-folder", "Sales%2FRealtors%2FLeads"), ("Sales / Realtors / Leads, 1", "Leads 1"))
        self.assertEqual(read("agents-subfolder", "Sales%2FRealtors"), (None, "Realtors"))

    def test_a_folder_shows_exactly_its_own_agents_and_lists_what_is_inside(self):
        html = self.page(tag="Sales")
        self.assertEqual(self.rows(html), [self.sales])
        self.assertEqual(self.addresses(html, "agents-subfolder"), [f"{BASE}?lang=en-US&tag=Sales%2FRealtors"])
        self.assertLess(html.index("agents-subfolder"), html.index("agents-row"))
        self.assertEqual(self.rows(self.page(tag=" Sales//Realtors/ ")), [])
        self.assertEqual(self.rows(self.page(tag="Sales/Realtors/Leads")), [self.lead])

    def test_archiving_the_last_agent_takes_the_folder_away(self):
        self.assertNotIn("Sales/Realtors", self.folders(self.press("archive", self.lead)))

    def test_a_folder_is_a_place_of_its_own(self):
        html = self.page(tag="Sales", view="archived")
        self.assertEqual(re.findall(r'data-view="\w+" data-count="\d+" aria-current', html), [])
        self.assertEqual(re.findall(r'data-folder="([^"]*)" data-count="\d+" aria-current="page"', html), ["Sales"])
        self.assertEqual(self.rows(html), [self.sales])

    def test_a_count_is_what_the_folder_shows_during_a_search(self):
        html = self.page(q="seller")
        self.assertEqual(self.folders(html)["Sales"], 1)
        self.assertEqual(self.folders(html)["Sales/Realtors/Leads"], 0)
        self.assertEqual(self.addresses(html, "agents-folder")[0], f"{BASE}?lang=en-US&q=seller&tag=Sales")

    def test_nothing_shows_through_of_an_agent_you_cannot_see(self):
        mine = self.agent("Anas", owner=self.ana, tags=["Mine"], access={})
        self.agent("Secret", owner=self.ben, tags=["Merger/Ben", "Mine"], access={})
        self.sign_in(self.ana)
        html = self.page()
        self.assertEqual((self.folders(html), self.rows(html)), ({"Mine": 1}, [mine]))
        # Nor through a question about the same name, nor a merge with it.
        for html in (self.folder("rename", "Mine"), self.folder("delete", "Mine"), self.press("label", mine), self.folder("rename", "Mine", to="Merger/Ben")):
            self.assertNotIn("Left alone", html)
            self.assertNotEqual(self.question(html)[0], "merge")
        self.assertEqual(self.tags("secret"), ["Merger/Ben", "Mine"])

    def test_a_folder_s_name_is_text(self):
        self.agent("Odd", tags=["<b>Odd</b>"])
        for html in (self.page(), self.page(tag="<b>Odd</b>"), self.folder("delete", "<b>Odd</b>")):
            self.assertNotIn("<b>Odd", html)


class LabelAndMove(FolderCase):
    def test_label_adds_a_folder_and_undo_takes_it_off(self):
        ident = self.agent("Helper", tags=["Sales"])
        self.agent("Other", tags=["Team/Office"])
        kind, ask = self.question(self.press("label", ident))
        self.assertEqual(kind, "label")
        self.assertIn('name="to" value="Team/Office"', ask)
        self.assertNotIn('name="to" value="Sales"', ask)  # it is there already
        self.assertEqual(self.tags(ident), ["Sales"])
        html = self.press("label", ident, {"to": " Team / New "}, tag="Sales")
        self.assertEqual((self.said(html), self.tags(ident)), ("Helper is now also in Team / New.", ["Sales", "Team/New"]))
        html = self.undo(html)
        self.assertEqual((self.said(html), self.tags(ident), self.rows(html)), ("Undone.", ["Sales"], [ident]))

    def test_a_label_it_has_is_not_added_twice(self):
        ident = self.agent("Helper", tags=[" Sales/"])
        html = self.press("label", ident, {"to": "Sales"})
        self.assertEqual((self.said(html), self.tags(ident)), ("Helper is in Sales already.", [" Sales/"]))
        self.assertNotIn("agents-undo", html)

    def test_move_swaps_the_open_folder_and_no_other(self):
        ident = self.agent("Helper", tags=["Sales", "Sales/Leads", "Mine"])
        kind, ask = self.question(self.press("move", ident, tag="Sales"))
        self.assertEqual((kind, 'value="Sales"' in ask), ("move", False))
        html = self.press("move", ident, {"to": "Old"}, tag="Sales")
        self.assertEqual((self.said(html), self.tags(ident)), ("Helper moved to Old.", ["Old", "Sales/Leads", "Mine"]))
        self.assertEqual(self.rows(html), [])  # the reader stays where they were
        self.assertEqual(self.rows(self.undo(html)), [ident])
        self.assertEqual(self.tags(ident), ["Sales", "Sales/Leads", "Mine"])

    def test_move_is_offered_in_a_folder_only(self):
        ident = self.agent("Helper", tags=["Sales"])
        self.assertNotIn('data-cy="agents-menu-move"', self.page())
        self.assertIn('data-cy="agents-menu-move"', self.page(tag="Sales"))
        for query in ({}, {"tag": "Elsewhere"}):
            self.press("move", ident, {"to": "Old"}, **query)
        self.assertEqual(self.tags(ident), ["Sales"])

    def test_remove_takes_the_agent_out_of_the_open_folder_alone(self):
        ident = self.agent("Helper", tags=["Sales", "Sales/Leads", "Mine"])
        for view in ("favorites", "all", "archived"):
            self.assertNotIn('data-cy="agents-menu-unlabel"', self.page(view=view))
        self.assertRegex(self.page(tag="Sales"), r'data-cy="agents-menu-unlabel"[^>]*><button[^>]*>Remove from this folder<')
        html = self.press("unlabel", ident, tag="Sales")
        self.assertEqual((self.said(html), self.tags(ident)), ("Helper is out of Sales.", ["Sales/Leads", "Mine"]))
        self.assertEqual(self.address(html), f"{BASE}?lang=en-US&tag=Sales")  # it still holds a folder
        html = self.undo(html)
        self.assertEqual((self.tags(ident), self.rows(html)), (["Sales", "Sales/Leads", "Mine"], [ident]))

    def test_removing_the_last_agent_lands_on_the_nearest_folder_that_stands(self):
        deep, top = self.agent("Deep", tags=["Sales/Realtors/Leads"]), self.agent("Top", tags=["Sales"])
        html = self.press("unlabel", deep, tag="Sales/Realtors/Leads")
        self.assertEqual((self.rows(html), self.address(html)), ([top], f"{BASE}?lang=en-US&tag=Sales"))
        self.assertEqual(self.rows(self.undo(html)), [deep])  # Undo returns to the folder too
        self.press("unlabel", deep, tag="Sales/Realtors/Leads")
        html = self.press("unlabel", top, tag="Sales")
        self.assertEqual((len(self.rows(html)), self.address(html)), (2, f"{BASE}?lang=en-US"))  # All

    def test_remove_needs_the_folder_open_and_the_right_to_edit(self):
        ident = self.agent("Helper", tags=["Sales"])
        for query in ({}, {"tag": "Elsewhere"}):
            html = self.press("unlabel", ident, **query)
            self.assertNotIn("agents-undo", html)
        self.sign_in(self.ana)
        self.press("unlabel", ident, tag="Sales")
        self.assertEqual(self.tags(ident), ["Sales"])

    def test_a_question_knows_where_the_focus_came_from(self):
        ident = self.agent("Helper", tags=["Sales"])
        for html in (self.press("label", ident), self.press("move", ident, tag="Sales"), self.folder("rename", "Sales"), self.folder("delete", "Sales")):
            opener = re.search(r'<dialog [^>]*data-return="([^"]+)"', html).group(1)
            self.assertEqual(html.count(f' id="{opener}"'), 1, opener)

    def test_nobody_labels_an_agent_they_may_not_edit(self):
        team = self.agent("Team Pick", team_favorite=True, tags=["Sales"])
        shared = self.agent("Shared", tags=["Sales"], access={"read": {"user_ids": [self.ana.id]}})
        self.sign_in(self.ana)
        self.assertNotIn('data-cy="agents-menu-label"', self.page(view="favorites"))
        for ident in (team, shared):
            for verb in ("label", "move"):
                self.press(verb, ident, {"to": "Mine"}, tag="Sales")
                self.assertEqual(self.question(self.press(verb, ident, tag="Sales")), ("", ""))
            self.assertEqual(self.tags(ident), ["Sales"])

    def test_the_rest_of_the_agent_is_as_it_was(self):
        ident = self.agent("Helper", tags=["Sales"], description="Helps.", team_favorite=True)
        before = Models.get_model_by_id(ident).model_dump()
        self.press("label", ident, {"to": "New"})
        after = Models.get_model_by_id(ident).model_dump()
        before["meta"]["tags"] = after["meta"]["tags"] = None
        self.assertEqual(before, after)
        self.assertEqual(self.app.state.MODELS[ident]["info"]["meta"]["tags"][1], {"name": "New"})  # the chat knows at once


class ChangeAFolder(FolderCase):
    def setUp(self):
        super().setUp()
        self.top = self.agent("Top", tags=["Sales", "Mine"])
        self.low = self.agent("Low", tags=["Sales/Leads"])
        self.old = self.agent("Old", tags=["Sales/Leads/Cold"], hidden=True)
        self.force = self.agent("Force", tags=["Salesforce"])
        self.all = [self.top, self.low, self.old, self.force]

    def every(self):
        return [self.tags(ident) for ident in self.all]

    def test_rename_rewrites_the_folder_and_everything_inside(self):
        was = self.every()
        kind, ask = self.question(self.folder("rename", "Sales"))
        self.assertEqual(kind, "rename")
        self.assertIn("Agents that change: 3", ask)
        self.assertIn("Of these, archived: 1", ask)
        self.assertNotIn("Left alone", ask)
        self.assertEqual(self.every(), was)  # asking changes nothing
        self.assertEqual(self.address(self.folder("rename", "Sales")), "")  # nor moves the reader
        with mock.patch.object(models_router, "_reindex", mock.AsyncMock()) as index:
            html = self.folder("rename", "Sales", to="Team / Clients")
        index.assert_awaited_once()  # however many agents
        self.assertEqual(self.every(), [["Team/Clients", "Mine"], ["Team/Clients/Leads"], ["Team/Clients/Leads/Cold"], ["Salesforce"]])
        self.assertEqual((self.said(html), self.rows(html)), ("Sales is now Team / Clients. Agents changed: 3.", [self.top]))
        self.assertEqual(self.address(html), f"{BASE}?lang=en-US&tag=Team%2FClients")
        html = self.undo(html)
        self.assertEqual(self.address(html), f"{BASE}?lang=en-US&tag=Sales")
        self.assertEqual((self.every(), self.rows(html)), (was, [self.top]))

    def test_a_rename_onto_a_folder_that_exists_asks_first(self):
        both = self.agent("Both", tags=["Clients", "Sales"])
        was = self.every()
        kind, ask = self.question(self.folder("rename", "Sales", to="Clients"))
        self.assertEqual(kind, "merge")
        self.assertIn("Clients already exists", ask)
        self.assertEqual(self.every(), was)
        html = self.folder("rename", "Sales", to="Clients", sure="1")
        self.assertEqual((self.tags(self.top), self.tags(both)), (["Clients", "Mine"], ["Clients"]))
        self.undo(html)
        self.assertEqual((self.every(), self.tags(both)), (was, ["Clients", "Sales"]))

    def test_a_rename_that_cannot_be_asks_again(self):
        was = self.every()
        for to in ("Sales", "Sales/Old", " / "):
            self.assertEqual(self.question(self.folder("rename", "Sales", to=to, sure="1"))[0], "rename", to)
        self.assertEqual(self.every(), was)
        self.assertEqual(self.question(self.folder("rename", "Sales/Leads", to="Sales"))[0], "merge")

    def test_delete_asks_and_the_agents_stay(self):
        was = self.every()
        kind, ask = self.question(self.folder("delete", "Sales/Leads"))
        self.assertEqual(kind, "delete")
        self.assertIn("The agents stay", ask)
        self.assertIn("Folders inside it that go too: 1", ask)
        self.assertRegex(ask, r'data-cy="agents-ask-cancel"[^>]* autofocus')
        self.assertEqual(self.every(), was)
        html = self.folder("delete", "Sales/Leads", sure="1")
        self.assertEqual(self.every(), [["Sales", "Mine"], [], [], ["Salesforce"]])
        self.assertEqual(self.rows(html), [self.top])  # the reader lands in Sales
        self.assertEqual(self.address(html), f"{BASE}?lang=en-US&tag=Sales")
        html = self.undo(html)
        self.assertEqual((self.every(), self.rows(html)), (was, [self.low]))
        self.assertEqual(len(self.rows(self.folder("delete", "Sales", sure="1"))), 3)  # no parent left: All

    def test_what_you_may_not_edit_is_left_alone_and_counted_before_and_after(self):
        mine = self.agent("Anas", owner=self.ana, tags=["Sales"])
        self.agent("Hidden Away", owner=self.ben, tags=["Sales"], access={})
        self.sign_in(self.ana)
        # Top and Low are open to every chat. Old is archived and the last is private: neither is mentioned.
        for verb, form in (("rename", {"to": "Clients"}), ("delete", {"sure": "1"})):
            _, ask = self.question(self.folder(verb, "Sales"))
            self.assertIn("Agents that change: 1", ask)
            self.assertIn("Left alone, because you may not edit them: 2", ask)
            html = self.folder(verb, "Sales", **form)
            self.assertIn("Left alone: 2.", self.said(html))
            self.assertEqual((self.tags(self.top), self.tags("hidden-away")), (["Sales", "Mine"], ["Sales"]))
            self.undo(html)
            self.assertEqual(self.tags(mine), ["Sales"])

    def test_a_folder_with_nothing_you_may_edit_offers_no_change(self):
        self.agent("Facilitated", owner=self.ben, tags=["Theirs"], access={"write": {"group_ids": ["g"]}})
        self.sign_in(person("facilitator"))
        with mock.patch.object(models_router, "has_facilitator_access", lambda *a: True):
            html = self.page(tag="Theirs")
            self.assertEqual(self.rows(html), ["facilitated"])
            for hook in ("agents-folder-rename", "agents-folder-delete", "agents-menu-label", "agents-menu-move"):
                self.assertNotIn(f'data-cy="{hook}"', html)
            html = self.folder("delete", "Theirs", sure="1")
            self.assertEqual((self.said(html), self.tags("facilitated")), ("No agent you may edit is in this folder.", ["Theirs"]))

    def test_undo_leaves_what_someone_changed_meanwhile(self):
        html = self.folder("rename", "Sales", to="Clients")
        self.press("label", self.low, {"to": "Urgent"})
        Models.delete_model_by_id(self.old)
        self.assertEqual(self.said(self.undo(html)), "Undone. Changed since, and left as they are: 2.")
        self.assertEqual((self.tags(self.top), self.tags(self.low)), (["Sales", "Mine"], ["Clients/Leads", "Urgent"]))

    def test_undo_is_no_way_around_the_permissions(self):
        forged = json.dumps({self.top: [["Hacked"], ["Sales", "Mine"]]})
        self.sign_in(self.ana)
        self.folder("undo", "Sales", was=forged)
        self.assertEqual(self.tags(self.top), ["Sales", "Mine"])
        for broken in ("", "{", "[1]", '{"top": "Sales"}'):
            self.assertEqual(self.said(self.folder("undo", "Sales", was=broken)), "Nothing to undo.")


if __name__ == "__main__":
    unittest.main()
