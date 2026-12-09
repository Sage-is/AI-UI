"""Guards before other people's sites: proof of the domain, the terms, a caller's
true network, and the cap's alarms."""

import types
import unittest
from unittest import mock

from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.sites import Sites
from sage_is_ai.pages import sites_panel
from sage_is_ai.routers import embed as embed_router
from sage_is_ai.routers.test_embed import ORIGIN, EmbedCase
from sage_is_ai.utils import embed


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


if __name__ == "__main__":
    unittest.main()
