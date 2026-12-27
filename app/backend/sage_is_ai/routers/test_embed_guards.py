"""Guards before other people's sites: proof of the domain, the terms, a caller's
true network, and the cap's alarms."""

import json
import re
import time
import types
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from sage_is_ai.models.embed import EmbedReceipts
from sage_is_ai.models import sites as sites_model
from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.sites import Sites
from sage_is_ai.pages import sites_panel
from sage_is_ai.routers import embed as embed_router
from sage_is_ai.routers.test_embed import ORIGIN, EmbedCase
from sage_is_ai.utils import embed

SINK = "https://crm.example/intake/embed/"
SINK_SECRET = "hsk_test_" + "b" * 32


class _Form(dict):
    """A posted form as the panel reads it: `get` for one value, `getlist` for checkboxes."""

    def getlist(self, name):
        value = self.get(name)
        return list(value) if isinstance(value, (list, tuple)) else ([value] if value else [])


def _save_form(site, **changes) -> _Form:
    """The site's Settings form, posted back unchanged except for `changes`."""
    return _Form({"name": site.name, "origins": "\n".join(site.origins), "agents": site.agents,
                  "transcripts": site.transcripts, "daily_cap": str(site.daily_cap), **changes})


class Guards(EmbedCase):
    def fresh(self, origins=(ORIGIN,), terms=False):
        site_id = "g-" + self.site_id[5:]
        Sites.create(site_id, {"name": "Guarded", "origins": list(origins), "agents": [self.public], "terms": terms})
        return site_id

    def public_ticket(self, site_id):
        return self.client.post("/api/embed/v1/public/tickets", json={"site": site_id, "agent": self.public},
                                headers={"Sec-Fetch-Site": "same-origin"})

    def test_a_public_chat_waits_for_the_terms_and_the_proof(self):
        site_id = self.fresh()
        refused = self.public_ticket(site_id)
        self.assertEqual((refused.status_code, refused.json()["detail"]), (403, "This site's owner has not accepted the terms"))
        Sites.update(site_id, {"terms": True})
        self.assertEqual(self.public_ticket(site_id).json()["detail"], "This site has not proven it holds its domain")
        Sites.proven(site_id)
        self.assertEqual(self.public_ticket(site_id).status_code, 200)
        Sites.update(site_id, {"origins": [ORIGIN, "https://other.example"]})
        self.assertEqual(self.public_ticket(site_id).status_code, 403)  # a new origin is proven afresh

    def test_a_development_host_needs_no_proof(self):
        site_id = self.fresh(origins=("http://localhost:8099", "http://shop.test"), terms=True)
        self.assertEqual(self.public_ticket(site_id).status_code, 200)

    def test_the_check_reads_each_origin_s_proof_file(self):
        site_id = self.fresh(terms=True)
        token = Sites.proof_for(site_id)
        page = types.SimpleNamespace(base_url="http://box.test/")
        with mock.patch.object(sites_panel, "render_site", return_value="page"), \
                mock.patch.object(sites_panel, "fetch_proof", return_value="wrong words"):
            self._run(sites_panel.prove_site(page, site_id))
        self.assertIsNone(Sites.get(site_id).proven_at)
        with mock.patch.object(sites_panel, "render_site", return_value="page"), \
                mock.patch.object(sites_panel, "fetch_proof", return_value=token) as fetched:
            self._run(sites_panel.prove_site(page, site_id))
        fetched.assert_called_once_with(ORIGIN)
        self.assertIsNotNone(Sites.get(site_id).proven_at)
        self.assertEqual(sites_panel.fetch_proof("file:///etc/passwd"), "")

    def _run(self, awaitable):
        import asyncio
        return asyncio.new_event_loop().run_until_complete(awaitable)

    def test_the_network_is_the_one_the_nearest_proxy_saw(self):
        def caller(forwarded, peer="10.0.0.2"):
            headers = {"x-forwarded-for": forwarded} if forwarded is not None else {}
            return embed_router._client(types.SimpleNamespace(headers=headers, client=types.SimpleNamespace(host=peer)))

        with mock.patch.object(embed_router, "EMBED_PROXY_HOPS", 1):
            self.assertEqual(caller("1.2.3.4, 203.0.113.9"), "203.0.113.0/24")  # the left end is the caller's own words
            self.assertEqual(caller(None, peer="198.51.100.7"), "198.51.100.0/24")
        with mock.patch.object(embed_router, "EMBED_PROXY_HOPS", 2):
            self.assertEqual(caller("1.2.3.4, 198.51.100.7, 203.0.113.9"), "198.51.100.0/24")
        with mock.patch.object(embed_router, "EMBED_PROXY_HOPS", 0):
            self.assertEqual(caller("1.2.3.4", peer="198.51.100.7"), "198.51.100.0/24")

    def test_a_visitor_is_told_who_runs_the_chat_and_what_answers(self):
        public = self.public_ticket(self.site_id).json()["ticket"]
        seen = self.client.get("/api/embed/v1/session", headers={"Authorization": "Bearer " + public}).json()
        self.assertEqual(seen["notice"], "Host runs this chat with Sage.is AI. Answers come from the base-model model. "
                                         "Please keep private details out of it.")
        team = self.ticket()
        self.assertEqual(self.client.get("/api/embed/v1/session", headers=team).json()["notice"], "")

    def test_a_chat_that_asks_for_details_first_does_not_also_ask_to_keep_them_out(self):
        found = Models.get_model_by_id(self.public)
        meta = found.meta.model_dump()
        meta["embed"].update(ask_mode="up_front", forms={"contact": {"title": "Contact us", "fields": [dict(f) for f in embed.CONTACT_FIELDS]}})
        Models.update_model_by_id(self.public, ModelForm(id=self.public, base_model_id=found.base_model_id, name=found.name,
                                                         meta=meta, params=found.params.model_dump()))
        public = self.public_ticket(self.site_id).json()["ticket"]
        seen = self.client.get("/api/embed/v1/session", headers={"Authorization": "Bearer " + public}).json()
        self.assertEqual(seen["notice"], "Host runs this chat with Sage.is AI. Answers come from the base-model model.")

    def test_the_pinned_loader_is_served_only_by_its_own_version(self):
        version, integrity = embed_router.loader_version()
        pinned = self.client.get(f"/embed/v1/loader-{version}.js")
        self.assertEqual(pinned.status_code, 200)
        self.assertIn("immutable", pinned.headers["cache-control"])
        self.assertEqual(pinned.headers["access-control-allow-origin"], "*")
        import base64
        import hashlib
        self.assertEqual(integrity, "sha384-" + base64.b64encode(hashlib.sha384(pinned.content).digest()).decode())
        self.assertEqual(self.client.get("/embed/v1/loader-0000000000000000.js").status_code, 404)

    def test_a_snippet_from_an_earlier_release_keeps_its_loader(self):
        """The address and the integrity value as those releases wrote them into a website's page."""
        import base64
        import hashlib
        for version, integrity in (
            ("a2759f9fb1686115", "sha384-onWfn7FoYRWEHmFCN0ItW7lrDrYdX1laRwYY5O6Fd8MwQptkb8TgRXB/OWw+gv7q"),  # 3.4.0
            ("3c3f0dc4ad73219a", "sha384-PD8NxK1zIZrrIarsuDuORItzQHhBeIC3YVdHS1LS/g/g0yzIu2C7bRztaAG8O8fY"),  # 3.5.0 to 3.5.4
        ):
            reply = self.client.get(f"/embed/v1/loader-{version}.js")
            self.assertEqual(reply.status_code, 200, version)
            self.assertEqual("sha384-" + base64.b64encode(hashlib.sha384(reply.content).digest()).decode(), integrity)
            self.assertIn("javascript", reply.headers["content-type"])
            self.assertIn("immutable", reply.headers["cache-control"])
            self.assertEqual(reply.headers["access-control-allow-origin"], "*")
            self.assertEqual(reply.headers["cross-origin-resource-policy"], "cross-origin")

    def test_the_pinned_address_answers_no_other_file(self):
        for asked in ("../chat", "..%2Fchat", "..%2F..%2Fsw", "%2e%2e%2fchat", "released%2F3c3f0dc4ad73219a",
                      "3c3f0dc4ad73219a.js%00", "3C3F0DC4AD73219A", ""):
            # With a slash in it, the address is not this route's at all: the app's own page answers.
            self.assertNotIn("javascript", self.client.get(f"/embed/v1/loader-{asked}.js").headers["content-type"], asked)

    def test_a_busy_network_hashes_before_its_next_public_chat(self):
        import hashlib
        with mock.patch.object(embed_router, "POW_AFTER", 2):
            self.assertEqual(self.public_ticket(self.site_id).status_code, 200)
            self.assertEqual(self.public_ticket(self.site_id).status_code, 200)
            asked = self.public_ticket(self.site_id)
            self.assertEqual(asked.status_code, 428)
            challenge, bits = asked.json()["detail"]["challenge"], asked.json()["detail"]["bits"]
            nonce = next(str(n) for n in range(10_000_000)
                         if embed.zero_bits(hashlib.sha256(f"{challenge}:{n}".encode()).digest()) >= bits)
            work = {"challenge": challenge, "nonce": nonce}
            solved = self.client.post("/api/embed/v1/public/tickets", json={"site": self.site_id, "agent": self.public, "pow": work},
                                      headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual(solved.status_code, 200)
            again = self.client.post("/api/embed/v1/public/tickets", json={"site": self.site_id, "agent": self.public, "pow": work},
                                     headers={"Sec-Fetch-Site": "same-origin"})
            self.assertEqual(again.status_code, 428)  # one answer, one chat
        self.assertFalse(embed.pow_ok({"challenge": challenge, "nonce": nonce}, "198.51.100.0/24"))  # bound to its network

    def test_the_receipts_page_totals_each_day(self):
        key = self.ticket()
        self.turn(key)
        self.turn(key)
        box = types.SimpleNamespace(base_url="http://box.test/")
        page = sites_panel.render_site(box, self.site_id, tab="receipts")
        self.assertIn('data-cy="site-receipts-days"', page)
        self.assertEqual(page.count(">settled</td>"), 2)
        self.assertRegex(page, r">2</td><td[^>]*>100</td>")  # two calls, 50 credits each
        self.assertIn("No such site", sites_panel.render_site(box, "nope", tab="receipts"))

    def test_a_site_s_page_shows_its_secret_once_and_says_what_its_chat_still_needs(self):
        box = types.SimpleNamespace(base_url="http://box.test/")
        shown = sites_panel.render_site(box, self.site_id, secret="s3cret-once")
        self.assertIn('data-cy="sites-secret"', shown)
        self.assertIn("s3cret-once", shown)
        again = sites_panel.render_site(box, self.site_id, tab="no-such-tab")  # an unknown tab is Settings
        self.assertNotIn("s3cret-once", again)
        self.assertIn('data-cy="sites-save"', again)
        self.assertIn('data-cy="sites-rotate-confirm"', again)
        install = sites_panel.render_site(box, self.site_id, tab="install")
        self.assertIn('data-cy="site-install"', install)
        self.assertNotIn('data-cy="sites-save"', install)

    def test_a_risky_action_needs_the_site_s_id_typed_in(self):
        box = types.SimpleNamespace(base_url="http://box.test/")
        digest = Sites.get(self.site_id).secret_digest
        for action in (sites_panel.rotate_site, sites_panel.switch_site, sites_panel.delete_site):
            self._run(action(box, self.site_id, {"confirm": "not-the-id", "on": "0"}))
        site = Sites.get(self.site_id)
        self.assertIsNotNone(site)  # not deleted
        self.assertTrue(site.is_active)  # not switched off
        self.assertEqual(site.secret_digest, digest)  # no new secret
        self._run(sites_panel.switch_site(box, self.site_id, {"on": "0", "confirm": self.site_id}))
        self.assertFalse(Sites.get(self.site_id).is_active)
        self._run(sites_panel.switch_site(box, self.site_id, {"on": "1"}))  # on needs no id: it harms nothing
        self.assertTrue(Sites.get(self.site_id).is_active)
        # The Settings form has no on/off box any more; before, a save without it switched the site off.
        self._run(sites_panel.save_site(box, self.site_id, _save_form(Sites.get(self.site_id), name="Renamed")))
        self.assertEqual(Sites.get(self.site_id).name, "Renamed")
        self.assertTrue(Sites.get(self.site_id).is_active)

    def test_a_save_keeps_every_keeper_a_site_allows(self):
        # One site can serve a chat that asks for "none" and an agent set to "host": a save must keep both.
        box = types.SimpleNamespace(base_url="http://box.test/")
        ticked = r'name="transcripts" value="(\w+)" checked'
        self.assertEqual(Sites.get(self.site_id).transcripts, ["host", "none"])
        shown = re.findall(ticked, sites_panel.render_site(box, self.site_id))
        self.assertEqual(sorted(shown), ["host", "none"])  # the page shows what the site allows
        self._run(sites_panel.save_site(box, self.site_id, _save_form(Sites.get(self.site_id), transcripts=shown)))
        self.assertEqual(Sites.get(self.site_id).transcripts, ["host", "none"])
        refused = self._run(sites_panel.save_site(box, self.site_id, _save_form(Sites.get(self.site_id), transcripts=[])))
        self.assertIn("Not saved: tick at least one choice", refused)
        self.assertEqual(Sites.get(self.site_id).transcripts, ["host", "none"])
        self.assertEqual(re.findall(ticked, sites_panel.render_sites(box)), ["none"])  # a new site starts Private

    def test_a_long_agent_list_gets_a_filter_and_puts_the_chosen_first(self):
        box = types.SimpleNamespace(base_url="http://box.test/")
        many = [{"id": f"agent-{n}", "name": f"Agent {n}", "kind": "team", "forms": []} for n in range(7)]
        with mock.patch.object(sites_panel, "embed_agents", return_value=many), \
                mock.patch.object(sites_model, "embed_agents", return_value=many):
            Sites.update(self.site_id, {"agents": ["agent-5"]})
            page = sites_panel.render_site(box, self.site_id)
            self.assertIn('data-cy="sites-agents-filter"', page)
            self.assertLess(page.index('value="agent-5"'), page.index('value="agent-0"'))  # the chosen one leads
        with mock.patch.object(sites_panel, "embed_agents", return_value=many[:3]):
            self.assertNotIn('data-cy="sites-agents-filter"', sites_panel.render_site(box, self.site_id))

    def test_a_deleted_site_is_gone_and_its_receipts_stay(self):
        self.turn(self.ticket())
        box = types.SimpleNamespace(base_url="http://box.test/")
        page = self._run(sites_panel.delete_site(box, self.site_id, {"confirm": self.site_id}))
        self.assertIn(f"Deleted {self.site_id}", page)
        self.assertIsNone(Sites.get(self.site_id))
        self.assertEqual(len(EmbedReceipts.recent(self.site_id, 10)), 1)

    def test_picking_a_day_shows_only_that_day_s_calls(self):
        self.turn(self.ticket())
        box = types.SimpleNamespace(base_url="http://box.test/")
        today = time.strftime("%Y-%m-%d", time.gmtime())
        self.assertEqual(self._calls(sites_panel.render_site(box, self.site_id, tab="receipts", day=today)), 1)
        self.assertEqual(self._calls(sites_panel.render_site(box, self.site_id, tab="receipts", day="2001-01-01")), 0)
        self.assertIn("pick a day", sites_panel.render_site(box, self.site_id, tab="receipts", day="not-a-day"))

    @staticmethod
    def _calls(page: str) -> int:
        return page.count(">settled</td>")

    def test_the_list_gives_each_site_one_status_word(self):
        box = types.SimpleNamespace(base_url="http://box.test/")
        Sites.update(self.site_id, {"is_active": False})
        self.assertRegex(sites_panel.render_sites(box), r'data-cy="sites-status"[^>]*>○ Off<')
        Sites.update(self.site_id, {"is_active": True})
        row = sites_panel._row("http://box.test", Sites.get(self.site_id), sites_panel.embed_agents())
        expected = "Ready" if not row["left"] else f"{len(row['left'])} step"
        self.assertIn(expected, row["status"])
        self.assertIn('data-cy="sites-table"', sites_panel.render_sites(box))

    def test_a_public_agent_answers_only_with_a_pinned_model(self):
        with mock.patch.object(embed_router, "EMBED_PUBLIC_MODELS", ["small-model"]):
            refused = self.public_ticket(self.site_id)
            self.assertEqual((refused.status_code, refused.json()["detail"]),
                             (403, "That agent's model is not one public chats may use"))
            self.assertEqual(self.ticket()["Authorization"][:10], "Bearer st_")  # a host's own agents are its call
        with mock.patch.object(embed_router, "EMBED_PUBLIC_MODELS", ["base-model"]):
            self.assertEqual(self.public_ticket(self.site_id).status_code, 200)

    def test_a_box_that_names_no_public_model_mints_no_public_ticket(self):
        with mock.patch.object(embed_router, "EMBED_PUBLIC_MODELS", []):
            refused = self.public_ticket(self.site_id)
            self.assertEqual((refused.status_code, refused.json()["detail"]),
                             (403, "That agent's model is not one public chats may use"))
            self.assertEqual(self.ticket()["Authorization"][:10], "Bearer st_")  # a host's server still mints

    def test_the_box_answers_its_own_domain_proof_from_one_setting(self):
        unset = self.client.get("/.well-known/sage-embed.txt")
        self.assertEqual(unset.status_code, 404)
        self.assertNotIn("text/html", unset.headers["content-type"])  # its own 404, not the SPA shell
        # With the box's own embed off too: it may be one more site of another box's chat.
        with mock.patch.object(embed_router, "EMBED_DOMAIN_PROOF", "proof-words-123"), \
                mock.patch.object(embed_router, "ENABLE_EMBED", False):
            reply = self.client.get("/.well-known/sage-embed.txt")
        self.assertEqual((reply.status_code, reply.text), (200, "proof-words-123"))
        self.assertTrue(reply.headers["content-type"].startswith("text/plain"))

    def test_the_cap_s_alarms_sound_once_a_day_each(self):
        site = Sites.get(self.site_id).model_copy(update={"daily_cap": 100})
        embed_router._alarmed.clear()
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=85), \
                self.assertLogs(embed_router.log, level="WARNING") as said:
            embed_router._alarm(site)
            embed_router._alarm(site)
        self.assertEqual([line.split(":", 2)[-1] for line in said.output],
                         [f"embed site {self.site_id} passed 50% of its daily cap",
                          f"embed site {self.site_id} passed 80% of its daily cap"])

    def alarmed(self, cap=100):
        """The site with a sink and a small cap, and the list its sink events land in."""
        Sites.update(self.site_id, {"sink_url": SINK, "sink_secret": SINK_SECRET, "daily_cap": cap})
        embed_router._alarmed.clear()
        sent = []
        patcher = mock.patch.object(embed_router, "_post_sink", side_effect=lambda url, secret, event: sent.append(event) or 200)
        patcher.start()
        self.addCleanup(patcher.stop)
        return Sites.get(self.site_id), sent

    def test_each_alarm_goes_to_the_site_s_sink_once_a_day(self):
        site, sent = self.alarmed()
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=85):
            embed_router._alarm(site)
            embed_router._alarm(site)
        self.assertEqual([(event["level"], event["used"]) for event in sent], [(50, 85), (80, 85)])  # never a level not yet crossed
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=104):
            embed_router._alarm(site)
            embed_router._alarm(site)
        self.assertEqual([(event["level"], event["used"]) for event in sent], [(50, 85), (80, 85), (100, 104)])
        for event in sent:
            self.assertEqual(set(event), {"id", "at", "type", "site", "level", "used", "cap"})
            self.assertEqual((event["type"], event["site"], event["cap"]), ("site.alarm", self.site_id, 100))
        self.assertEqual(len({event["id"] for event in sent}), 3)

    def test_threads_that_cross_a_level_together_sound_it_once(self):
        from concurrent.futures import ThreadPoolExecutor

        site, sent = self.alarmed()
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=100), ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: embed_router._alarm(site), range(40)))
        self.assertEqual(sorted(event["level"] for event in sent), [50, 80, 100])

    def test_an_alarm_s_numbers_are_whole_numbers(self):
        site, sent = self.alarmed()
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=100.4):  # were credits ever fractional
            embed_router._alarm(site.model_copy(update={"daily_cap": 100.0}))
        self.assertEqual([(event["level"], event["used"], event["cap"]) for event in sent], [(50, 100, 100), (80, 100, 100), (100, 100, 100)])
        for event in sent:
            for name in ("level", "used", "cap"):
                self.assertIs(type(event[name]), int, name)  # the door that takes it asks `type(value) is int`
            self.assertIn(event["level"], (50, 80, 100))
            again = json.loads(json.dumps(event, separators=(",", ":")))  # as it goes on the wire
            self.assertEqual([type(again[name]) for name in ("level", "used", "cap")], [int, int, int])

    def test_the_sites_page_says_when_no_public_model_is_named(self):
        from sage_is_ai import env

        page = types.SimpleNamespace(base_url="http://box.test/")
        with mock.patch.object(env, "EMBED_PUBLIC_MODELS", []):
            self.assertIn('data-cy="sites-no-public-model"', sites_panel.render_sites(page))
            self.assertIn("Public chats are off on every site until you name a model", sites_panel.render_sites(page))
        with mock.patch.object(env, "EMBED_PUBLIC_MODELS", ["small-model"]):
            self.assertNotIn("sites-no-public-model", sites_panel.render_sites(page))

    def test_an_alarm_is_signed_as_every_sink_event_is_and_a_failed_sink_is_only_logged(self):
        class Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *left):
                return False

        Sites.update(self.site_id, {"sink_url": SINK, "sink_secret": SINK_SECRET, "daily_cap": 100})
        site = Sites.get(self.site_id)
        embed_router._alarmed.clear()
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=55), \
                mock.patch("urllib.request.urlopen", return_value=Answer()) as opened:
            embed_router._alarm(site)
        (posted,) = (call.args[0] for call in opened.call_args_list)
        self.assertEqual(posted.full_url, SINK)
        self.assertEqual(posted.get_header("X-sage-signature"), embed.sign(SINK_SECRET, posted.data))
        self.assertEqual((json.loads(posted.data)["type"], json.loads(posted.data)["level"]), ("site.alarm", 50))
        embed_router._alarmed.clear()
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=55), \
                mock.patch.object(embed_router, "_post_sink", return_value=500), \
                self.assertLogs(embed_router.log, level="WARNING") as said:
            embed_router._alarm(site)  # nothing raised
        self.assertIn(f"embed site.alarm for site {self.site_id}: the sink answered 500", said.output[-1])

    def test_a_turn_sounds_the_alarms_after_it_settles_and_when_the_cap_refuses_it(self):
        site, sent = self.alarmed(cap=1100)  # one hold of 1024 fits; a second does not
        self.assertEqual(self.turn(self.ticket())[0].status_code, 200)  # 50 credits: under half
        self.assertEqual(sent, [])
        with mock.patch.object(embed_router.EmbedReceipts, "spent", return_value=600):
            refused = self.turn(self.ticket())[0]
        self.assertEqual((refused.status_code, refused.json()), (402, {"detail": "This site has reached its limit for today"}))
        # The refusal sounds what the spend has truly crossed (half) and 100: the chat is shut
        # for the day, and a person must hear it. Both carry the true spend.
        self.assertEqual([(event["level"], event["used"]) for event in sent], [(50, 600), (100, 600)])
        Sites.update(self.site_id, {"daily_cap": 0})
        embed_router._alarmed.clear()
        self.assertEqual(self.turn(self.ticket())[0].status_code, 200)  # no cap, no alarm
        self.assertEqual(len(sent), 2)


class OwnPages(unittest.TestCase):
    """The Sites pages and the agent's embed page take a post only from this box's own pages."""

    POSTS = ("/pages/admin/sites/add", "/pages/admin/sites/s1/save", "/pages/admin/sites/s1/rotate",
             "/pages/admin/sites/s1/prove", "/pages/admin/sites/s1/switch", "/pages/admin/sites/s1/delete",
             "/pages/admin/sites/keys/add", "/pages/admin/sites/keys/k1/end", "/pages/admin/sites/keys/k1/change",
             "/pages/admin/agent-embed/save")

    def setUp(self):
        from sage_is_ai.pages import router as pages
        from sage_is_ai.pages.auth import require_admin_page

        app = FastAPI()
        app.include_router(pages.router, prefix="/pages")
        app.dependency_overrides[require_admin_page] = lambda: types.SimpleNamespace(id="u-1", role="admin")
        self.client = TestClient(app)
        self.pages = pages
        self.done = mock.AsyncMock(return_value="done")
        for patcher in (mock.patch.object(pages, "ENABLE_EMBED", True),
                        mock.patch.object(pages, "_whole_page", return_value=HTMLResponse("done")),
                        mock.patch.multiple(pages, add_site=self.done, save_site=self.done, rotate_site=self.done,
                                            prove_site=self.done, switch_site=self.done, delete_site=self.done,
                                            save_agent_embed=self.done, add_key=self.done, end_key=self.done, change_key=self.done)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_post_from_another_site_or_a_sibling_domain_is_refused(self):
        for path in self.POSTS:
            for headers in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
                refused = self.client.post(path, headers=headers)
                self.assertEqual(refused.status_code, 403, (path, headers))
                self.assertIn("need https or localhost, and a current browser", refused.json()["detail"])  # it says why
        self.done.assert_not_awaited()
        for path in self.POSTS:
            self.assertEqual(self.client.post(path, headers={"Sec-Fetch-Site": "same-origin"}).status_code, 200, path)
        self.assertEqual(self.done.await_count, len(self.POSTS))

    def test_off_still_answers_404_first(self):
        with mock.patch.object(self.pages, "ENABLE_EMBED", False):
            for path in self.POSTS:
                self.assertEqual(self.client.post(path).status_code, 404, path)


class WelcomeChat(unittest.TestCase):
    """The try.sage welcome page's chat, served by another box (pages/try_sage_panel.py)."""

    HUB = {"WELCOME_CHAT_AIUI": "https://hub.example", "WELCOME_CHAT_SITE": "welcome", "WELCOME_CHAT_AGENT": 'guide"><b>'}

    def tag(self, **settings):
        from sage_is_ai import env
        from sage_is_ai.pages import try_sage_panel

        with mock.patch.multiple(env, **{**dict.fromkeys(self.HUB, ""), **settings}):
            return try_sage_panel._chat_tag()

    def test_all_three_settings_make_one_escaped_tag(self):
        self.assertEqual(self.tag(), "")
        for missing in self.HUB:
            self.assertEqual(self.tag(**{**self.HUB, missing: ""}), "", missing)
        tag = self.tag(**self.HUB)
        self.assertRegex(tag, r'^<script src="/pages/_assets/embed/loader\.js\?v=[0-9a-f]{8}" ')
        self.assertTrue(tag.endswith('data-aiui="https://hub.example" data-label="Ask Sage.is AI" data-title="Sage.is guide" '
                                     'data-site="welcome" data-agent="guide&quot;&gt;&lt;b&gt;" defer></script>'), tag)

    def test_the_page_carries_the_tag_before_the_body_ends(self):
        from sage_is_ai import env
        from sage_is_ai.pages import try_sage_panel

        config = types.SimpleNamespace(BRANDING={}, WEBUI_URL="", TRY_SAGE_BANNER_TEXT="")
        request = types.SimpleNamespace(query_params={}, headers={}, app=types.SimpleNamespace(state=types.SimpleNamespace(config=config)))
        self.assertNotIn("data-aiui", try_sage_panel.render_try_sage(request))
        with mock.patch.multiple(env, **self.HUB):
            page = try_sage_panel.render_try_sage(request)
        self.assertRegex(page, r'<script src="/pages/_assets/embed/loader\.js[^>]* defer></script>\s*</body>')

    def test_the_box_serves_its_loader_copy_while_its_own_embed_is_off(self):
        """The tag's address is the pages' own assets, which main.py mounts whatever
        ENABLE_EMBED says; the embed's own loader route answers 404 while it is off."""
        from sage_is_ai.pages import ASSETS_DIR

        app = FastAPI()
        app.include_router(embed_router.router)
        app.mount("/pages/_assets", StaticFiles(directory=ASSETS_DIR))  # as main.py mounts it
        client = TestClient(app)
        address = self.tag(**self.HUB).split('"')[1]
        with mock.patch.object(embed_router, "ENABLE_EMBED", False):
            self.assertEqual(client.get("/embed/v1/loader.js").status_code, 404)
            served = client.get(address)
        self.assertEqual(served.status_code, 200)
        self.assertIn("javascript", served.headers["content-type"])
        self.assertEqual(served.content, (ASSETS_DIR / "embed" / "loader.js").read_bytes())


if __name__ == "__main__":
    unittest.main()
