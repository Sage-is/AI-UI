import re
import os

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from typing import Dict


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        merge_security_headers(response.headers, set_security_headers())
        if "content-security-policy" not in response.headers:
            response.headers["Content-Security-Policy"] = frame_policy()
        return response


def frame_policy() -> str:
    """Who may show this box's pages in a frame, when nothing else has said.

    Its own pages only, by default: another site cannot lay one of ours under
    a visitor's click. `FRAME_ANCESTORS` names more (dev mode adds the Vite
    port). An operator's own `CONTENT_SECURITY_POLICY` replaces this, and the
    embedded chat names its own framers (routers/embed.py). It is added here,
    not in `set_security_headers`, so the diagnostics page still says when the
    operator has set no policy.
    """
    return "frame-ancestors " + (os.environ.get("FRAME_ANCESTORS", "").strip() or "'self'")


def merge_security_headers(headers, defaults: Dict[str, str]) -> None:
    """Fill in the instance's headers without replacing one a route set itself.

    A route that must be framed by named sites sends its own
    `Content-Security-Policy`; the instance-wide value must not overwrite it.
    """
    own_policy = headers.get("content-security-policy", "")
    for name, value in defaults.items():
        if name in headers:
            continue
        # A route that names who may frame it has answered the framing question;
        # a blanket X-Frame-Options would contradict it in older browsers.
        if name.lower() == "x-frame-options" and "frame-ancestors" in own_policy:
            continue
        headers[name] = value


def set_security_headers() -> Dict[str, str]:
    """
    Sets security headers based on environment variables.

    This function reads specific environment variables and uses their values
    to set corresponding security headers. The headers that can be set are:
    - cache-control
    - permissions-policy
    - strict-transport-security
    - referrer-policy
    - x-content-type-options
    - x-download-options
    - x-frame-options
    - x-permitted-cross-domain-policies
    - content-security-policy

    Each environment variable is associated with a specific setter function
    that constructs the header. If the environment variable is set, the
    corresponding header is added to the options dictionary.

    Returns:
        dict: A dictionary containing the security headers and their values.
    """
    options = {}
    header_setters = {
        "CACHE_CONTROL": set_cache_control,
        "HSTS": set_hsts,
        "PERMISSIONS_POLICY": set_permissions_policy,
        "REFERRER_POLICY": set_referrer,
        "XCONTENT_TYPE": set_xcontent_type,
        "XDOWNLOAD_OPTIONS": set_xdownload_options,
        "XFRAME_OPTIONS": set_xframe,
        "XPERMITTED_CROSS_DOMAIN_POLICIES": set_xpermitted_cross_domain_policies,
        "CONTENT_SECURITY_POLICY": set_content_security_policy,
    }

    for env_var, setter in header_setters.items():
        value = os.environ.get(env_var, None)
        if value:
            header = setter(value)
            if header:
                options.update(header)

    return options


# Set HTTP Strict Transport Security(HSTS) response header
def set_hsts(value: str):
    pattern = r"^max-age=(\d+)(;includeSubDomains)?(;preload)?$"
    match = re.match(pattern, value, re.IGNORECASE)
    if not match:
        value = "max-age=31536000;includeSubDomains"
    return {"Strict-Transport-Security": value}


# Set X-Frame-Options response header
def set_xframe(value: str):
    pattern = r"^(DENY|SAMEORIGIN)$"
    match = re.match(pattern, value, re.IGNORECASE)
    if not match:
        value = "DENY"
    return {"X-Frame-Options": value}


# Lean fallback emitted when PERMISSIONS_POLICY env var is missing or malformed.
# Only widely-supported, currently-recognized features. We explicitly do NOT
# ship ad-tech feature names (browsing-topics, run-ad-auction, join-ad-interest-group,
# private-state-token-*, private-aggregation, attribution-reporting) because most
# browsers reject them or treat them as origin-trial-only — they generate console
# noise without adding security, eroding operator trust in real warnings.
PERMISSIONS_POLICY_DEFAULT = (
    "accelerometer=(), "
    "autoplay=(), "
    "camera=(), "
    "clipboard-read=(self), "
    "clipboard-write=(self), "
    "display-capture=(), "
    "encrypted-media=(), "
    "fullscreen=(self), "
    "geolocation=(), "
    "gyroscope=(), "
    "magnetometer=(), "
    "microphone=(self), "
    "midi=(), "
    "payment=(), "
    "picture-in-picture=(self), "
    "publickey-credentials-get=(), "
    "screen-wake-lock=(), "
    "sync-xhr=(), "
    "usb=(), "
    "xr-spatial-tracking=()"
)

# Tokens that must never appear in a Permissions-Policy value we emit.
# Browser console warnings around these are noise — they're ad-tech experiments
# that most browsers reject. If an operator pastes a "comprehensive" header from
# a blog post and it contains these, we reject and fall back to the lean default.
PERMISSIONS_POLICY_REJECTED_FEATURES = (
    "browsing-topics",
    "run-ad-auction",
    "join-ad-interest-group",
    "private-state-token-redemption",
    "private-state-token-issuance",
    "private-aggregation",
    "attribution-reporting",
    "interest-cohort",  # legacy FLoC name
)


# Set Permissions-Policy response header
def set_permissions_policy(value: str):
    # Reject the header value if it carries any ad-tech feature names.
    lowered = value.lower()
    if any(token in lowered for token in PERMISSIONS_POLICY_REJECTED_FEATURES):
        return {"Permissions-Policy": PERMISSIONS_POLICY_DEFAULT}

    # Allow our supported feature allowlist. Spaces between entries are permitted.
    pattern = (
        r"^(?:(accelerometer|autoplay|camera|clipboard-read|clipboard-write|"
        r"display-capture|encrypted-media|fullscreen|geolocation|gyroscope|"
        r"magnetometer|microphone|midi|payment|picture-in-picture|"
        r"publickey-credentials-get|screen-wake-lock|sync-xhr|usb|"
        r"xr-spatial-tracking)=\((self)?\),?\s*)*$"
    )
    match = re.match(pattern, value, re.IGNORECASE)
    if not match:
        value = PERMISSIONS_POLICY_DEFAULT
    return {"Permissions-Policy": value}


# Set Referrer-Policy response header
def set_referrer(value: str):
    pattern = r"^(no-referrer|no-referrer-when-downgrade|origin|origin-when-cross-origin|same-origin|strict-origin|strict-origin-when-cross-origin|unsafe-url)$"
    match = re.match(pattern, value, re.IGNORECASE)
    if not match:
        value = "no-referrer"
    return {"Referrer-Policy": value}


# Set Cache-Control response header
def set_cache_control(value: str):
    pattern = r"^(public|private|no-cache|no-store|must-revalidate|proxy-revalidate|max-age=\d+|s-maxage=\d+|no-transform|immutable)(,\s*(public|private|no-cache|no-store|must-revalidate|proxy-revalidate|max-age=\d+|s-maxage=\d+|no-transform|immutable))*$"
    match = re.match(pattern, value, re.IGNORECASE)
    if not match:
        value = "no-store, max-age=0"

    return {"Cache-Control": value}


# Set X-Download-Options response header
def set_xdownload_options(value: str):
    if value != "noopen":
        value = "noopen"
    return {"X-Download-Options": value}


# Set X-Content-Type-Options response header
def set_xcontent_type(value: str):
    if value != "nosniff":
        value = "nosniff"
    return {"X-Content-Type-Options": value}


# Set X-Permitted-Cross-Domain-Policies response header
def set_xpermitted_cross_domain_policies(value: str):
    pattern = r"^(none|master-only|by-content-type|by-ftp-filename)$"
    match = re.match(pattern, value, re.IGNORECASE)
    if not match:
        value = "none"
    return {"X-Permitted-Cross-Domain-Policies": value}


# Set Content-Security-Policy response header
def set_content_security_policy(value: str):
    return {"Content-Security-Policy": value}
