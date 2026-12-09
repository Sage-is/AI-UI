"""The instance's security headers fill gaps; a route's own header stays.

Before, the middleware overwrote every header, so no route could send its own
`Content-Security-Policy`. Runs inside the image or the dev container:
    python3 -B -m unittest sage_is_ai.utils.test_security_headers
"""

import os
import unittest
from unittest import mock

from starlette.datastructures import MutableHeaders

from sage_is_ai.utils.security_headers import frame_policy, merge_security_headers

INSTANCE = {"Content-Security-Policy": "default-src 'self'", "X-Frame-Options": "DENY"}


class Merge(unittest.TestCase):
    def test_a_routes_own_header_is_kept(self):
        headers = MutableHeaders({"content-security-policy": "default-src 'none'"})
        merge_security_headers(headers, INSTANCE)
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'none'")
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_a_bare_response_gets_them_all(self):
        headers = MutableHeaders()
        merge_security_headers(headers, INSTANCE)
        self.assertEqual(dict(headers), {k.lower(): v for k, v in INSTANCE.items()})


class Framing(unittest.TestCase):
    def test_a_route_that_names_its_framers_gets_no_blanket_refusal(self):
        headers = MutableHeaders(
            {"content-security-policy": "frame-ancestors https://a.example"}
        )
        merge_security_headers(headers, INSTANCE)
        self.assertNotIn("X-Frame-Options", headers)

    def test_only_this_boxes_pages_may_frame_it_unless_more_are_named(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRAME_ANCESTORS", None)
            self.assertEqual(frame_policy(), "frame-ancestors 'self'")
        with mock.patch.dict(os.environ, {"FRAME_ANCESTORS": "'self' http://localhost:5173"}):
            self.assertEqual(frame_policy(), "frame-ancestors 'self' http://localhost:5173")


if __name__ == "__main__":
    unittest.main()
