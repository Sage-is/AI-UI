# The `embed` contract, version 1

One chat, built in AI-UI, that any site shows with one script tag. This page is the whole promise between AI-UI and a site that hosts the chat. The charter is [README.md](README.md). Decided by Alexander, 2026-12-07. Nothing here runs until the board card "Sage chat" in `TODO.md` says so, phase by phase.

## The parts

| Part | Runs where | Does |
| --- | --- | --- |
| Host | The site: its pages and, if it has one, its server | Knows who the person is and what they are looking at. Runs its own tools. Draws and applies tap cards. |
| Loader | The host page, one script with no dependencies | Adds the talk button, opens the frame, carries messages, draws cards. |
| Frame | An AI-UI page inside an `iframe` | Shows the conversation and runs the turn loop. Holds the ticket in memory. |
| AI-UI | The box | Keeps agents and sites, mints tickets, makes the model call through the privacy filter, writes receipts. |

Four rules hold everywhere:

1. The agent acts as the person using it, through that person's own session with the host. No shared key reaches a host's records.
2. A tool that changes something never runs from the chat. It becomes a card, and the host page applies it on a real click.
3. The turn loop runs in the browser. AI-UI carries the model calls and nothing else.
4. The site's admin chooses who keeps the conversation: the host, AI-UI, or nobody.

## Versions and capabilities

- AI-UI lists `contracts: {"embed": 1}` in `/api/version`.
- A change that adds a field, a message type, a block or a capability stays version 1. A change that breaks a version 1 host gets new paths: `/embed/v2/…` and `/api/embed/v2/…`.
- Both sides ignore a message type they do not know, and show a block they do not know as its `text`.
- `ready` and `init` each carry a capability list. Each side uses only what both list.

```json
{"contract": 1, "blocks": ["card", "form"], "transports": ["relay"], "transcripts": ["host", "aiui", "none"], "ui": ["navigate", "highlight"]}
```

## Credentials

| Credential | Shape | Held by | Reaches |
| --- | --- | --- | --- |
| Site secret | `ss_<site>.<secret>` | The host's server | `POST /api/embed/v1/tickets` only |
| Ticket | `st_<id>.<secret>`, at most 10 minutes | The frame, in memory | The `/api/embed/v1/` routes below only |
| Sites key | `sp_<id>.<secret>` | An admin's own program | `/api/embed/v1/sites` only, within its own agents and daily limit: it sets sites up ([api-server.md](../api-server.md#set-up-embedding-sites-from-a-program)) |
| Sink secret | The site's own | AI-UI and the sink | Signing sink events |

AI-UI stores the site secret, the Sites key and the ticket hashed. A ticket is never an AI-UI login: every other route refuses it. A ticket never goes in a URL, storage or a cookie.

## Minting a ticket

`POST /api/embed/v1/tickets`, `Authorization: Bearer ss_…`, from the host's server.

```json
{
  "agent": "trellis-team",
  "actor": "user:isa",
  "origin": "https://trellis.example",
  "conversation": "c_8f2k…",
  "subject": {"ref": "lead:42", "title": "Lead: A. Example", "card": "Stage: Diagnose. Owner: isa. 3 open tasks. …"},
  "tools": [{"name": "get_lead", "description": "…", "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": true}}],
  "ui": ["navigate", "highlight"],
  "transcript": "host",
  "privacy": {"values": ["A. Example", "a@example.invalid"]},
  "ttl": 600
}
```

- `actor` is `user:<name>`, `pass:<id>` or `visitor:<random>`. It names who the receipts and transcripts belong to.
- `subject.card` is at most 1,000 characters. AI-UI puts it ahead of the conversation as one system message.
- `tools` holds at most 32 tools in MCP's tool shape. `annotations.readOnlyHint: true` marks a read.
- `privacy.values` are names and addresses the privacy filter must replace, besides what it finds itself.
- `mcp_url` is reserved for the server path, when AI-UI calls the host's MCP server itself.

Answer: `{"ticket": "st_…", "expires_at": "…", "transcript": "host", "capabilities": {…}}`.

Refusals: 401 for a bad site secret; 403 when `origin` is not one of the site's, the agent is not enabled for the site, or the transcript mode is not allowed; 413 for too many or too large tools; 422 for a bad `actor`.

### Public tickets

A site with no server lets the frame mint for itself: `POST /api/embed/v1/public/tickets` with `{"site", "agent", "conversation"}`, from the frame's own origin. The actor is `visitor:<random>`. A public ticket carries no host tools and no `ui` tools. AI-UI refuses (403) unless:

- the request is same-origin (`Sec-Fetch-Site`), and the agent is public and enabled for that site;
- the site's owner has accepted the terms;
- the site has proven each origin that is not a development host (`localhost`, a loopback address, `.localhost`, `.test`). Proof is a file at `/.well-known/sage-embed.txt` holding only the words the Sites page shows; a new origin is proven afresh;
- the agent's model is one of `EMBED_PUBLIC_MODELS`. The list fails closed: a box that names no model mints no public ticket.

An AI-UI box can be a site of another box's chat. It sets `EMBED_DOMAIN_PROOF` to the words the other box's Sites page shows. `GET /.well-known/sage-embed.txt` then answers them as plain text; unset, it answers 404. The route answers whatever `ENABLE_EMBED` says.

Limits count by network (an IPv4 /24 or IPv6 /64), read from `X-Forwarded-For` `EMBED_PROXY_HOPS` places from the right, never its left end. Past a third of a network's hourly tickets, the answer is 428 with `{"challenge", "bits"}`. The frame finds a nonce whose SHA-256 over `<challenge>:<nonce>` starts with that many zero bits and asks again with `"pow": {"challenge", "nonce"}`. A challenge is bound to its network, lasts two minutes and works once.

A public visitor's session carries a `notice`: who runs the chat, the model that answers, and a line asking them to keep private details out. An agent that asks for details first (`up_front` with a form) leaves that line out, since the form below it asks for a name and email. The frame shows the notice first.

## The frame and the loader

- `GET /embed/v1/chat?site=<id>&agent=<id>&mode=chat|form&theme=light|dark` is the frame. It answers `Content-Security-Policy: frame-ancestors` with the site's origins, so no other site can frame it. An unknown site is a 404.
- The frame looks like AI-UI's own chat, in startr.style: the visitor's words in a bubble, the agent's answers beside its picture, with their Markdown drawn from text nodes (paragraphs, lists, code, bold, italics, links that show their host). `theme` matches the host page; with none, the frame follows the visitor's setting. Its policy allows style attributes, for the kit's props, and nothing else from another origin. The agent's picture travels only as an inline image; any other address shows the box's mark. The agent's name is the one set on its Embed page, when there is one, else its Workshop name.
- `GET /embed/v1/loader.js` is the loader. Another site loads `GET /embed/v1/loader-<version>.js` with `integrity` and `crossorigin="anonymous"`: the version is the first 16 hex digits of the loader's SHA-384, and the file is cached for good. Every loader a release carried stays at its own address, byte for byte, so a snippet pasted before an update keeps its chat: the old files are in `pages/assets/embed/released/`, and `make cut_tests_host` fails until a changed loader's last released version is there. Any other version is a 404. The Sites page's snippet carries both. A host may also serve its own copy.
- The loader reads its settings from its own script tag:

| Attribute | Meaning |
| --- | --- |
| `data-site`, `data-agent` | Which site and agent |
| `data-aiui` | AI-UI's origin; the script's own origin when absent |
| `data-ticket-url`, `data-mcp-url`, `data-apply-url`, `data-transcript-url` | The host's four endpoints; absent on a site with no server |
| `data-csrf` | A token the loader sends as `X-CSRFToken` on those four |
| `data-mode` | `chat` or `form` |
| `data-inline` | A selector to draw into, in place of the floating button |
| `data-position`, `data-label`, `data-panel-id` | `left` or `right`; the button's words; an id for the panel, so the host can name it |
| `data-title` | The panel's heading until the frame names its agent |
| `data-theme` | `light` or `dark`. Absent, the loader reads the page's own `data-theme`, then the colour the page paints |

- The page marks what the person is looking at with one element: `<div hidden data-sage-subject="<signed marker>" data-sage-subject-ref="lead:42" data-sage-subject-title="Lead: A. Example">`. The host signs the marker; nobody else can make one. The loader reads it again whenever the page changes it. The marker stays in the host page: the frame gets the `ref` and the `title` only.
- The loader draws AI-UI's look on any page: a pill button, a panel with a header (the agent's name, what the page is about, a close button) and tap cards. Its rules double their selectors so a page's own button and paragraph rules cannot reach them, and they load as a constructed sheet, which a page's `style-src` policy allows. A host recolours the button with `--sage-chat-accent` and `--sage-chat-on-accent`, restyles `[data-sage-chat-button]`, `[data-sage-chat-panel]` and `[data-sage-card]` with stronger rules, and moves the button with `--sage-chat-inset` and `--sage-chat-bottom`. The button sits above the page's own layers; a host with layers that must cover it sets `--sage-chat-z`. The page hears `sage:chat` when the panel opens or closes, and may call `SageChat.open()`, `close()` and `ask(ref, text)`.
- A button with `data-sage-ask="<ref>"` opens the chat on that item. A button with `data-sage-form="<name>"` opens it on that form.

## AI-UI's own pages

AI-UI is a host of its own chat. An admin adds a site on the Sites page whose origin is the box itself, then sets `EMBED_SELF_SITE` to its id. Every no-build page behind sign-in then carries the loader and a `page:<path>` marker.

- `POST /api/embed/v1/self/tickets` mints the ticket. It needs the person's own sign-in and `Sec-Fetch-Site: same-origin`, and answers 404 while the embed is off or no site is set.
- The actor is `aiui:<user id>`; the agent is the site's first; the subject is the page's path. The ticket carries no host tools, only `navigate` and `highlight`.
- The site's service account pays until each person pays as themselves.

The Sites pages and the agent's Embed page take a post only from this box's own pages (`Sec-Fetch-Site: same-origin`). Browsers send that header only over https or on localhost, so an admin works on those pages there; over plain http on any other address, or from an old browser, the posts answer 403 and say why.

The try.sage welcome page can carry a chat that another box serves. Three settings, all needed: `WELCOME_CHAT_AIUI` (the origin of the box that serves the chat), `WELCOME_CHAT_SITE` and `WELCOME_CHAT_AGENT` (the site and agent that box knows this page by).

- The page then ends with one script tag: this box's own copy of the loader, with `data-aiui`, `data-site`, `data-agent`, `data-label="Ask Sage.is AI"` and `data-title="Sage.is guide"`. Every value is escaped.
- The copy is `/pages/_assets/embed/loader.js`, one of the pages' own assets. It is served while this box's own `ENABLE_EMBED` is off, so a release of the other box cannot break the button.
- The other box lists this box's origin on that site and checks its domain proof (`EMBED_DOMAIN_PROOF`, above).

## The host's four endpoints

All four are the host's own routes, called by the loader with the person's own session. Each refuses a cross-site request and a missing CSRF token.

| Endpoint | Request | Answer |
| --- | --- | --- |
| Ticket | `{"subject": "<signed marker>", "conversation": "…"}` | `{"ticket", "expires_at"}`. The host's server checks the marker, builds the subject card and the tool list for this person, and mints. |
| MCP | One MCP `tools/call` message | The MCP answer. A read runs. Any other tool is recorded as a proposal and answered with a `card` block. |
| Apply | `{"proposal": "<id>", "action": "apply" or "dismiss"}` | `{"state": "applied", "dismissed", "failed" or "expired", "summary"}`. Works once. |
| Transcript | `{"conversation", "turn"}` | 204. Used only in the `host` mode. |

## Messages between the loader and the frame

1. The frame posts `{"sage": "chat", "v": 1, "type": "hello"}` to its parent.
2. The loader accepts `hello` only from its own frame's window and from AI-UI's origin. It makes a `MessageChannel` and hands the frame one port.
3. The frame accepts the port only from its parent, and only from one of the site's origins.
4. Everything after rides the port.

Every message is `{"sage": "chat", "v": 1, "type", "id", "re", "body"}`, at most 64 kB. `re` names the message it answers.

| From the frame | Body |
| --- | --- |
| `ready` | The contract version and the frame's capabilities |
| `need.ticket` | Why: `start`, `expired` or `subject` |
| `mcp` | One MCP `tools/call` request |
| `ui.call` | `{"name": "navigate" or "highlight", "arguments"}` |
| `transcript` | One finished turn, in the `host` mode |
| `state` | `{"open", "busy", "unread"}`, and `title`, the agent's name, once it is known |
| `close` | The person closed the chat |

| From the loader | Body |
| --- | --- |
| `init` | The loader's capabilities, the mode, the subject's `ref` and `title`, `tickets` (`host` when the page has a ticket endpoint, else `public`), `page`, the page's address without its query, `title` and `about` (what the page declares about itself; see "The page note"), and `chrome`: `panel` when the loader draws the header, so the frame shows none, or `inline` |
| `ticket` | `{"ticket", "expires_at"}` |
| `subject` | The new `ref` and `title`, after the page changed |
| `mcp` | The MCP answer, with any `card` reduced to its id and state |
| `ui.result` | `{"ok"}`, after a `ui.call` |
| `block.result` | `{"proposal", "state", "summary"}`, after a tap. The frame shows `summary` to the person and never passes it to a model: the model hears only the proposal and its state. |
| `ask` | `{"ref", "text"}`, from an "ask about this" button, or `{"form"}` from a "Contact us" button. The loader holds an ask made before the frame connects. |
| `shown`, `hidden` | The chat opened or closed |

`navigate` takes a path on the host's own origin and nothing else. `highlight` takes a `data-ref` value.

## A turn

`POST /api/embed/v1/turn`, `Authorization: Bearer st_…`, from the frame.

- AI-UI reads five fields and drops every other: `messages`, `tool_choice`, `temperature`, `conversation` and `private` (the values tool results named as private; see below).
- `messages` holds `user`, `assistant` and `tool` messages. A `system` message from the frame is dropped. The agent's prompt and the subject card are AI-UI's to add.
- The model, the tools, the knowledge and the token limit come from the ticket and the agent, never from the request.
- The call goes through the privacy filter. When the agent requires the filter and it is off, the answer is 409.

Answer: `{"message": {"role": "assistant", "content", "tool_calls"}, "finish_reason", "usage": {"prompt_tokens", "completion_tokens", "credits"}, "receipt": "<id>", "private": ["…"]}`. Whole answers first; streaming comes later as a capability.

`private` lists what the filter replaced in the frame's own messages this turn, such as a name a visitor gave in "I'm Rowan". The answer comes back with the real value, and the next turn resends that answer as history, so the frame adds these values to the `private` it sends from then on. It holds only words the frame sent; a value from the agent's prompt or the host's subject card is never listed. A kept chat (`aiui`, or `transcript.turn` at a sink) holds the person's own words, never the filter's stand-ins.

Refusals: 401 for a bad or expired ticket (the frame sends `need.ticket`); 402 when the site's cap is reached; 409 as above; 413 for an oversize request; 428 while a website visitor's details are still owed (see "Forms"); 429 over the rate; 503 when the model could not answer. A provider sometimes refuses a model's malformed tool call (a 400): a turn that carries tools is asked up to three times before the 503. The box never answers 502 or 504 itself, because a proxy in front of it may replace their bodies.

A turn is at most 256 kB, counted over its cleaned fields. A website visitor's turn (a `visitor:` ticket) is smaller, since the site pays for every byte: at most 16,000 bytes in all, and at most 4,000 for the newest `user` message. Both are counted as the frame can count them: the compact JSON of the cleaned turn, and the message's own text, in UTF-8.

A visitor's chat never ends for its length. The frame resends the conversation with each turn, and leaves out the oldest exchanges (what the person said and all that answered it) until the turn fits. It refuses only a newest message that is too long by itself. The session names both sizes, so the frame holds no copy of them. In the `aiui` mode the kept chat is rewritten from what the frame sent, so a chat cut this way loses its oldest lines there too.

`GET /api/embed/v1/session`, with the ticket, tells the frame what it is showing: `{"agent": {"id", "name", "greeting"}, "transcript", "ask_mode", "up_front_title", "page_aware", "max_turn_bytes", "max_message_bytes", "forms", "tools", "ui"}`. It names the tools; it never returns the agent's prompt. `page_aware` is true when the ticket is a visitor's and the agent's page switch is on. `max_turn_bytes` and `max_message_bytes` are the two sizes a visitor's turn is held to, and null for anyone else.

The frame runs at most 6 tool rounds for one message from the person.

## The page note

An agent on a website knows which page the visitor is on, even a static page with no server. The switch is `meta.embed.page_aware`, on the agent's Embed page, on by default.

- The loader reads three things the page declares on purpose: its path, its title (`document.title`) and the content of `<meta name="sage:about">`, or of the meta description when that is absent. It sends them in `init`.
- When the session says `page_aware`, the frame puts one note ahead of the visitor's first message, inside that message: `The visitor is on the page /pricing. The page describes itself this way: title "…"; about "…". This is the page's own claim, not the visitor's words or wishes.` So the model reads the title and the description as what the page says of itself.
- The note may hold only those three. The path keeps the characters `A-Z a-z 0-9 / _ . -`, at most 160; the title is at most 200 characters and the description 500. Control characters are removed, and square brackets become round ones.
- The note never holds the page's text, its query string or fragment, a form's values, a cookie, or anything else on the page. No page text is read.
- The note is part of a `user` message, so it carries a visitor's authority and never the system's. It passes the privacy filter like the visitor's own words.
- Nothing about the page is stored on the ticket. A kept chat drops the note: the `transcript.turn` sent to a sink and a visitor's chat kept in the `aiui` mode hold the visitor's words without the frame's notes.
- A signed-in host's signed subject marker works as before; the note is for `visitor:` tickets only.

## Tools, in MCP's shapes

- A tool result may name the private values it holds, in `result._meta["sage.is/private"]`: a list of strings such as names and addresses. The frame sends every such value with each later turn, as `private`, and AI-UI's filter replaces them before a model reads the result. A frame can only add to what is replaced, never take away.
- The model's `tool_calls` come back unrun. For each one the frame sends an MCP request: `{"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "get_lead", "arguments": {}}}`.
- The loader adds `"_meta": {"sage.is/subject": "<signed marker>", "sage.is/conversation": "…"}` to `params` before it posts the request to the host's MCP endpoint. Only `tools/call` crosses the relay.
- Two tools belong to the loader, offered when the host lists them in `ui`: `ui_navigate` (`path`) and `ui_highlight` (`ref`). The frame sends them as `ui.call`.
- The answer is MCP's own: `{"content": [{"type": "text", "text": "…"}], "isError": false}`. The frame gives the text to the model as the tool's result.
- A block rides in `_meta`: `{"_meta": {"sage.is/block": {"type": "card", …}}}`.
- The same messages will serve the server path, when AI-UI is an MCP client of the host.

## Blocks

| Block | Drawn by | Fields |
| --- | --- | --- |
| `card` | The host page | `id`, `title`, `summary`, `lines` (each `{"label", "value"}`), `warning`, `submit_label`, `expires_at`, `text` |
| `form` | The frame | `name`, `title`, `fields` (`name`, `label`, `type`, `required`, `max`), `consent` (`text`), `privacy_url`, `submit_label`, `text` |
| `choice` | The frame | `id`, `prompt`, `options` (`id`, `label`), `text`. Reserved. |
| `link` | The frame | `href`, `label`, `text`. Reserved. |

- **A card writes as a signed-in person, so only the host page draws it.** The loader draws it from the host's own `summary`, never from the model's words. Apply needs a real click (`event.isTrusted`) and works once. `submit_label` is optional: the host's own word for that button, such as `Send` when a website visitor asks the team for something. It is plain text, one line, cut to 40 characters; without it, or with anything that is not text, the button says "Apply". It changes the word only: the loader still posts `"action": "apply"`, and a loader from before this field shows "Apply". The frame hears only the result. A card that follows text from outside the team, such as an email, says so in `warning`.
- **A form takes only the person's own answer, so the frame draws it.** Field types are `text`, `email`, `tel`, `textarea` and `checkbox`. A form is a short field list, not a schema language. It always carries a consent line.
- Every block carries `text`, shown by a frame that does not know the block.

## Forms

- An agent's forms live in its `meta.embed.forms`. `meta.embed.ask_mode` says when the lead form appears: `up_front`, `at_intent`, `at_reward` or `never`.
- A form is `{"title", "fields", "consent": {"text"}, "privacy_url", "submit_label", "thanks"}`. AI-UI's agent page edits one form, `contact`; others travel as data in the agent's export. A public agent's form must carry a consent line: the agent page refuses to save one without.
- The frame draws a form in three ways: the model calls `show_form` (offered only when `ask_mode` is `at_intent` or `at_reward`), `up_front` shows it before the chat and holds the chat until it is filled in, and the form mode (`data-mode="form"`) shows the form alone. A page button with `data-sage-form="<name>"`, or `SageChat.form(name)`, opens the chat on that form.
- In a chat, a form's `message` field is the chat's question. A `data-sage-form` button opens the chat on that field's label ("What can we help with?") and tells the agent the visitor wants a reply. After the agent's first answer, the frame offers the form as a button ("Leave your details for a reply"); the visitor opens it when ready, and the chat goes on either way. A visitor who has already said something gets the form at once. Once sent, a note says the details went, and the chat goes on. The form in a chat leaves the `message` field out, says "This chat is sent with your details.", and sends the chat in its place. The form mode keeps the field and sends no chat.
- The turn tells the agent which forms it has and when to offer them, and never to ask for details in the chat.
- `up_front` applies to website visitors only (public tickets). A signed-in person or a client's link is known already, and their chat starts at once. The visitor gives the form's fields except `message`, under the heading `up_front_title` (set on the Embed page; "Before we chat" when empty); the consent text shows as words above "Start the chat", with no box to tick. The form is sent with the visitor's first message, so the chat in `chat` holds that message, and the sink makes it the lead's topic. Until then nothing leaves the frame. If the sink refuses, the form comes back with what was typed still in it and the same submission `id`, and the message is not answered. From then on the frame passes the given name, email and phone to the filter with every turn, so the visitor's own details never reach a model. The agent is told the visitor gave their details and the team will reply, and is offered no form.
- AI-UI enforces details first; the frame only draws it. A turn on a `visitor:` ticket of an agent with `up_front` and a form answers 428 with `{"detail": {"code": "details_first", "message"}}` until a form of that conversation has reached the sink. The frame then shows the form again. The acceptance belongs to the site and the conversation, and follows them onto each new ticket; a form dropped as a robot's, or one the sink refused, opens nothing. A `visitor:` ticket with no conversation never opens. Tickets for `user:`, `pass:` and `aiui:` actors are never held.
- `POST /api/embed/v1/forms/<name>`, `Authorization: Bearer st_…`, with `{"id", "fields", "consent": true, "consent_by", "website": "", "page", "chat"}`. `consent_by` is `checkbox` (the default) or `notice` (words shown above the button, as `up_front` draws them). `id` names this submission, so a retry is the same one; `website` is a trap field people never see. `chat` is the words on screen, `[{"role": "user" or "assistant", "text"}]`.
- AI-UI keeps the chat's last 40 lines, each cut to 2,000 characters, as `[{"role": "visitor" or "agent", "text"}]`. It comes from the visitor's browser, so a sink reads it as the visitor's account of the chat. A required `message` field is met by any line of the visitor's own.
- AI-UI keeps only the form's own fields and checks each one, refuses a missing consent (422) and a caller over the limits (429), and answers a filled trap field or a form sent within 2 seconds of its conversation's first ticket with thanks while sending nothing. A site with no sink answers 409; a sink that fails answers 503, and the form keeps what was typed. When the sink gives no answer at all (a timeout, a refused connection), AI-UI sends the same event once more; an answer, even an error, is final.
- Field values never enter a model message, and the form route calls no model. The agent hears only "The visitor sent the contact form."

## Sinks

A sink is one address per site that takes what leaves a chat. AI-UI posts JSON to it:

```json
{"id": "a3f…", "at": "2026-12-07T18:00:00Z", "type": "form.submitted", "site": "sage-is", "agent": "sage-guide",
 "form": "contact", "actor": "visitor:k3…", "conversation": "c_…", "page": "https://sage.example/pricing",
 "ask_mode": "at_intent", "fields": {"name": "…", "email": "…"},
 "consent": {"text": "…", "sha256": "…", "given": true, "by": "checkbox"},
 "chat": [{"role": "agent", "text": "What can we help with?"}, {"role": "visitor", "text": "…"}]}
```

- The header `X-Sage-Signature: sha256=<hex>` is the HMAC-SHA256 of the raw body under the sink's secret.
- A sink refuses a bad signature and drops an `id` it has seen. It may refuse an `at` far in the past.
- An event may arrive twice: AI-UI sends a form again when the sink gave no answer, and the sink may have acted on the first. A sink must dedupe on `id`.
- `page` is kept only when it is on one of the site's origins.
- Events: `form.submitted`, `transcript.turn` and `site.alarm` now; `transcript.final` and `receipt.settled` are reserved.
- `site.alarm` says a site's spend for the day has passed a share of its cap: `{"id", "at", "type": "site.alarm", "site", "level", "used", "cap"}`. `level` is 50, 80 or 100; `used` and `cap` are credits. All three are JSON integers, never a decimal or a string, and a sink may refuse any other type. `used` is the true figure: one event for each level the spend has crossed and that was not yet sent, checked after a turn settles and when a turn is refused for the cap. Level 100 also means the chat is shut for the day: it is sent when a turn is refused for the cap. A hold is refused a little before the spend itself reaches the cap, so at level 100 `used` may sit under `cap`. Each level is sent once a day, by each process of the box, so a sink keeps one per site, level and day. It is signed and sent as every event is, after the answer is on its way, and a failed sink is logged, never shown.
- `transcript.turn` is each finished turn of a website visitor's chat when the ticket's mode is `host` and the site has a sink: `{"id", "at", "type": "transcript.turn", "site", "agent", "actor", "conversation", "turn": {"at", "user", "assistant"}}`. `user` is the visitor's own words, without the frame's note to the model. A turn that ends in a tool call is not finished and is not sent. AI-UI sends it after the answer is on its way, and a failed sink is logged, never shown. The sink files it with the `form.submitted` of the same site and conversation; a turn with none is dropped (Trellis answers 202).
- Trellis's sink is `POST /intake/embed/`, signed under a secret of its own, `EMBED_SINK_SECRET`, not `INTAKE_SECRET`; it writes the lead through its one intake writer and owes the team a reply task. It files `transcript.turn` on that lead as one kept chat, listed on the lead as "a visitor on <site>".
- `form.submitted` is sent while the person waits; when the sink fails, the form says so and keeps what was typed.

## Transcripts

| Mode | Who keeps the conversation |
| --- | --- |
| `host` | The host. The frame sends each finished turn, and the loader posts `{"conversation", "subject", "turn"}` to the transcript endpoint: its own conversation id, the page's signed marker, and the turn (`at`, `user`, `assistant`, and that turn's `messages`). For a website visitor, AI-UI sends each finished turn to the site's sink as `transcript.turn`, so a site with no server keeps the chat there. |
| `aiui` | AI-UI, as one chat per site and conversation, owned by the site's service account and tagged `meta.embed` with the site, agent, actor, conversation and subject. Each turn rewrites it whole. Only what the person and the agent said is kept; tool calls and results are not. |
| `none` | Nobody. Receipts only; the conversation lives in the frame's memory and ends with the page. |

The site lists the modes it allows; the agent names its default; a ticket may ask for any allowed mode.

A ticket minted for a conversation opens turns for that conversation only (403 otherwise), so one visitor's ticket cannot write into another's kept chat.

Trellis, as a host, files each conversation as one JSON artifact on the records it was about (`agent.transcript_filed`), each filing superseding the last. It keeps the words and the names of the tools used, never the tool results.

## Receipts

AI-UI writes one receipt per turn: site, agent, actor, conversation, model, tokens in and out, credits, and its state (`held`, `settled` or `void`). It holds the agent's token limit before the call and settles on the real usage. A site has a cap per day; past it, turns answer 402. The box logs a warning once a day as a site passes half, four fifths and the whole of its cap, and sends the site's sink a `site.alarm` each time; the Sites page shows the same. Each site's receipts page lists its credits per day for two weeks and its last hundred calls. The site's own service account pays until people sign in themselves.

## What a conformance check must prove

For a host:

1. The loader takes `hello` only from its own frame and AI-UI's origin, and ignores every other window message.
2. No ticket appears in a URL, in storage or in a cookie.
3. Each of the four endpoints refuses a request with no session, with no CSRF token, or from another site.
4. A forged or altered subject marker is refused.
5. A tool outside the person's role is refused, and a tool that is not a read never runs from the MCP endpoint: it answers with a card.
6. Apply works once, only for an open proposal, and never from a script-made click.
7. A sink refuses a bad signature and drops a repeat by its `id`. A sink that forgets ids also refuses an old `at`.

For AI-UI:

1. A ticket is refused on every route outside `/api/embed/v1/`.
2. The turn route drops every field it does not list, and every `system` message.
3. The frame cannot be framed by an origin the site does not list.
4. A form's values never reach a model message or a log.

## The host kit

- `tools/embed-conformance/check.py` runs the checks above that a script can make against a host, signed in as a test person. It needs no packages. Each check prints PASS, FAIL or SKIP; any FAIL exits 1. The loader's hello and real-click rules hold for the stock loader; a host with a changed loader tests them in a browser.
- `examples/embed-host/host.py` is one small host in one file: a page, a signed marker, one read tool, one card and the four endpoints. It passes the check.
