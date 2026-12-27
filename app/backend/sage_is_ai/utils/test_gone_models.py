"""Agents whose model is gone: what counts, what moves, what stays, who may press what.

Runs inside the image or the dev container with a throwaway key and database:
    python3 -B -m unittest sage_is_ai.utils.test_gone_models
"""

import asyncio
import json
import re
import types
import unittest
from html import unescape
from unittest import mock

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)

from sage_is_ai import env
from sage_is_ai.config import AGENT_MODEL_WATCH, AGENT_REPLACEMENT, PersistentConfig, get_config
from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.users import Users
from sage_is_ai.pages.test_agents_page import BASE, PageCase, config
from sage_is_ai.routers import ollama, openai
from sage_is_ai.utils import gone_models as gone

HOUR, DAY = 3600, 24
A, B, LOCAL = "https://a.invalid/v1", "https://b.invalid/v1", "http://ollama.invalid"
# What a provider can answer that says nothing about any model.
NOTHING = {
    "an outage or a timeout": None,
    "an empty list": {"data": []},
    "a wrong key": {"error": {"message": "Incorrect API key"}},
    "a refusal in another shape": {"message": "Forbidden", "detail": "no"},
    "an error beside a list": {"error": "partial", "data": [{"id": "other"}]},
    "not a list at all": "<html>",
}


def listing(*names, **more):
    return {"data": [{"id": name, **more} for name in names]}


class Box(PageCase):
    """One box with two providers and an Ollama, and a clock; no tests of its own."""

    def setUp(self):
        super().setUp()
        for saved, empty in ((AGENT_REPLACEMENT, {"model": "", "reasoning_effort": ""}), (AGENT_MODEL_WATCH, {})):
            saved.change(lambda _was, empty=empty: empty)
        self.config = config()
        vars(self.config).update(
            ENABLE_OPENAI_API=True, OPENAI_API_BASE_URLS=[A, B], OPENAI_API_KEYS=["key-a", "key-b"], OPENAI_API_CONFIGS={},
            ENABLE_OLLAMA_API=False, OLLAMA_BASE_URLS=[LOCAL], OLLAMA_API_CONFIGS={},
        )
        self.app.state.config = self.config
        self.app.state.OPENAI_MODELS = self.app.state.OLLAMA_MODELS = {}
        self.now, self.asked = 1_800_000_000, []
        self.says = {A: listing("old", "other"), B: listing("new", "spare"), LOCAL: {"models": [{"model": "llama3:7b", "name": "llama3:7b"}]}}
        self.meanwhile = lambda: None

        async def answer(url, key=None, user=None, config=None):
            self.asked.append((url, key, user))
            self.meanwhile()
            base = url.removesuffix("/models").removesuffix("/api/tags")
            return json.loads(json.dumps(self.says[base]))

        for target, name, value in (
            (openai, "send_get_request", answer), (ollama, "send_get_request", answer),
            (gone, "time", types.SimpleNamespace(time=lambda: self.now)),
        ):  # fmt: skip
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.request = types.SimpleNamespace(app=self.app, state=types.SimpleNamespace())
        self.app.state.BASE_MODELS = [{"id": n, "name": n, "owned_by": "openai", "urlIdx": i} for i, n in ((0, "old"), (1, "new"))]

    def on(self, model, name="Helper", params=None, **kw):
        """An agent on this model."""
        ident = self.agent(name, **kw)
        self.edit(ident, base_model_id=model, params=params or {})
        return ident

    def edit(self, ident, **changes):
        form = ModelForm(**{**Models.get_model_by_id(ident).model_dump(), **changes})
        Models.update_model_by_id(ident, form)

    def at(self, ident):
        agent = Models.get_model_by_id(ident)
        return agent.base_model_id, agent.params.model_dump().get("reasoning_effort")

    def name(self, model="new", effort=""):
        AGENT_REPLACEMENT.change(lambda _was: {"model": model, "reasoning_effort": effort})

    def tick(self):
        asyncio.run(gone.tick(self.request))

    def hours(self, count):
        for _ in range(count):
            self.now += HOUR
            self.tick()

    def restart(self):
        self.app.state.gone_models_looked = False

    def state(self, model="old"):
        return AGENT_MODEL_WATCH.fresh()["models"][model]["state"]

    def retire(self):
        self.says[A] = listing("other")

    def lose(self):
        """Seen once, then gone for long enough."""
        self.tick()
        self.retire()
        self.hours(DAY + 1)

    def why(self, ident, **kw):
        return gone.why_it_stays(self.request, Models.get_model_by_id(ident), gone.last_look(), **kw)


class WhatCounts(Box):
    def setUp(self):
        super().setUp()
        self.name()
        self.ident = self.on("old")

    def test_gone_after_24_hours_of_looks_and_not_before(self):
        self.tick()
        self.retire()
        self.hours(DAY)  # the first of these only starts the clock
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("missing", "old"))
        self.hours(1)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("gone", "new"))

    def test_with_no_replacement_named_nothing_ever_moves_and_the_admin_sees_it(self):
        self.name("")
        self.lose()
        self.hours(50)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("gone", "old"))
        html = self.page()
        self.assertIn("Agents whose model is gone or missing: 1.", html)
        self.assertIn("No replacement is named, so nothing moves.", html)

    def test_no_answer_never_counts_however_long(self):
        self.tick()
        for case, reply in NOTHING.items():
            with self.subTest(case):
                self.says[A] = reply
                self.hours(DAY + 2)
                self.assertEqual((self.state(), self.at(self.ident)[0]), ("silent", "old"))

    def test_an_outage_in_the_middle_does_not_count(self):
        self.tick()
        self.retire()
        self.hours(20)
        self.says[A] = None
        self.hours(DAY + 2)
        self.retire()
        self.hours(4)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("missing", "old"))
        self.hours(2)
        self.assertEqual(self.at(self.ident)[0], "new")

    def test_a_connection_switched_off_never_counts(self):
        self.tick()
        for off in ({"OPENAI_API_CONFIGS": {"0": {"enable": False}}}, {"ENABLE_OPENAI_API": False}):
            with mock.patch.multiple(self.config, **off):
                self.hours(DAY + 2)
                self.assertEqual((self.state(), self.at(self.ident)[0]), ("off", "old"))
                self.assertNotEqual(self.why(self.ident, by_admin=True), "")

    def test_a_connection_removed_or_given_another_key_or_prefix_never_counts(self):
        self.tick()
        self.retire()
        for change in (
            {"OPENAI_API_BASE_URLS": [B], "OPENAI_API_KEYS": ["key-b"]},
            {"OPENAI_API_KEYS": ["another-account", "key-b"]},
            {"OPENAI_API_CONFIGS": {"0": {"prefix_id": "a"}}},
        ):
            with mock.patch.multiple(self.config, **change):
                self.hours(DAY + 2)
                self.assertEqual((self.state(), self.at(self.ident)[0]), ("off", "old"))
                self.assertNotEqual(self.why(self.ident, by_admin=True), "")

    def test_a_model_an_admin_took_off_the_list_never_counts(self):
        self.tick()
        self.config.OPENAI_API_CONFIGS = {"0": {"model_ids": ["other"]}}
        self.hours(DAY + 2)  # its provider still has it
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("off", "old"))

    def test_a_chosen_list_hides_nothing_once_the_provider_was_seen_to_have_it(self):
        self.config.OPENAI_API_CONFIGS = {"0": {"model_ids": ["old", "other"]}}
        self.lose()  # the box still offers it, by the admin's own list
        self.assertEqual(self.at(self.ident)[0], "new")

    def test_a_chosen_name_the_provider_never_listed_is_no_proof(self):
        self.config.OPENAI_API_CONFIGS = {"0": {"model_ids": ["old", "other"]}}
        self.retire()
        self.hours(DAY + 2)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("here", "old"))

    def test_back_after_23_hours_starts_from_nothing(self):
        self.tick()
        self.retire()
        self.hours(24)
        self.says[A] = listing("old", "other")
        self.hours(1)
        self.assertEqual((self.state(), "counted" in AGENT_MODEL_WATCH.fresh()["models"]["old"]), ("here", False))
        self.retire()
        self.hours(DAY)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("missing", "old"))

    def test_a_box_that_slept_two_days_moves_nothing_on_its_first_look(self):
        self.tick()
        self.retire()
        self.hours(23)
        self.now += 48 * HOUR
        self.tick()
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("missing", "old"))
        self.hours(1)
        self.assertEqual(self.at(self.ident)[0], "old")  # 23 hours watched, not 71
        self.hours(1)
        self.assertEqual(self.at(self.ident)[0], "new")

    def test_nor_when_the_24_hours_were_full_before_it_slept_or_restarted(self):
        self.name("")
        self.lose()
        self.name()
        self.now += 48 * HOUR
        self.tick()
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("gone", "old"))
        self.restart()
        self.hours(1)
        self.assertEqual(self.at(self.ident)[0], "old")
        self.hours(1)
        self.assertEqual(self.at(self.ident)[0], "new")

    def test_the_time_a_box_was_off_does_not_count(self):
        self.tick()
        self.retire()
        for _ in range(DAY * 2):
            self.restart()
            self.hours(1)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("missing", "old"))

    def test_another_connection_that_lists_it_keeps_it_here(self):
        self.says[B] = listing("new", "old")
        self.lose()
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("here", "old"))

    def test_a_model_no_look_ever_saw_is_shown_and_left_to_an_admin(self):
        self.retire()
        self.hours(DAY + 2)
        self.assertEqual((self.state(), self.at(self.ident)[0]), ("unknown", "old"))
        self.assertEqual(self.why(self.ident, by_admin=True), "")
        for doubt in ({"OPENAI_API_CONFIGS": {"0": {"enable": False}}}, {"ENABLE_OLLAMA_API": True}):
            self.says[LOCAL] = None
            with mock.patch.multiple(self.config, **doubt):
                self.hours(1)  # it may be on the one that is off, or does not answer
                self.assertEqual(self.state(), "unsure")
                self.assertIn("the model may be there", self.why(self.ident, by_admin=True))
                self.assertIn("Its model is missing", self.page())

    def test_the_owner_s_own_connection_is_their_browser_s_business(self):
        Users.update_user_settings_by_id(self.admin.id, {"ui": {"directConnections": {"OPENAI_API_BASE_URLS": [A]}}})
        self.retire()
        self.hours(2)
        self.assertNotEqual(self.why(self.ident, by_admin=True), "")
        self.assertNotIn('data-cy="agents-model"', self.page())

    def test_it_asks_with_the_box_s_keys_and_nobody_s_name(self):
        self.tick()
        self.assertEqual(self.asked, [(f"{A}/models", "key-a", None), (f"{B}/models", "key-b", None)])

    def test_an_agent_on_an_agent_waits_for_its_own_base(self):
        top = self.on(self.ident, "Top")
        self.lose()
        self.assertEqual((self.at(self.ident)[0], self.at(top)[0]), ("new", self.ident))

    def test_ollama_s_names_may_leave_off_the_tag(self):
        self.config.ENABLE_OLLAMA_API = True
        ident = self.on("llama3", "Local")
        self.tick()
        self.assertEqual(self.state("llama3"), "here")
        self.says[LOCAL] = {"models": [{"model": "phi:1", "name": "phi:1"}]}
        self.hours(DAY + 1)
        self.assertEqual(self.at(ident)[0], "new")

    def test_the_environment_s_own_connection_counts_too(self):
        self.app.state.try_sage_hidden_connections = [{"id": "hidden-1", "url": A, "key": "k"}]
        self.config.OPENAI_API_BASE_URLS, self.config.OPENAI_API_KEYS = [B], ["key-b"]
        self.lose()
        self.assertEqual(self.at(self.ident)[0], "new")


class Moving(Box):
    def test_only_the_model_and_the_thinking_change(self):
        self.name("new", "high")
        ident = self.on("old", params={"system": "Be kind.", "reasoning_effort": "low", "temperature": 0.2},
                        owner=self.ana, access={}, tags=["Team"], description="Helps.")
        bystander = self.on("other", "Bystander", params={"reasoning_effort": "low"})
        before = Models.get_model_by_id(ident).model_dump()
        self.lose()
        after = Models.get_model_by_id(ident).model_dump()
        note = after["meta"].pop(gone.NOTE)
        self.assertEqual((note["was"], note["now"]), ({"model": "old", "effort": "low"}, {"model": "new", "effort": "high"}))
        self.assertEqual((after["base_model_id"], after["params"]["reasoning_effort"]), ("new", "high"))
        for each in (before, after):
            for changed in ("base_model_id", "updated_at"):
                each.pop(changed)
            each["params"].pop("reasoning_effort")
        self.assertEqual(before, after)
        self.assertEqual(self.at(bystander), ("other", "low"))
        self.assertEqual(self.app.state.MODELS[ident]["info"]["base_model_id"], "new")  # the chat knows at once

    def test_an_empty_thinking_level_leaves_it_to_the_model(self):
        self.name("new")
        ident = self.on("old", params={"reasoning_effort": "low"})
        self.lose()
        self.assertEqual(self.at(ident), ("new", None))

    def test_it_moves_once_and_never_in_a_chain(self):
        self.name("new")
        ident = self.on("old")
        self.lose()
        self.says[B] = listing("spare")
        self.hours(DAY + 2)
        self.assertEqual(self.at(ident)[0], "new")  # the replacement is gone too: nothing to go to
        self.assertIn("new is the replacement and is not offered now, so nothing moves.", self.page())
        self.name("spare")
        self.hours(DAY + 2)
        self.assertEqual((self.at(ident)[0], self.why(ident, by_admin=True)), ("new", "It has moved once already."))
        html = self.page()
        self.assertIn("Its model is gone", html)
        self.assertIn("Agents whose model is gone or missing: 1.", html)

    def test_a_model_a_person_picks_afterwards_starts_afresh(self):
        self.name("new")
        ident = self.on("old")
        self.lose()
        self.edit(ident, base_model_id="other")
        self.assertIsNone(gone.past(Models.get_model_by_id(ident)))
        self.assertNotIn("Moved to", self.page())

    def test_an_edit_made_during_the_look_stands(self):
        self.name("new")
        ident, other = self.on("old"), self.on("old", "Other")
        self.tick()
        self.retire()
        self.hours(DAY)
        self.meanwhile = lambda: self.edit(ident, base_model_id="spare", name="Renamed")
        self.hours(1)
        self.assertEqual((self.at(ident)[0], Models.get_model_by_id(ident).name, self.at(other)[0]), ("spare", "Renamed", "new"))

    def test_an_edit_made_between_the_reading_and_the_saving_stands(self):
        self.name("new")
        ident = self.on("old", params={"system": "One."})
        self.tick()
        self.retire()
        self.hours(DAY)
        decide, done = gone.why_it_stays, []

        def slow(request, agent, watch, by_admin=False):
            answer = decide(request, agent, watch, by_admin)
            if len(done) == 1:  # the question asked inside the save
                self.edit(ident, params={"system": "Two."})  # another worker's save
            done.append(answer)
            return answer

        with mock.patch.object(gone, "why_it_stays", slow):
            self.hours(1)
        self.assertEqual((done, self.at(ident)[0]), (["", ""], "old"))
        self.assertEqual(Models.get_model_by_id(ident).params.model_dump()["system"], "Two.")
        self.hours(1)
        self.assertEqual(self.at(ident)[0], "new")  # and the next look moves it, edit and all
        self.assertEqual(Models.get_model_by_id(ident).params.model_dump()["system"], "Two.")

    def test_two_workers_look_once_an_hour_and_move_an_agent_once(self):
        self.name("new")
        ident = self.on("old", params={"reasoning_effort": "low"})
        self.lose()
        asked, note = len(self.asked), self.meta(ident)[gone.NOTE]
        self.now += 300
        self.tick()  # the other worker wakes: this hour's look is made
        self.assertEqual(len(self.asked), asked)
        self.edit(ident, base_model_id="old")
        watch = gone.last_look()

        async def both():
            return await asyncio.gather(*(gone.move_agents(self.request, watch) for _ in range(2)))

        moved = asyncio.run(both())
        self.assertEqual(sorted(map(len, moved)), [0, 1])
        self.assertEqual(self.meta(ident)[gone.NOTE]["was"]["model"], note["was"]["model"])

    def test_saving_what_was_seen_never_writes_over_another_worker_s_setting(self):
        other = PersistentConfig("TEST_ONLY", "test.only", "first")
        other.save()
        other.change(lambda _was: "second")
        sage_is_ai.config.CONFIG_DATA["test"]["only"] = "first"  # what this worker still remembers
        self.tick()
        self.assertEqual(get_config()["test"]["only"], "second")


class WhatStays(Box):
    PUBLIC = {"embed": {"enabled": True, "kind": "public"}}

    def setUp(self):
        super().setUp()
        self.name()

    def test_a_public_website_s_agent_unless_the_replacement_is_allowed(self):
        public, team = self.on("old", "Public", **self.PUBLIC), self.on("old", "Team", embed={"enabled": True, "kind": "team"})
        with mock.patch.object(env, "EMBED_PUBLIC_MODELS", ["old"]):
            self.lose()
            self.assertEqual((self.at(public)[0], self.at(team)[0]), ("old", "new"))
            self.assertIn("the replacement is not allowed for public chats", unescape(self.page()))
        with mock.patch.object(env, "EMBED_PUBLIC_MODELS", ["old", "new"]):
            self.hours(1)
        self.assertEqual(self.at(public)[0], "new")

    def test_an_agent_that_would_lose_the_privacy_filter(self):
        ident = self.on("old")
        self.config.PRIVACY_CONFIG = {"connections": {"0": True, "1": False}}
        self.lose()
        for by_admin in (False, True):
            self.assertIn("privacy filter", self.why(ident, by_admin=by_admin))
        self.assertEqual(self.at(ident)[0], "old")
        self.assertIn("The privacy filter would be off after the move", self.page())
        self.config.PRIVACY_CONFIG = {"connections": {"0": True, "1": True}}
        self.hours(1)
        self.assertEqual(self.at(ident)[0], "new")

    def test_the_filter_s_answer_for_each_pair(self):
        ident = self.on("old")
        self.name("")
        self.lose()
        self.name()
        asyncio.run(gone.check(self.request))
        for cfg, may in (
            ({"connections": {"0": False, "1": False}}, True),
            ({"connections": {"0": False, "1": True}}, True),
            ({"connections": {"1": False}}, False),  # nobody chose for the old one: on
            ({"enabled": False, "connections": {"0": True, "1": False}}, True),
            ({"connections": {"0": True, "1": False}, "models": {ident: True}}, True),  # its own rule goes with it
            ({"models": {"new": False}}, False),
            ({"models": {"old": False, "new": False}}, True),
        ):
            self.config.PRIVACY_CONFIG = cfg
            self.assertEqual(self.why(ident) == "", may, cfg)

    def test_it_stays_when_nobody_can_tell_whether_the_filter_was_on(self):
        self.app.state.BASE_MODELS = [m for m in self.app.state.BASE_MODELS if m["id"] != "old"]
        ident = self.on("old")
        self.retire()
        self.config.PRIVACY_CONFIG = {"connections": {"0": False, "1": False}}
        self.hours(2)
        self.assertEqual(self.state(), "unknown")
        self.assertIn("nobody can tell", self.why(ident, by_admin=True))
        self.config.PRIVACY_CONFIG = {}
        self.assertEqual(self.why(ident, by_admin=True), "")  # it is on after the move, whatever it was

    def test_a_replacement_two_connections_offer_counts_as_unfiltered_when_one_is(self):
        ident = self.on("old")
        self.name("spare")
        self.says[A] = listing("old", "other", "spare")
        self.tick()
        self.says[A] = listing("other", "spare")
        self.config.PRIVACY_CONFIG = {"connections": {"0": True, "1": False}}
        self.hours(DAY + 1)
        self.assertEqual(self.at(ident)[0], "old")

    def test_pictures_and_tools_when_the_app_knows(self):
        plain = self.on("old", "Plain")
        sees = self.on("old", "Sees", capabilities={"vision": True})
        works = self.on("old", "Works", params={"function_calling": "native"}, toolIds=["t"])
        loose = self.on("old", "Loose", toolIds=["t"])  # its tools go through the prompt: any model
        text_only = {"architecture": {"input_modalities": ["text"]}, "supported_parameters": ["temperature"]}
        self.says[B] = listing("new", **text_only)
        self.lose()
        self.assertEqual([self.at(i)[0] for i in (plain, sees, works, loose)], ["new", "old", "old", "new"])
        self.assertIn("pictures", self.why(sees))
        self.assertIn("tools", self.why(works))
        self.says[B] = listing("new", architecture={"input_modalities": ["text", "image"]}, supported_parameters=["tools"])
        self.hours(1)
        self.assertEqual([self.at(i)[0] for i in (sees, works)], ["new", "new"])

    def test_what_the_old_model_could_not_do_either_is_no_loss(self):
        text_only = {"architecture": {"input_modalities": ["text"]}}
        self.says = {**self.says, A: listing("old", "other", **text_only), B: listing("new", **text_only)}
        ident = self.on("old", capabilities={"vision": True})
        self.lose()
        self.assertEqual(self.at(ident)[0], "new")

    def test_the_admin_s_own_word_about_pictures(self):
        Models.insert_new_model(ModelForm(id="new", name="New", params={}, meta={"capabilities": {"vision": False}}), self.admin.id)
        ident = self.on("old", capabilities={"vision": True})
        self.lose()
        self.assertEqual(self.at(ident)[0], "old")

    def test_a_replacement_an_admin_switched_off(self):
        Models.insert_new_model(ModelForm(id="new", name="New", params={}, meta={}, is_active=False), self.admin.id)
        ident = self.on("old")
        self.lose()
        self.assertEqual(self.at(ident)[0], "old")


class ThePage(Box):
    def models(self, verb, form=None, **query):
        reply = self.client.post(f"{BASE}/models/{verb}", params=query, data=form)
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        return reply.text

    @staticmethod
    def question(html):
        found = re.search(r'<dialog open data-cy="agents-ask" data-ask="(\w+)".*?</dialog>', html, re.S)
        return (found.group(1), unescape(found.group(0))) if found else ("", "")

    def undo(self, html):
        (address,) = self.addresses(html, "agents-undo")
        was = unescape(re.search(r'name="was" value="([^"]*)"', html).group(1))
        return self.client.post(address, data={"was": was}).text

    @staticmethod
    def card(html, ident):
        return unescape(html.split(f'data-agent-id="{ident}"', 1)[1].split("</li>", 1)[0])

    def test_the_replacement_is_picked_from_what_is_offered_now(self):
        self.on("old")
        kind, ask = self.question(self.models("name"))
        self.assertEqual(kind, "replacement")
        self.assertEqual(re.findall(r'<option value="([^"]*)"', ask.split("agents-ask-effort")[0]), ["", "new", "old", "other", "spare"])
        html = self.models("name", {"to": "new", "effort": "high", "sure": "1"})
        self.assertEqual(self.said(html), "new is the replacement now.")
        self.assertIn("its agents move to new, thinking: high.", html)
        html = self.models("name", {"to": "made-up", "sure": "1"})
        self.assertEqual(self.said(html), "made-up is not offered now, so nothing changed.")
        self.assertEqual(AGENT_REPLACEMENT.fresh(), {"model": "new", "reasoning_effort": "high"})
        self.assertEqual(self.client.post(f"{BASE}/models/name", data={"to": "new", "effort": "a lot", "sure": "1"}).status_code, 422)
        self.models("name", {"to": "", "effort": "high", "sure": "1"})
        self.assertEqual(AGENT_REPLACEMENT.fresh(), {"model": "", "reasoning_effort": ""})

    def test_a_card_says_it_in_words(self):
        ident, fine = self.on("old"), self.on("other", "Fine")
        self.tick()
        self.assertNotIn('data-cy="agents-model"', self.page())
        self.retire()
        self.hours(2)
        self.assertIn("Its model is missing", self.card(self.page(), ident))
        self.hours(DAY)
        html = self.page()
        self.assertIn("Its model is gone</strong>: old", self.card(html, ident))
        self.assertIn("No replacement is named.", self.card(html, ident))
        self.assertNotIn('data-cy="agents-model"', self.card(html, fine))
        self.name()
        self.hours(1)
        html = self.page()
        self.assertIn("Moved to new, because old is gone", self.card(html, ident))
        self.assertIn("Moved to another model: 1.", html)

    def test_the_line_leads_to_just_those_agents(self):
        lost = [self.on("old"), self.on("old", "Archived", hidden=True)]
        self.on("other", "Fine")
        self.lose()
        html = self.page()
        self.assertIn("Agents whose model is gone or missing: 2.", html)
        (show,) = self.addresses(html, "agents-models-show")
        self.assertEqual(self.rows(self.client.get(show).text), lost)
        self.assertEqual(set(self.counts(html)), {"favorites", "all", "archived"})
        # Two agents that are fine: the line only says what would happen, under the list.
        for ident in lost:
            Models.delete_model_by_id(ident)
        html = self.page()
        self.assertGreater(html.index('data-cy="agents-models"'), html.index('data-cy="agents-list"'))
        self.assertNotIn("agents-models-show", html)

    def test_an_owner_sees_their_own_agent_and_no_admin_s_line(self):
        mine = self.on("old", owner=self.ana)
        team = self.on("old", "Team Pick", team_favorite=True)
        self.name()
        self.lose()
        self.says[A] = listing("old", "other")
        self.hours(1)
        self.sign_in(self.ana)
        html = self.page()
        self.assertIn("Moved to new, because old is gone", self.card(html, mine))
        for hook in ("agents-models", "agents-putback"):
            self.assertNotIn(f'data-cy="{hook}"', html)
        self.assertNotIn('data-cy="agents-model"', self.card(self.page(view="favorites"), team))

    def test_put_back_when_the_model_is_back_and_not_before(self):
        self.name("new", "high")
        ident = self.on("old", params={"reasoning_effort": "low", "system": "S"})
        self.lose()
        self.assertNotIn('data-cy="agents-putback"', self.page())
        self.press("putback", ident)
        self.assertEqual(self.at(ident), ("new", "high"))
        self.says[A] = listing("old", "other")
        self.hours(5)
        self.assertEqual(self.at(ident), ("new", "high"))  # never by itself
        self.assertEqual(self.addresses(self.page(), "agents-putback"), [f"{BASE}/putback/{ident}?lang=en-US"])
        html = self.press("putback", ident)
        self.assertEqual((self.said(html), self.at(ident)), ("Helper has its old model again.", ("old", "low")))
        self.assertNotIn(gone.NOTE, self.meta(ident))
        self.retire()
        self.hours(DAY)
        self.assertEqual(self.at(ident)[0], "old")  # a new 24 hours
        self.hours(1)
        self.assertEqual(self.at(ident)[0], "new")

    def test_put_back_keeps_a_thinking_level_somebody_chose_since(self):
        self.name("new", "high")
        ident = self.on("old", params={"reasoning_effort": "low"})
        self.lose()
        self.edit(ident, params={"reasoning_effort": "medium"})
        self.says[A] = listing("old", "other")
        self.press("putback", ident)
        self.assertEqual(self.at(ident), ("old", "medium"))

    def test_move_now_asks_with_the_numbers_and_offers_undo(self):
        self.name("new")
        a, b = self.on("old", "One", params={"reasoning_effort": "low"}), self.on("old", "Two")
        public = self.on("old", "Public", **WhatStays.PUBLIC)
        sees = self.on("old", "Sees", capabilities={"vision": True})
        self.tick()
        self.retire()
        self.hours(1)
        kind, ask = self.question(self.models("move"))
        self.assertEqual(kind, "models")
        for words in ("Move agents to new now?", "Agents that move: 3", "Stay: 1. It is public on a website",
                      "Nobody knows whether new takes pictures. Agents that do: 1"):
            self.assertIn(words, ask)
        self.assertEqual([self.at(i)[0] for i in (a, b, sees)], ["old"] * 3)  # asking changes nothing
        html = self.models("move", {"to": "new", "sure": "1"})
        self.assertEqual(self.said(html), "Agents moved to new: 3. Left alone: 1.")
        self.assertEqual([self.at(i)[0] for i in (a, b, sees, public)], ["new"] * 3 + ["old"])
        self.edit(b, base_model_id="other")  # somebody picked another model meanwhile
        html = self.undo(html)
        self.assertEqual(self.said(html), "Undone. Changed since, and left as they are: 1.")
        self.assertEqual((self.at(a), self.at(b)[0], self.at(sees)[0]), (("old", "low"), "other", "old"))
        self.hours(DAY + 2)  # undone by an admin: the timer leaves them alone
        self.assertEqual((self.at(a)[0], self.why(a), self.why(a, by_admin=True)), ("old", "An admin undid its move.", ""))
        self.models("move", {"to": "new", "sure": "1"})
        self.assertEqual(self.at(a)[0], "new")

    def test_move_now_asks_again_when_the_replacement_changed_since(self):
        self.name("new")
        ident = self.on("old")
        self.lose_quietly()
        self.name("spare")
        self.assertEqual(self.question(self.models("move", {"to": "new", "sure": "1"}))[0], "models")
        self.assertEqual(self.at(ident)[0], "old")

    def lose_quietly(self):
        self.tick()
        self.retire()
        self.hours(1)

    def test_move_now_moves_nothing_during_an_outage(self):
        self.name("new")
        ident = self.on("old")
        self.lose_quietly()
        self.says[A] = None
        html = self.models("move", {"to": "new", "sure": "1"})
        self.assertEqual((self.said(html), self.at(ident)[0]), ("Agents moved to new: 0.", "old"))
        self.assertNotIn("agents-undo", html)

    def test_nobody_but_an_admin_moves_anything(self):
        self.name("new")
        ident = self.on("old", owner=self.ana)
        self.lose()
        self.says[A] = listing("old", "other")
        self.sign_in(self.ana)
        at = self.meta(ident)[gone.NOTE]["at"]
        for verb, form in (("name", {}), ("name", {"to": "spare", "sure": "1"}), ("move", {}), ("move", {"to": "new", "sure": "1"}),
                           ("undo", {"was": json.dumps({ident: at})})):
            html = self.models(verb, form)
            self.assertIn("permission", self.said(html), verb)
            self.assertEqual(self.question(html)[0], "")
        self.assertIn("permission", self.said(self.press("putback", ident)))
        self.assertEqual((self.at(ident)[0], AGENT_REPLACEMENT.fresh()["model"]), ("new", "new"))

    def test_a_broken_undo_undoes_nothing(self):
        for broken in ("", "{", "[1]", '{"helper": "x"}'):
            self.assertEqual(self.said(self.models("undo", {"was": broken})), "Nothing to undo.")

    def test_names_are_text(self):
        self.on("<b>old</b>")
        self.hours(2)
        self.assertNotIn("<b>old", self.page())


if __name__ == "__main__":
    unittest.main()
