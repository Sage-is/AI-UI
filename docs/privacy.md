# Privacy rules: the key, and rotating it

The privacy filter pseudonymizes what leaves for a hosted model and puts the real values back in what returns. Admins set it at `/pages/admin/privacy`. The design record is [decisions/2026-09-16-privacy-rules.md](decisions/2026-09-16-privacy-rules.md).

## Which connections it covers

- Every connection has a switch in the panel. The admin's switch wins, for a local connection as for an external one.
- A connection left on "instance default" is filtered when it is external and "Filter every external connection" is on, the default since 3.2.0.
- Local or external is the connection's own setting in Admin → Connections. OpenAI-style connections default to external and Ollama connections to local, so mark an Ollama on a hosted box as external.
- People's own direct connections share one switch, apart from the admin's connections.
- A per-model override beats any connection switch.
- An agent follows its base model: the base's connection, and the base's override when the agent has none of its own. If the base cannot be found, the filter stays on.
- The filter covers answers, reasoning and tool-call arguments, streamed or not.

## Insisting on the filter

A program that calls `/api/chat/completions` can insist, in the request's `privacy` field:

```json
{"privacy": {"known": [{"kind": "name", "value": "Silva"}], "require": true, "memory": true}}
```

| Key | Value | What it does |
| --- | --- | --- |
| `known` | A list of `{"kind", "value"}` | Hides these values too, besides what the filter finds itself. |
| `require` | `true` or `false` | Refuses the call with a 409 when the filter would not run on every model call the request makes. |
| `memory` | `true` or `false` | Holds the real values in memory for this call and writes none to the shared map. The reply still carries the real values. |

An unknown key or a wrong type is refused with a 400, so a typo cannot drop the protection. Beside `require` or `memory`, each `known` value needs two characters or more. A call with neither key works as it always has.

With `require`:

- **Local connections are not exempt.** "Local" is an admin's setting, and for Ollama only the default. The box cannot check it, so an admin turns the filter on for the local connection.
- **Side calls count.** The calls that choose a tool, write a search query, a title, tags or follow-ups run the filter too. One that cannot stops the request.
- **A filter that fails stops the request.** Nothing more is sent.
- **Search in files and memories** needs an embedding engine on this box: the built-in one, or one from a Sprig. The same goes for the reranker.
- **Refused outright:** pipe functions, pipelines, image generation, and every route that skips the filter (`/openai`, `/ollama`, `/api/embeddings`, and the task, image and audio routes).

What `require` does not promise: that the filter finds every name. It applies the detectors and rules the admin left on, and your `known` values. It reads text, so a picture goes out as it is. Tools and filter functions are the admin's own code and get real values. A chat that is saved keeps them too.

## A connection's headers

An admin can add headers to a connection in Admin → Connections. They go with every call to it.

- `{conversation}` stands for one code for each chat: a keyed hash (`utils/connection_headers.py`). The chat's id, a name or an address never leaves in it. Titles, tags and the other side calls of a chat carry the same code. A temporary chat and a call without a chat send no such header.
- opencode.ai gets that code as `x-opencode-session` by itself. A header an admin sets wins over an automatic one.
- A value marked secret is not shown again, exported or logged. It stays with its address: change the address and it must be typed again. A database backup still holds it, as it holds the API keys.
- Not covered: people's own direct connections, which their browser calls, and the engines for documents, voices and pictures, which have settings of their own.

## The key

- `PRIVACY_KEY` seeds every stand-in: each one is an HMAC of the real value under the key. Empty, it falls back to `WEBUI_SECRET_KEY`. With neither set and the filter on, a request is refused, never sent with guessable stand-ins.
- Give `PRIVACY_KEY` a value of its own and keep it in the vault. Rotating `WEBUI_SECRET_KEY`, which signs sessions, then leaves the stand-ins alone.

## What rotating the key does

- The box keeps a map of every real value it has replaced and the stand-in it used. A value already in the map keeps its old stand-in under a new key. Only values the box has not seen get stand-ins from the new key.
- Replies keep reversing: each request reverses only the stand-ins it sent itself.
- Chats are stored as people see them, with real values, so nothing visible depends on the map.

## When and how to rotate

Rotate when the key may have leaked. Someone who holds the key and a stand-in can test guesses, by computing the stand-in for each candidate value. A new key alone does not help, because the map keeps the old stand-ins, so rotate and purge together:

1. Put a new value in the vault and point `PRIVACY_KEY` at it. Restart the box.
2. In `/pages/admin/privacy`, purge the map with its confirmation. The purge is audited.
3. Check that the map is empty and that the test bench gives back what it was given.

The next request pseudonymizes every value afresh under the new key.
