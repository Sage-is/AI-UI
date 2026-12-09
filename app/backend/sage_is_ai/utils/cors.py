"""Which other origins may call the API from a browser, and with a login or not.

FastAPI serves the app and the API from one origin, and a same-origin request
needs no CORS at all. So the default allows no other origin. The old default,
`*` with credentials, let any website make signed-in calls (audit H6, 2026-03).
"""


def cors_policy(raw: str | None) -> tuple[list[str], bool]:
    """`CORS_ALLOW_ORIGIN` as (origins, allow_credentials).

    - unset or empty: no other origin.
    - `*`: any origin, but never with cookies or a login.
    - `https://a.example;https://b.example`: those origins, with credentials.
    """
    origins = [origin.strip() for origin in (raw or "").split(";") if origin.strip()]
    if "*" in origins:
        return ["*"], False
    return origins, True
