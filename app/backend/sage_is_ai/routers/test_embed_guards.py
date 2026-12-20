"""Guards before other people's sites: proof of the domain, the terms, a caller's
true network, and the cap's alarms."""

import json
import types
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.sites import Sites
from sage_is_ai.pages import sites_panel
from sage_is_ai.routers import embed as embed_router
from sage_is_ai.routers.test_embed import ORIGIN, EmbedCase
from sage_is_ai.utils import embed

SINK = "https://crm.example/intake/embed/"
SINK_SECRET = "hsk_test_" + "b" * 32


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
        with mock.patch.object(sites_panel, "render_sites", return_value="page"), \
                mock.patch.object(sites_panel, "fetch_proof", return_value="wrong words"):
            self._run(sites_panel.prove_site(page, site_id))
        self.assertIsNone(Sites.get(site_id).proven_at)
        with mock.patch.object(sites_panel, "render_sites", return_value="page"), \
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
        page = sites_panel.render_receipts(self.site_id)
        self.assertIn('data-cy="site-receipts-days"', page)
        self.assertEqual(page.count("<td>settled</td>"), 2)
        self.assertIn("<td>2</td><td>100</td>", page)  # two calls, 50 credits each
        self.assertIn("No such site", sites_panel.render_receipts("nope"))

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
            self.assertIn("Public chats are refused on every site until this box names a model", sites_panel.render_sites(page))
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
             "/pages/admin/sites/s1/prove", "/pages/admin/agent-embed/save")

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
                                            prove_site=self.done, save_agent_embed=self.done)):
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
