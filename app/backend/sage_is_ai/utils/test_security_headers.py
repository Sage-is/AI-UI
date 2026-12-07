"""The instance's security headers fill gaps; a route's own header stays.

Before, the middleware overwrote every header, so no route could send its own
`Content-Security-Policy`. Runs inside the image or the dev container:
    python3 -B -m unittest sage_is_ai.utils.test_security_headers
"""

import unittest

from starlette.datastructures import MutableHeaders

from sage_is_ai.utils.security_headers import merge_security_headers

INSTANCE = {"Content-Security-Policy": "default-src 'self'", "X-Frame-Options": "DENY"}


class Merge(unittest.TestCase):
    def test_a_routes_own_header_is_kept(self):
        headers = MutableHeaders(
            {"content-security-policy": "frame-ancestors https://a.example"}
        )
        merge_security_headers(headers, INSTANCE)
        self.assertEqual(
            headers["Content-Security-Policy"], "frame-ancestors https://a.example"
        )
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_a_bare_response_gets_them_all(self):
        headers = MutableHeaders()
        merge_security_headers(headers, INSTANCE)
        self.assertEqual(dict(headers), {k.lower(): v for k, v in INSTANCE.items()})


if __name__ == "__main__":
    unittest.main()
