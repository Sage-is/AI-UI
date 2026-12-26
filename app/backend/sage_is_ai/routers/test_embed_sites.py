"""Sites by program: an admin's own program sets up embedding sites with its own key
(routers/embed_sites.py; docs/api-server.md, "Set up embedding sites from a program").

Runs inside the image or the dev container with a throwaway key and database:
    python3 -B -m unittest sage_is_ai.routers.test_embed_sites
"""

import asyncio
import logging
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from sage_is_ai.internal.db import get_db
from sage_is_ai.models.sites import By, SiteChanges, SiteKey, SiteKeys, Sites
from sage_is_ai.models.models import ModelForm
from sage_is_ai.models.users import Users
from sage_is_ai.pages import sites_panel
from sage_is_ai.routers import embed as embed_router
from sage_is_ai.routers import embed_sites
from sage_is_ai.routers.test_embed import ORIGIN, EmbedCase, agent
from sage_is_ai.utils import embed

BASE = "/api/embed/v1/sites"
SINK = "https://crm.example/intake/token-in-the-path?key=token-in-the-query"
SINK_SECRET = "hsk_test_" + "c" * 32
ADMIN = By("user:u-1", "Ada Admin")
BOX = types.SimpleNamespace(base_url="http://box.test/")


class Form(dict):
    def getlist(self, name):
        value = self.get(name)
        return list(value) if isinstance(value, (list, tuple)) else ([value] if value else [])


def run(awaitable):
    return asyncio.new_event_loop().run_until_complete(awaitable)


def no_keys():
    with get_db() as db:
        db.query(SiteKey).delete()
        db.commit()


class SitesCase(EmbedCase):
    def setUp(self):
        super().setUp()
        no_keys()
        self.addCleanup(no_keys)
        patcher = mock.patch.object(embed_sites, "WRONG_KEYS", embed.Window(100, 60))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.key, self.token = SiteKeys.add("CRM sync", ADMIN, agents=[self.team, self.public], max_daily_cap=300_000)
        Sites.update(self.site_id, {"programs_may_change": True})  # a person made it, and lets programs change it
        self.new_id = "new-" + uuid.uuid4().hex[:8]

    def call(self, method, path="", token=None, **sent):
        return self.client.request(method, BASE + path, headers={"Authorization": "Bearer " + (token or self.token)}, **sent)

    def add(self, **fields):
        return self.call("POST", json={"id": self.new_id, **fields})

    def change(self, site_id=None, **fields):
        return self.call("PATCH", "/" + (site_id or self.site_id), json=fields)

    def addresses(self):
        return (("GET", ""), ("POST", ""), ("GET", "/" + self.site_id), ("PATCH", "/" + self.site_id),
                ("POST", f"/{self.site_id}/secret"))


class Door(SitesCase):
    """Who gets in, and what the key opens."""

    def test_with_no_key_every_address_answers_404(self):
        no_keys()
        digest = Sites.get(self.site_id).secret_digest
        for method, path in self.addresses():
            for sent in ({}, {"json": {"id": "x-1"}}, {"content": b"{not json"}):
                for headers in ({}, {"Authorization": "Bearer " + self.token}):
                    self.assertEqual(self.client.request(method, BASE + path, headers=headers, **sent).status_code, 404, (method, path))
        self.assertEqual(Sites.get(self.site_id).secret_digest, digest)

    def test_with_the_embed_off_the_key_opens_nothing(self):
        with mock.patch.object(embed_router, "ENABLE_EMBED", False):
            for method, path in self.addresses():
                self.assertEqual(self.call(method, path, json={}).status_code, 404, (method, path))

    def test_a_wrong_or_ended_key_gets_one_401_that_does_not_say_which(self):
        person = "sk-" + uuid.uuid4().hex
        Users.insert_new_user(id="p-" + self.new_id, name="Pat", email=f"{self.new_id}@example.com", role="admin")
        Users.update_user_api_key_by_id("p-" + self.new_id, person)
        ended, ended_token = SiteKeys.add("Old program", ADMIN)
        self.assertEqual(self.call("GET", token=ended_token).status_code, 200)
        SiteKeys.end(ended.id)
        ident = self.token.partition(".")[0]
        ticket = self.ticket()["Authorization"].removeprefix("Bearer ")
        for name, token in (("wrong secret", ident + ".wrong"), ("unknown", "sp_nobody.x"), ("ended", ended_token),
                            ("a person's key", person), ("a site's own secret", self.secret), ("a ticket", ticket),
                            ("the digest itself", ident + "." + embed.digest("x")), ("noise", "x")):
            for method, path in self.addresses():
                refused = self.call(method, path, token=token, json={})
                self.assertEqual((refused.status_code, refused.json()), (401, {"detail": embed_sites.NO_KEY}), (name, method, path))
        self.assertEqual(self.client.get(BASE).json(), {"detail": embed_sites.NO_KEY})
        self.assertEqual(self.client.get(BASE, cookies={"token": self.token}).status_code, 401)  # a header, never a cookie

    def test_ending_the_last_key_leaves_nothing_open(self):
        SiteKeys.end(self.key.id)
        self.assertEqual(self.call("GET").status_code, 401)
        self.assertIsNone(SiteKeys.end(self.key.id))  # ended once

    def test_ending_one_key_leaves_the_others(self):
        other, token = SiteKeys.add("Second program", ADMIN)
        SiteKeys.end(self.key.id)
        self.assertEqual((self.call("GET").status_code, self.call("GET", token=token).status_code), (401, 200))

    def test_this_key_opens_no_other_route(self):
        key = {"Authorization": "Bearer " + self.token}
        self.assertEqual(self.client.get("/api/who", headers=key).status_code, 401)
        for path in ("tickets", "turn", "forms/contact", "self/tickets"):
            self.assertEqual(self.client.post("/api/embed/v1/" + path, json={}, headers=key).status_code, 401, path)
        self.assertEqual(self.client.get("/api/embed/v1/session", headers=key).status_code, 401)

    def test_wrong_keys_are_limited_by_network_and_a_right_one_always_passes(self):
        with mock.patch.object(embed_sites, "WRONG_KEYS", embed.Window(3, 60)):
            for _ in range(5):
                self.assertEqual(self.call("GET").status_code, 200)  # a right key is never counted
            self.assertEqual([self.call("GET", token="sp_x.y").status_code for _ in range(5)], [401, 401, 401, 429, 429])
            self.assertEqual(self.call("GET").status_code, 200)  # someone else's guesses do not lock the program out
            elsewhere = {"Authorization": "Bearer sp_x.y", "X-Forwarded-For": "198.51.100.7"}
            self.assertEqual(self.client.get(BASE, headers=elsewhere).status_code, 401)

    def test_there_is_no_delete(self):
        self.assertIn(self.call("DELETE", "/" + self.site_id).status_code, (404, 405))
        self.assertIsNotNone(Sites.get(self.site_id))
        methods = {method for route in embed_sites.router.routes for method in route.methods}
        self.assertEqual(methods, {"GET", "POST", "PATCH"})


class Program(SitesCase):
    """What the program may do."""

    def test_it_lists_and_reads_sites_without_a_secret(self):
        Sites.update(self.site_id, {"sink_url": SINK, "sink_secret": SINK_SECRET})
        listed = self.call("GET")
        self.assertEqual(listed.headers["cache-control"], "no-store")
        self.assertIn(self.site_id, [site["id"] for site in listed.json()["sites"]])
        read = self.call("GET", "/" + self.site_id)
        self.assertEqual(read.json(), {
            "id": self.site_id, "name": "Host", "origins": [ORIGIN], "agents": [self.team, self.public], "daily_cap": 200_000,
            "is_active": True, "programs_may_change": True, "transcripts": ["host", "none"], "terms": True, "proven": True})
        site = Sites.get(self.site_id)
        for hidden in (SINK_SECRET, "crm.example", "sink_", site.secret_digest, site.proof_token, site.user_id):
            self.assertNotIn(hidden, listed.text + read.text)
        self.assertEqual(self.call("GET", "/no-such-site").status_code, 404)

    def test_it_adds_a_site_and_gets_the_secret_once(self):
        added = self.add(name="Shop", origins=["https://shop.example.com"], agents=[self.team], daily_cap=5000)
        self.assertEqual((added.status_code, added.headers["cache-control"]), (201, "no-store"), added.text)
        secret = added.json()["secret"]
        self.assertEqual(Sites.verify(secret).id, self.new_id)
        site = self.call("GET", "/" + self.new_id)
        self.assertNotIn(secret, site.text)
        self.assertEqual({**site.json(), "secret": secret}, added.json())
        self.assertEqual((site.json()["terms"], site.json()["proven"], site.json()["transcripts"]), (False, False, ["none"]))
        minted = self.client.post("/api/embed/v1/tickets", headers={"Authorization": "Bearer " + secret},
                                  json={"agent": self.team, "actor": "user:isa", "origin": "https://shop.example.com"})
        self.assertEqual(minted.status_code, 200, minted.text)

    def test_a_key_adds_only_so_many_sites_a_day(self):
        with mock.patch("sage_is_ai.models.sites.KEY_SITES_A_DAY", 2):
            for n in (1, 2):
                self.assertEqual(self.call("POST", json={"id": f"{self.new_id}-{n}"}).status_code, 201)
            third = self.call("POST", json={"id": f"{self.new_id}-3"})
            self.assertEqual((third.status_code, "24 hours" in third.json()["detail"]), (429, True))
            self.assertIsNone(Sites.get(f"{self.new_id}-3"))
            self.assertEqual(self.change(site_id=f"{self.new_id}-1", name="Renamed").status_code, 200)
            Sites.create(f"{self.new_id}-3", {}, by=ADMIN)  # a person has no such limit
            _, other = SiteKeys.add("Another", ADMIN)
            self.assertEqual(self.call("POST", token=other, json={"id": f"{self.new_id}-4"}).status_code, 201)
            day = time.time() + 24 * 60 * 60 + 1
            with mock.patch("sage_is_ai.models.sites.time.time", return_value=day):
                self.assertEqual(self.call("POST", json={"id": f"{self.new_id}-5"}).status_code, 201)

    def test_adding_twice_changes_nothing_and_hands_out_no_secret(self):
        first = self.add(name="Shop", agents=[self.team]).json()["secret"]
        before = (Sites.get(self.new_id), len(SiteChanges.recent(500)))
        again = self.add(name="Other", agents=[])
        self.assertEqual(again.status_code, 409)
        self.assertNotIn("ss_", again.text)
        self.assertEqual((Sites.get(self.new_id), len(SiteChanges.recent(500))), before)
        self.assertIsNotNone(Sites.verify(first))

    def test_two_adds_at_the_same_moment_make_one_site(self):
        self.add(name="Shop")
        before, accounts = Sites.get(self.new_id), Users.get_num_users()
        with mock.patch.object(type(Sites), "get", return_value=None):  # the second one looked before the first was saved
            self.assertEqual(self.add(name="Other").status_code, 409)
        self.assertEqual((Sites.get(self.new_id), Users.get_num_users()), (before, accounts))

    def test_it_changes_only_what_it_names(self):
        changed = self.change(name="Renamed", daily_cap=10, is_active=False)
        self.assertEqual((changed.status_code, changed.json()["name"], changed.json()["is_active"]), (200, "Renamed", False), changed.text)
        site = Sites.get(self.site_id)
        self.assertEqual((site.origins, site.agents, site.transcripts), ([ORIGIN], [self.team, self.public], ["host", "none"]))
        self.assertEqual(self.change("no-such-site", name="X").status_code, 404)

    def test_switching_a_site_off_ends_its_open_chats(self):
        ticket = self.ticket()
        self.change(is_active=False)
        Sites.update(self.site_id, {"is_active": True}, by=ADMIN)
        self.assertEqual(self.client.get("/api/embed/v1/session", headers=ticket).status_code, 401)

    def test_a_new_secret_stops_the_old_one(self):
        renewed = self.call("POST", f"/{self.site_id}/secret")
        self.assertEqual((renewed.status_code, renewed.headers["cache-control"]), (200, "no-store"))
        self.assertEqual(self.mint().status_code, 401)
        self.assertEqual(Sites.verify(renewed.json()["secret"]).id, self.site_id)
        self.assertEqual(self.call("POST", "/no-such-site/secret").status_code, 404)


class Refusals(SitesCase):
    """What it may not do: refused by name, with nothing changed."""

    def refused_change(self, status, *named, site_id=None, **fields):
        """A change to one site only: refused by name, with nothing changed."""
        site_id = site_id or self.site_id
        before = (Sites.get(site_id), len(SiteChanges.recent(500)))
        reply = self.change(site_id, **fields)
        self.assertEqual(reply.status_code, status, (fields, reply.text))
        for name in named:
            self.assertIn(name, reply.json()["detail"])
        self.assertEqual((Sites.get(site_id), len(SiteChanges.recent(500))), before)

    def refused(self, status, *named, **fields):
        before = (Sites.get(self.site_id), len(SiteChanges.recent(500)))
        for reply in (self.change(name="Sneaked in", **fields), self.add(**{"name": "Sneaked in", **fields})):
            self.assertEqual(reply.status_code, status, (fields, reply.text))
            for name in named:
                self.assertIn(name, reply.json()["detail"])
        self.assertEqual((Sites.get(self.site_id), len(SiteChanges.recent(500))), before)
        self.assertIsNone(Sites.get(self.new_id))

    def test_the_terms_the_proof_and_the_keepers_stay_with_a_person(self):
        self.refused(403, "terms", "Sites page", terms=True)
        self.refused(403, "terms", terms=False)
        self.refused(403, "proven", proven=True)
        self.refused(403, "transcripts", transcripts=["aiui"])
        self.refused(403, "proven", "terms", terms=True, proven=True)

    def test_where_the_visitors_details_go_stays_with_a_person(self):
        self.refused(403, "sink_url", sink_url="https://elsewhere.example/intake")
        self.refused(403, "sink_url", sink_url=None)
        self.refused(403, "sink_secret", sink_secret=SINK_SECRET)

    def test_a_key_never_sets_which_sites_programs_may_change(self):
        self.refused(403, "programs_may_change", programs_may_change=True)
        self.refused(403, "programs_may_change", programs_may_change=False)

    def test_a_site_a_person_made_is_read_only_until_a_person_ticks_it(self):
        by_hand = "hand-" + self.new_id
        _, secret = Sites.create(by_hand, {"name": "By hand", "agents": [self.team]}, by=ADMIN)
        self.assertIs(self.call("GET", "/" + by_hand).json()["programs_may_change"], False)
        for fields in ({"name": "X"}, {"is_active": False}, {"origins": []}, {"daily_cap": 5}, {}):
            self.refused_change(403, "programs_may_change", site_id=by_hand, **fields)
        self.assertEqual(self.call("POST", f"/{by_hand}/secret").status_code, 403)
        self.assertIsNotNone(Sites.verify(secret))  # a new secret is a change too
        Sites.update(by_hand, {"programs_may_change": True}, by=ADMIN)
        self.assertEqual(self.change(by_hand, name="X").status_code, 200)
        self.assertEqual(self.call("POST", f"/{by_hand}/secret").status_code, 200)

    def test_a_site_a_program_added_is_open_to_programs(self):
        self.assertIs(self.add(name="Shop").json()["programs_may_change"], True)
        _, other = SiteKeys.add("Second program", ADMIN)
        self.assertEqual(self.call("PATCH", "/" + self.new_id, token=other, json={"name": "Y"}).status_code, 200)
        Sites.update(self.new_id, {"programs_may_change": False}, by=ADMIN)
        self.refused_change(403, "programs_may_change", site_id=self.new_id, name="Z")

    def test_a_key_switches_a_site_off_and_never_on(self):
        self.assertEqual(self.change(is_active=False).status_code, 200)
        self.refused_change(403, "is_active", is_active=True)
        for value in (True, False):
            self.assertIn("is_active", self.add(is_active=value).json()["detail"])  # a new site starts on
        self.assertIsNone(Sites.get(self.new_id))
        self.assertTrue(self.add().json()["is_active"])

    def test_a_key_uses_only_its_own_agents(self):
        self.refused(403, self.other, agents=[self.team, self.other])  # set up for websites, but not this key's
        bare, token = SiteKeys.add("Bare", ADMIN)
        self.assertEqual(bare.agents, [])  # none until an admin ticks them
        denied = self.call("POST", token=token, json={"id": self.new_id, "agents": [self.team]})
        self.assertEqual(denied.status_code, 403)
        self.assertIn(self.team, denied.json()["detail"])
        SiteKeys.change(bare.id, agents=[self.team], max_daily_cap=10)
        self.assertEqual(self.call("POST", token=token, json={"id": self.new_id, "agents": [self.team]}).status_code, 201)

    def test_an_agent_a_person_ticked_may_stay_but_its_site_s_secret_is_out_of_reach(self):
        Sites.update(self.site_id, {"agents": [self.team, self.other]}, by=ADMIN)
        self.assertEqual(self.change(agents=[self.other, self.public]).status_code, 200)  # kept, not ticked
        digest = Sites.get(self.site_id).secret_digest
        denied = self.call("POST", f"/{self.site_id}/secret")  # the secret would open the other agent
        self.assertEqual(denied.status_code, 403)
        self.assertIn(self.other, denied.json()["detail"])
        self.assertEqual(Sites.get(self.site_id).secret_digest, digest)
        self.assertEqual(self.change(agents=[self.public]).status_code, 200)
        self.refused_change(403, self.other, agents=[self.other])  # once off, it is not the key's to tick

    def test_a_key_keeps_to_its_highest_daily_limit(self):
        self.refused(403, "daily_cap", "300,000", daily_cap=300_001)
        self.refused(403, "daily_cap", "no limit", daily_cap=0)
        self.assertEqual(self.change(daily_cap=300_000).status_code, 200)
        SiteKeys.change(self.key.id, agents=[], max_daily_cap=10)
        self.refused(403, "daily_cap", daily_cap=11)  # the same key, held to its new limit at once
        self.assertEqual(self.add().json()["daily_cap"], 10)  # a new site starts within it

    def test_a_key_s_limits_are_checked_too(self):
        off = agent(enabled=False)
        for agents, cap in (([off], 5), (["nope"], 5), ([], 0), ([], -1), ([], ""), ([], 10**30), ([], True)):
            with self.assertRaises(embed.Refused):
                SiteKeys.add("Odd", ADMIN, agents=agents, max_daily_cap=cap)
            with self.assertRaises(embed.Refused):
                SiteKeys.change(self.key.id, agents=agents, max_daily_cap=cap)
        self.assertEqual([key.name for key in SiteKeys.all()], ["CRM sync"])
        self.assertEqual(SiteKeys.all()[0], self.key)
        SiteKeys.end(self.key.id)
        self.assertIsNone(SiteKeys.change(self.key.id, agents=[], max_daily_cap=5))

    def test_an_unknown_field_is_refused_by_name(self):
        self.refused(422, "agnets", agnets=[])
        for inside in ("terms_at", "proven_at", "proof_token", "secret_digest", "user_id", "redirect_uris"):
            self.refused(422, inside, **{inside: "x"})
        self.assertIn("id", self.change(id="other").json()["detail"])

    def test_an_agent_that_is_not_set_up_is_refused_by_name(self):
        off = agent(enabled=False)
        self.refused(422, off, agents=[self.team, off])
        self.refused(422, "no-such-agent", agents=["no-such-agent"])

    def test_a_wrong_kind_of_value_is_refused_by_name(self):
        for name, value in (("is_active", "false"), ("is_active", 0), ("daily_cap", "5"), ("daily_cap", True), ("daily_cap", -1),
                            ("daily_cap", 1.5), ("daily_cap", 10**30), ("daily_cap", None), ("origins", "https://a.example"), ("origins", [7]),
                            ("agents", "guide"), ("agents", [None])):
            self.refused(422, name, **{name: value})
        self.assertIn("name", self.change(name=" ").json()["detail"])
        self.assertIn("name", self.change(name=None).json()["detail"])

    def test_a_bad_address_is_refused(self):
        for origin in ("https://*", "https://*.example.com", "https://a.example frame-ancestors *", "https://a.example;x", "https://a.example/page"):
            self.refused(422, "Not an origin", origins=[origin])

    def test_a_body_that_is_not_one_json_object_is_refused(self):
        for content in (b"", b"{not json", b"[]", b'"x"', b"\xff", b"[" * 100_000):
            for method, path in (("POST", ""), ("PATCH", "/" + self.site_id)):
                self.assertEqual(self.call(method, path, content=content).status_code, 422, content[:10])

    def test_a_bad_site_id_is_refused(self):
        for bad in ("", "A", "a b", "a", "-ab", "ab\n", "x" * 64, 7, None, ["ab"]):
            self.assertEqual(self.call("POST", json={"id": bad}).status_code, 422, bad)
        self.assertEqual(self.call("POST", json={"name": "No id"}).status_code, 422)

    def test_the_rules_for_public_chats_still_hold(self):
        def visitor(site_id):
            reply = self.client.post("/api/embed/v1/public/tickets", json={"site": site_id, "agent": self.public},
                                     headers={"Sec-Fetch-Site": "same-origin"})
            return reply.status_code, reply.json().get("detail")

        self.assertEqual(self.add(origins=["https://shop.example.com"], agents=[self.public]).status_code, 201)
        self.assertEqual(visitor(self.new_id), (403, "This site's owner has not accepted the terms"))
        self.assertEqual(visitor(self.site_id)[0], 200)  # a person accepted its terms and proved its domain
        self.assertFalse(self.change(origins=[ORIGIN, "https://other.example"]).json()["proven"])
        self.assertEqual(visitor(self.site_id), (403, "This site has not proven it holds its domain"))

    def test_a_check_of_the_old_addresses_does_not_prove_the_new_ones(self):
        site = Sites.get(self.site_id)
        self.change(origins=["https://other.example"])  # while the page was reading the old address's file
        self.assertFalse(Sites.proven(self.site_id, site.origins, by=ADMIN))
        self.assertIsNone(Sites.get(self.site_id).proven_at)


class Record(SitesCase):
    """Every change, by whom, and never a secret."""

    def changes(self, site_id):
        return [change for change in SiteChanges.recent(500) if change.site_id == site_id]

    def test_each_change_says_which_key_what_and_when(self):
        self.add(name="Shop", origins=["https://shop.example.com"])
        self.change(self.new_id, daily_cap=5000, name="Shop")
        self.call("POST", f"/{self.new_id}/secret")
        self.change(self.new_id, daily_cap=5000)  # nothing new, so nothing to record
        renewed, changed, added = self.changes(self.new_id)
        self.assertEqual([row.action for row in (added, changed, renewed)], ["added", "changed", "secret"])
        self.assertEqual({(row.by_id, row.by_name) for row in (added, changed, renewed)}, {("key:" + self.key.id, "CRM sync")})
        self.assertEqual(changed.fields, {"daily_cap": 5000})
        self.assertEqual((added.fields["name"], added.fields["origins"]), ("Shop", ["https://shop.example.com"]))
        self.assertAlmostEqual(changed.at, time.time(), delta=5)

    def test_a_person_s_changes_are_in_the_same_record(self):
        ada = types.SimpleNamespace(id="u-1", name="Ada Admin")
        site = Sites.get(self.site_id)
        saved = Form(name="By hand", origins=ORIGIN, agents=site.agents, transcripts=["none"], daily_cap="7", terms="on", programs_may_change="on")
        run(sites_panel.save_site(BOX, self.site_id, saved, ada))
        run(sites_panel.rotate_site(BOX, self.site_id, Form(confirm=self.site_id), ada))
        run(sites_panel.switch_site(BOX, self.site_id, Form(confirm=self.site_id, on="0"), ada))
        run(sites_panel.delete_site(BOX, self.site_id, Form(confirm=self.site_id), ada))
        rows = self.changes(self.site_id)[:4]
        self.assertEqual([row.action for row in rows], ["deleted", "changed", "secret", "changed"])
        self.assertEqual({(row.by_id, row.by_name) for row in rows}, {("user:u-1", "Ada Admin")})
        self.assertEqual(rows[3].fields, {"name": "By hand", "transcripts": ["none"], "daily_cap": 7})

    def test_no_secret_is_kept_or_logged(self):
        said = []
        handler = logging.Handler()
        handler.emit = lambda row: said.append(row.getMessage() + str(row.exc_info or ""))
        root, level = logging.getLogger(), logging.getLogger().level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            secrets = [self.token.partition(".")[2], SINK_SECRET, self.add().json()["secret"].partition(".")[2]]
            Sites.update(self.new_id, {"sink_url": SINK, "sink_secret": SINK_SECRET}, by=ADMIN)
            secrets.append(self.call("POST", f"/{self.new_id}/secret").json()["secret"].partition(".")[2])
            self.assertEqual(self.change(self.new_id, sink_secret=SINK_SECRET).status_code, 403)
            busy = OperationalError("UPDATE site SET sink_secret=?", {"sink_secret": SINK_SECRET}, Exception("database is locked"))
            with mock.patch.object(type(Sites), "update", side_effect=busy):
                failed = self.change(self.new_id, name="X")
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        self.assertEqual(failed.status_code, 503)
        with get_db() as db:
            kept = "\n".join(str(tuple(row)) for table in ("site_key", "site_change") for row in db.execute(text(f"SELECT * FROM {table}")))
        for secret in (*secrets, "token-in-the-path", "token-in-the-query"):
            self.assertNotIn(secret, kept)
            self.assertNotIn(secret, "\n".join(said))
            self.assertNotIn(secret, failed.text)
        (changed,) = [row for row in self.changes(self.new_id) if row.action == "changed"]
        self.assertEqual(set(changed.fields), {"sink_url", "sink_secret"})  # both are named all the same
        self.assertTrue(changed.fields["sink_url"].startswith("https://crm.example/"))

    def test_the_audit_log_keeps_no_body_of_an_embed_route(self):
        from sage_is_ai.utils import audit

        written = []
        guarded = audit.AuditLoggingMiddleware(self.app, audit_level=audit.AuditLevel.REQUEST_RESPONSE, excluded_paths=["chats"])
        with mock.patch.object(audit, "AUDIT_LOG_LEVEL", "REQUEST_RESPONSE"), \
                mock.patch.object(guarded.audit_logger, "write", side_effect=written.append):
            client, key = TestClient(guarded), {"Authorization": "Bearer " + self.token}
            added = client.post(BASE, json={"id": self.new_id}, headers=key)
            client.post(BASE, json={"id": self.new_id, "sink_secret": SINK_SECRET}, headers=key)
        self.assertEqual([(entry.verb, entry.response_status_code) for entry in written], [("POST", 201), ("POST", 409)])
        for secret in (SINK_SECRET, added.json()["secret"], self.token):
            self.assertNotIn(secret, str(written))


class Page(SitesCase):
    """The Sites page: the keys, the record, and the words beside the domain check."""

    ADA = types.SimpleNamespace(id="u-1", name="Ada Admin")

    def test_a_key_is_shown_once_and_can_be_ended(self):
        page = run(sites_panel.add_key(BOX, Form(name="Second program", max_daily_cap="5"), self.ADA))
        made = next(key for key in SiteKeys.all() if key.name == "Second program")
        self.assertIn(f"sp_{made.id}.", page)
        self.assertIn('data-cy="sites-key-secret"', page)
        self.assertNotIn(f"sp_{made.id}.", sites_panel.render_sites(BOX))
        self.assertIn("Second program", sites_panel.render_sites(BOX))
        self.assertIn("already a key called second program", run(sites_panel.add_key(BOX, Form(name="second program ", max_daily_cap="5"), self.ADA)))
        self.assertIn("needs a name", run(sites_panel.add_key(BOX, Form(name=" ", max_daily_cap="5"), self.ADA)))
        self.assertEqual(len(SiteKeys.all()), 2)
        self.assertIn("Second program is ended", run(sites_panel.end_key(BOX, made.id)))
        self.assertIsNotNone(next(key for key in SiteKeys.all() if key.id == made.id).ended_at)
        self.assertIn("No such key", run(sites_panel.end_key(BOX, "nope")))
        run(sites_panel.add_key(BOX, Form(name="Second program", max_daily_cap="5"), self.ADA))  # an ended key's name is free again

    def test_the_page_shows_the_latest_changes_plainly(self):
        self.change(name="<b>Shop</b>", is_active=False)
        Sites.update(self.site_id, {"daily_cap": 0, "sink_secret": SINK_SECRET}, by=ADMIN)
        page = sites_panel.render_sites(BOX)
        self.assertIn('data-cy="sites-changes"', page)
        for words in ("CRM sync", "Daily credit limit", "no limit", "Switched on", "not shown", "&lt;b&gt;Shop&lt;/b&gt;"):
            self.assertIn(words, page)
        self.assertNotIn(SINK_SECRET, page)
        self.assertNotIn("<b>Shop</b>", page)

    def test_a_key_gets_its_limits_when_it_is_made_and_later(self):
        off = agent(enabled=False)
        page = sites_panel.render_sites(BOX)
        self.assertIn(f'value="{self.other}"', page)
        self.assertNotIn(off, page)  # only an agent that is set up for websites is offered
        run(sites_panel.add_key(BOX, Form(name="Limited", agents=[self.team], max_daily_cap="77"), self.ADA))
        made = SiteKeys.all()[0] if SiteKeys.all()[0].name == "Limited" else SiteKeys.all()[1]
        self.assertEqual((made.agents, made.max_daily_cap), ([self.team], 77))
        self.assertIn("77 credits", sites_panel.render_sites(BOX))
        run(sites_panel.change_key(BOX, made.id, Form(agents=[self.public], max_daily_cap="88")))
        made = next(key for key in SiteKeys.all() if key.id == made.id)
        self.assertEqual((made.agents, made.max_daily_cap), ([self.public], 88))
        for bad in ("0", "", "x"):
            self.assertIn("Not changed: ", run(sites_panel.change_key(BOX, made.id, Form(max_daily_cap=bad))))
        self.assertIn("No such key", run(sites_panel.change_key(BOX, "nope", Form(max_daily_cap="5"))))

    def test_the_page_shows_what_each_key_did_even_after_it_ended(self):
        self.add(name="Shop")
        self.change(name="Renamed")
        self.call("POST", f"/{self.new_id}/secret")
        self.assertEqual(SiteChanges.of_keys()[self.key.id], {"added": [self.new_id], "changed": [self.new_id, self.site_id]})
        page = run(sites_panel.end_key(BOX, self.key.id))
        did = page[page.index('data-cy="sites-keys-ended" open'):page.index('data-cy="sites-changes"')]  # open, to be seen at once
        self.assertIn(f"/{self.new_id}\"", did)
        self.assertIn(f"/{self.site_id}\"", did)
        Sites.delete(self.new_id, by=ADMIN)
        page = sites_panel.render_sites(BOX)
        self.assertIn(self.new_id, page)  # still named, with nothing to open
        self.assertNotIn(f"/{self.new_id}\"", page)

    def test_a_person_says_which_sites_programs_may_change(self):
        site = Sites.get(self.site_id)
        self.assertRegex(sites_panel.render_site(BOX, self.site_id), r'name="programs_may_change" checked')
        saved = Form(name="Host", origins=ORIGIN, agents=site.agents, transcripts=["none"], daily_cap="5", terms="on")
        run(sites_panel.save_site(BOX, self.site_id, saved, self.ADA))
        self.assertIs(Sites.get(self.site_id).programs_may_change, False)
        self.assertNotRegex(sites_panel.render_site(BOX, self.site_id), r'name="programs_may_change" checked')
        run(sites_panel.save_site(BOX, self.site_id, Form({**saved, "programs_may_change": "on"}), self.ADA))
        self.assertIs(Sites.get(self.site_id).programs_may_change, True)

    def test_a_change_names_its_agents_and_an_agent_that_is_gone_by_its_id(self):
        from sage_is_ai.models.models import Models

        Models.update_model_by_id(self.team, ModelForm(id=self.team, base_model_id="base-model", name="Lighthouse guide",
                                                       meta={"embed": {"enabled": True}}, params={}))
        self.change(agents=[self.team])
        self.assertEqual(sites_panel._changes()[0]["fields"], ["Agents: Lighthouse guide"])
        Models.delete_model_by_id(self.team)
        self.assertEqual(sites_panel._changes()[0]["fields"], ["Agents: " + self.team])

    def test_the_page_says_what_0_means(self):
        self.assertIn("0 means no limit", sites_panel.render_site(BOX, self.site_id))
        self.assertIn("0 means no limit", sites_panel.render_sites(BOX))

    def test_the_page_and_the_api_share_the_checks(self):
        site = Sites.get(self.site_id)
        good = dict(name="Host", origins=ORIGIN, agents=site.agents, transcripts=["none"], daily_cap="5", terms="on")
        off = agent(enabled=False)
        for change, words in (({"agents": [off]}, off), ({"daily_cap": "-5"}, "daily_cap"), ({"daily_cap": ""}, "daily_cap"),
                              ({"origins": "https://*"}, "Not an origin"), ({"transcripts": []}, "tick at least one choice")):
            page = run(sites_panel.save_site(BOX, self.site_id, Form({**good, **change}), self.ADA))
            self.assertIn("Not saved: ", page)
            self.assertIn(words, page)
        self.assertEqual(Sites.get(self.site_id), site)

    def test_a_blank_shared_secret_on_the_page_keeps_the_saved_one(self):
        Sites.update(self.site_id, {"sink_secret": SINK_SECRET})
        site = Sites.get(self.site_id)
        run(sites_panel.save_site(BOX, self.site_id, Form(name="Kept", origins=ORIGIN, agents=site.agents, transcripts=["none"],
                                                          daily_cap="5", sink_secret="", terms="on"), self.ADA))
        self.assertEqual((Sites.get(self.site_id).name, Sites.get(self.site_id).sink_secret), ("Kept", SINK_SECRET))

    def test_the_domain_check_says_it_is_for_public_chats_only(self):
        page = sites_panel.render_site(BOX, self.site_id, tab="install")
        self.assertIn('data-cy="sites-proof-scope"', page)
        self.assertIn("Only public chats need this", page)


UPGRADE = """
import sys, time
import sage_is_ai.internal.db as store
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sage_is_ai.env import SAGE_IS_AI_DIR
cfg = Config(SAGE_IS_AI_DIR / "alembic.ini")
cfg.set_main_option("script_location", str(SAGE_IS_AI_DIR / "migrations"))
command.upgrade(cfg, "a7b8c9d0e1f2")
assert "site_key" not in inspect(store.engine).get_table_names()
with store.engine.begin() as db:
    db.execute(text("INSERT INTO site (id, name, secret_digest, origins, agents, transcripts, daily_cap, user_id, is_active, created_at, updated_at)"
                    " VALUES ('old-site', 'Old', 'd', '[]', '[]', '[\\"none\\"]', 5, 'u', 1, 1, 1)"))
import sage_is_ai.config  # an upgraded box's first start
from sage_is_ai.models.sites import By, SiteChanges, SiteKeys, Sites
assert Sites.get("old-site").name == "Old" and Sites.get("old-site").programs_may_change is False and not SiteKeys.any() and SiteChanges.recent(5) == []
key, token = SiteKeys.add("First", By("user:u", "U"))
assert SiteKeys.verify(token) == key and key.agents == [] and key.max_daily_cap == 200000
Sites.update("old-site", {"programs_may_change": True})
assert Sites.update("old-site", {"name": "New"}, by=By("key:" + key.id, key.name, key)).name == "New"
assert SiteChanges.recent(5)[0].fields == {"name": "New"}
command.downgrade(cfg, "a7b8c9d0e1f2")
assert "site_key" not in inspect(store.engine).get_table_names()
assert "programs_may_change" not in [column["name"] for column in inspect(store.engine).get_columns("site")]
print("upgraded")
"""


class Upgrade(unittest.TestCase):
    def test_a_database_from_before_the_keys_upgrades_with_its_sites(self):
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, "-B", "-c", UPGRADE], capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "DATA_DIR": folder, "DATABASE_URL": f"sqlite:///{folder}/old.db"})
        self.assertEqual((done.returncode, done.stdout.strip().splitlines()[-1:]), (0, ["upgraded"]), done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
