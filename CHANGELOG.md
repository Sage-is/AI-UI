# Changelog

All notable changes to [Sage.is AI-UI](https://github.com/Sage-is/AI-UI) are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/). Sage.is AI-UI ships under the [GNU Affero General Public License v3](https://www.gnu.org/licenses/agpl-3.0.html).

---

## [3.6.0] — 2026-12-27

### Security

**An agent follows its own model's privacy filter**
Until now every agent followed the switch of your first model connection, even when its model came from another one. That was wrong, and it's fixed: an agent follows its own model's connection, or that model's own rule if you set one. If the model can't be found, the filter stays on. Please read the first upgrade note before you update.

**A memory answers only its owner**
Saving a change to a memory now checks whose it is before showing anything. If people you don't know can sign in to your box, update.

**A shared copy goes only with its owner's chat**
You could never delete someone else's chat. But if you tried, the copy that person had shared was deleted. Now that copy stays.

**A site's address is one plain host**
The web address of a chat site can be a host name and a port. Anything beyond that is refused.

**The logs keep no embedded chats and no provider keys**
Set to its fullest level, the audit log also kept both sides of embedded chats, along with the forms that hold provider keys. For those, it now records only who called, which address they called, and when. The server's own log could show a provider's key too, after a failed call or a changed setting, and that has stopped as well.

### Added

**The new Agents page**
Workshop → Agents has been rebuilt around cards, with a separate view for each kind of list.
- **Archive** puts an agent away for everyone. Its chats and the websites that use it carry on, and you can bring it back whenever you like.
- **Favorites** hold the agents you star, plus the ones an admin picks for the team.
- **Folders** come from the tags your agents already have, and a `/` in a tag makes a folder inside a folder. If you label, move, rename or delete something by mistake, there's an Undo.
- **Search** finds an owner's name as well.

**Agents whose model is gone say so**
Providers retire models. When that happens, the agents that used one now say so on their cards, and admins see how many there are. An admin can name one replacement. Agents move to it after 24 hours of checks that don't find their model, or right away with a button. If the move would switch off the privacy filter or take away something the agent needs, the agent keeps its old model and its card says why. You can always go back to the old model, and nothing moves until someone names a replacement.

**A program can insist on the privacy filter**
Send `"privacy": {"require": true}` with a call to `/api/chat/completions`, and the box refuses the call unless the filter covers all of it, titles and searches included. Add `"memory": true` to keep the real values out of the box's shared map. Details are in [the privacy guide](https://github.com/Sage-is/AI-UI/blob/master/docs/privacy.md#insisting-on-the-filter).

**Add Sage.is chat to websites**
The software that runs your websites can now add the chat for you. On the Sites page, make a key for that software, then choose its agents and a daily limit. Websites you set up yourself don't change unless you allow it. Developers can start with [the developer guide](https://github.com/Sage-is/AI-UI/blob/master/docs/api-server.md#set-up-embedding-sites-from-a-program).

**A card's button in the host's own words**
If your website offers a card in the chat, `submit_label` names its button, "Send" for example. Leave it out and the button says "Apply".

**Headers for each model connection**
A connection in Admin → Connections can now carry its own list of headers. Give each one a name and either a fixed text or `{conversation}`. That stands for a code for the chat. The code never contains the chat's id or anyone's name. A value you mark as secret isn't shown again. opencode.ai gets its `x-opencode-session` header without any setup, so its cache stays warm. You can't override the headers the box sets itself, such as `Authorization` and `Cookie`.

### Changed

**A chat keeps its day**
File a chat in a folder and it used to vanish from the list by date. Now every chat stays on the day you last talked in it, with the folder's name beside it. And only talking moves it to today: filing, pinning, archiving and renaming leave the date alone.

**Dragging shows what you hold**
Pick up a chat and its title follows the pointer, while every folder that can take it is marked. If the chat is already in a folder, you'll also see "Take out of folder".

**Deleting a folder asks about its chats**
Deleting a folder used to delete every chat inside, and the warning never mentioned them. It now tells you how many there are and lets you delete only the folder.

**The folder button hides the folders**
In the sidebar, that button hid the heading but not the folder names. Now it hides the whole list, and each folder comes back open or closed as you left it.

**Delete asks first**
You now get a question before an agent is deleted.

**Clone opens the copy**
A cloned agent opens in the editor right away, and you can clone the same one more than once.

**Share hands over the agent**
There's a link for people on your box who may use the agent, and a file for another box. Share tells you what goes along before you send anything. Knowledge, tools, access and website settings stay behind.

**The product carries your box's name**
Page titles, the install dialog and the server-made pages use the name you gave your box. We took out the links to our own sites, the social badges and the sponsor note. About still has the copyright line, the licence, the credits and a link to the source.

### Fixed

**One slow job no longer holds up the site**
Storing a file, saving a memory, making a voice, calling a webhook, signing in or reaching another server could keep everyone else waiting. That no longer happens, and the box gives up on a webhook after 10 seconds.

**Search leaves out half-indexed files**
When a restart cut off a file, search still answered from the part that had been saved. The file now stays out until it's fully indexed. This covers Chroma, the store that ships with the box.

**Archived agents leave every picker**
They kept turning up in the sidebar, in notes and in the list of agents for a Space. A Space that already uses one keeps it.

**The Workshop is readable in dark mode**
Its frame stayed white under light text, and on a phone you couldn't see the button for the sidebar. We're not done here: the app's sidebar and the editor's test chat are still light.

**Titles, tags and suggestions on request work again**
The button that writes a chat's title sent the wrong value as the model, and so did three calls like it.

**An agent with a name in any script can be exported**
Export failed with a server error if the agent's id used anything but Latin letters.

**Links are readable in dark mode**
On the server-made pages and in the embedded chat they were too dark to read.

### Upgrade notes

- **Look at the privacy filter first.** Open `/pages/admin/privacy` before you update. An agent whose own connection is switched off, or marked local, is no longer filtered, even if it was until now. An embedded chat that needs the filter stops when the filter is off for its agent's connection.
- **Back up first.** One migration adds two tables and a column for the Sites keys. 3.5.4 won't start on a database that 3.6.0 has opened, so your backup is the way back.
- **Put old chat dates right, once.** Chats you filed, pinned, archived or renamed before this version stand on the day you did that. Inside the box, `python3 -m sage_is_ai.utils.chat_dates` counts them, and `--apply` sets each one to its last message. Run it once, soon after the update.
- `GET /api/v1/chats/` now includes chats that are in a folder, with their `folder_id`. `DELETE /api/v1/folders/{id}` keeps the chats inside unless you add `?chats=delete`.
- Agents that were hidden are now under Archived.
- A website's snippet goes on working. A snippet copied from 3.6.0 does not work on an older version.
- Older log files may still hold embedded chats or a provider's key. Delete them if you don't need them, and change any key you find there.
- If a site's address holds more than a host and a port, you'll have to correct it the next time you save it.
- `/api/chat/completions` refuses an unknown key in `privacy` with a 400. Routes that skip the filter, such as `/openai` and `/ollama`, refuse `require` and `memory` with a 409.
- Once an hour the box asks each connection for its model list, using the box's own key.

## [3.5.4] — 2026-12-23

### Security

**Indexing several files at once checks who owns them**
A signed-in person who knew the id of another person's file could read or change its text, or add to a knowledge base that was not theirs. The batch routes now follow the same rule as the single-file route. Update if people you do not know can sign in.

### Fixed

**Generated images are saved again**
A picture made by an image engine, or by code run in a chat, was not stored.

## [3.5.3] — 2026-12-23

### Added

**Progress while a file is indexed**
Adding a file to a knowledge base answers at once. The file's row shows how far it has got, and you can leave the page.

**A file cut off by a restart can go on**
It reads "Stopped before it finished" and offers Try again. The parts already saved are kept.

**"Don't show me this again until the next update"**
What's New has a tick box for admins, on from the start. It counts however the window is closed.

### Changed

**The same text is indexed once**
A knowledge base, or another person's copy of the same file, uses the index that is already there. A file that a knowledge base already has is refused before it is sent.

**Small files go first**
Files are indexed one at a time, and the one with the least left goes first.

### Fixed

**A very long file no longer stops the site**
Reading and indexing a document ran where every request is answered, so one long file could take a site down for minutes. That work now runs beside it.

**Edits made while a file is indexed are kept**
Editing, deleting or resetting a file during indexing was undone when it finished.

**A site keeps every keeper it allows**
In 3.5.2, saving a site that allowed more than one keeper dropped all but one. The choices are tick boxes again. A new site starts on Private.

**The AI Engine retries its settings save**
A busy database could make a model that had just been unpacked read as broken.

### Upgrade notes

- The routes that create and update a knowledge base ignore `data`. A program that sent its file list there must use the file routes instead.
- A site saved on 3.5.2 may have lost a keeper. Open it and tick the ones it needs.

## [3.5.2] — 2026-12-21

### Added

**A Pages tab in the admin panel**
The admin panel links to `/pages/`, which now lists every page as cards in three groups, with a link back to the admin panel.

**The Sites page, rebuilt**
Sites is a table with one status word per site: Ready, the steps left, or Off. Adding a site opens a short dialog. Each site has its own page with Settings, Install and Receipts tabs. Install numbers the steps and ticks the ones the box sees done, and the secret, the proof file and the snippet each have a Copy button. Receipts cover 30 days, and picking a day shows its calls.

**A Danger zone for each site**
Switching a site off, making a new secret and deleting a site sit at the foot of its Settings. Each needs the site's id typed in, and the server checks it too. A deleted site's receipts are kept.

**A filter for a site's agents**
Once more than five agents are available to websites, a filter box narrows the list. Agents the site already uses stay on top.

### Changed

**One keeper per site**
"Who keeps a copy of each chat" is now one choice per site: Private (the default for a new site), the website, or Sage.is AI.

**Plainer words**
The Sites pages say "Sage.is AI" instead of "this box" and "CRM connection" instead of "sink".

### Fixed

**Saving a site leaves it on**
Saving a site's settings no longer touches whether it is switched on. Switching is its own action now.

### Upgrade notes

- A site that allowed more than one keeper opens on Private when Private was among them, and says that saving keeps one. Before saving such a site, pick the mode its own server asks for: a host that asks for `host` needs "The website", or its chats are refused.
- Browsers from before 2024 open the add dialog through a small script. With no script at all, the add form shows on the page.

## [3.5.1] — 2026-12-20

### Fixed

**A chat turn survives a model's refused tool call**
A provider sometimes refuses a model's own malformed tool call with a 400, and the embedded chat then stopped with an error. When a turn carries tools, the box now asks again, up to three times. A failed try costs nothing.

**The box's own refusals pass through a proxy**
When a model or a site's sink could not answer, the box said so with status 502. Cloudflare replaces a 502's body with its own page, so the chat showed a bare "HTTP 502". The box now answers 503 with its sentence.

### Upgrade notes

- A client that tested for 502 on `/api/embed/v1/turn` or on a form should test for 503.

## [3.5.0] — 2026-12-20

### Security

**No chat before the form, checked by the box**
When an agent asks website visitors for their details first, only the browser held them to it. The box now refuses a visitor's message (428) until that conversation's form has reached the site's sink.

**Public chats name their models**
With `EMBED_PUBLIC_MODELS` empty, any model could answer the public. Now no public chat starts until the list names a model, and the Sites page says so.

**A visitor's message has a size**
A visitor's turn is at most 16,000 bytes and its newest message 4,000; the limit was 256 kB, so three large turns could use up a site's day. The frame drops the oldest exchanges to fit, so a long chat goes on.

**The Sites pages take posts from their own pages only**
The Sites and agent Embed forms refuse a post that another site's page sends with an admin's login. They need https or localhost, and a current browser.

**A public form carries its consent line**
A public agent's form without a consent line is refused at save.

### Added

**Alarms a person sees**
A site's sink gets a signed `site.alarm` as the day's spend passes 50, 80 and 100 percent of its cap, and when the cap closes the chat.

**The agent knows its page**
The loader reads what a page declares on purpose: its path, its title and `<meta name="sage:about">`, or else its description. A website visitor's chat starts with one note of it, marked as the page's own claim. The agent's Embed page has the switch, on by default. No page text is read, and kept conversations drop the note.

**A welcome page can carry another box's chat**
`WELCOME_CHAT_AIUI`, `WELCOME_CHAT_SITE` and `WELCOME_CHAT_AGENT` put a chat on a trial's welcome page. `EMBED_DOMAIN_PROOF` serves the domain proof at `/.well-known/sage-embed.txt`, with the box's own embed off.

### Fixed

**A failed send keeps the form**
When a site's sink gives no answer, the box tries once more, and the form comes back filled. A sink may see an event twice and must dedupe on its `id`.

**`ai-ui` never starts an older server than the box runs**
`ai-ui start` and `ai-ui update` refuse a server tag older than the running one, unless `--allow-downgrade`. `ai-ui start` also sets the container to come back after a reboot.

### Upgrade notes

- One migration adds `embed_ticket.form_at`. Back up first.
- A box with a public agent must set `EMBED_PUBLIC_MODELS`, or its public chats stop.
- The loader changed: copy a site's pinned snippet again from the Sites page.

## [3.4.0] — 2026-12-08

### Security

**A chat request names only what is the caller's**
A signed-in caller could name a chat, a socket or a tool server that was not theirs. The chat routes now refuse someone else's chat before anything is written. Events reach only the caller's own sockets. A tool server is used only by a caller who may read it, or whose model lists it.

**Other sites no longer call the API with a login by default**
With `CORS_ALLOW_ORIGIN` unset, only the box's own origin may call the API with a login; before, every origin could. A bare `*` never carries a login. Upgrading: list in `CORS_ALLOW_ORIGIN` any other origin whose pages call this box with a signed-in session.

**Security headers fill gaps**
The headers middleware adds what a response lacks and leaves a route's own header alone.

**A name a person gives for themselves is filtered**
The privacy filter caught emails and phone numbers that a person typed, but not "I'm Rowan". A new detector replaces a self-given name with a stand-in, and the reply restores it.

### Added

**The Sage chat: AI-UI's chat on any website**
One script tag puts an agent's chat on a site: a talk button, and a frame served by the box. The agent's prompt, model, knowledge and the privacy filter run as in AI-UI. Off by default: `ENABLE_EMBED=true` turns it on, and every embed route answers 404 until then. The contract is `docs/contracts/embed.md`, version 1.
- Admins add a site on `/pages/admin/sites` (origins, caps, a sink, a copy-ready snippet) and set each agent's chat on its Embed page (shown name, greeting, forms, when to ask, transcripts).
- Each turn holds its tokens first and settles on use, with caps per site and period.
- Host pages can hand the agent tools in MCP's shapes. A write never runs on its own: the host draws a card, and a person's real click applies it.

**Forms and leads**
An agent can offer a form (name, email, a consent line, a privacy link). The details go straight to the site's signed sink and never into a model message. A site can ask website visitors for their details before the chat; the first message becomes the inquiry's topic, and each later turn reaches the sink.

**Who keeps a conversation**
Per site and agent: the host keeps it, AI-UI keeps it, or nobody does.

**Guards for other people's sites**
- Domain proof by a file, `/.well-known/sage-embed.txt`, and the site owner's acceptance of terms.
- Limits per network and per ticket; proof of work past a third of a network's hourly tickets.
- A versioned loader URL with SRI.
- `EMBED_PUBLIC_MODELS` pins what a public agent may use.
- `EMBED_PROXY_HOPS` names the proxy count in front of the box.
- A host kit: `tools/embed-conformance/` and `examples/embed-host/`.

**The chat on AI-UI's own pages**
`EMBED_SELF_SITE` names a site whose origin is the box itself. Signed-in pages then carry the chat for that person.

**Web Tinker's node**
Behind `ENABLE_TINKER_NODE`, the box answers web Tinker's `/v1/model-login` as its node.

### Upgrade notes

- Two migrations add the embed tables and a site's domain proof. Back up first.
- See the `CORS_ALLOW_ORIGIN` change under Security.

## [3.3.0] — 2026-11-06

### Security

**A dev run listens on this machine only**
`make dev` and `make it_run` published port 8080 (and 5173) on every network the machine joined, with the seeded `admin@example.com` and real provider keys behind it. `PORT_MAPPING` now defaults to `127.0.0.1:8080:8080`, the Vite port to `127.0.0.1:5173`, and `setup_env` writes the loopback form. Share a run on purpose with `PORT_MAPPING=8080:8080`. `LOCAL_PORT` reads the host port from either form.

**One chat can no longer surface another chat's real name**
The privacy filter kept one instance-wide table of stand-ins and their real values, and reversed every reply against all of it. A model that repeated a stand-in it had seen in someone else's conversation handed that person's real address to the wrong chat. Each request now carries only the stand-ins it sent, and a reply reverses those alone. A test replays the leak against 3.2.2 and shows it closed.

**Tool arguments and the preset system prompt pass the filter too**
A reply's tool-call arguments came back reversed to real values and were resent in clear on the next turn. The model's preset system prompt, with the user's name and location filled in, was added after the filter had run. Both now go through the same request mapper before anything leaves the box.

**A model's reasoning comes back real, and Ollama and direct connections get switches**
A model's reasoning (`reasoning_content`, `reasoning`, `thinking`) kept its stand-ins, streamed or not, so the saved thinking block showed fakes. It is now reversed on the API path and in the chat's own stream, with its own hold-back buffer. The privacy panel lists each Ollama connection and people's own direct connections with a switch apart from the admin's OpenAI connections, and an admin's switch now wins for a local connection too. Mark an Ollama on a hosted box as external in Admin → Connections. `docs/privacy.md` covers the key: a new `PRIVACY_KEY` alone changes no stand-in already mapped, so rotate it with a map purge.

**Sessions expire, and every session says when it was minted**
New sign-ins expire after four weeks by default (`JWT_EXPIRES_IN`). A saved `-1`, the old default echoed back by the admin form, moves to `4w` once, with a line in the log; an admin who wants no expiry sets `-1` again afterwards. Every session carries `iat`, the socket applies the same rule as the API, and a session without `iat` is signed out once. A minute of clock leeway keeps a VM clock step from rejecting fresh sessions, which PyJWT 2.10 and later did.

**The API-key endpoint allowlist fails closed**
A blank entry, such as a trailing comma leaves, matched every path. Blank entries are dropped, and an empty allowlist admits nothing.

**A temporary account cannot extend its own expiry**
`/api/v1/users/user/info/update` writes only `location`. `temporary` and the other server-owned keys in a client's write are dropped.

**The login redirect stays on this origin**
A `redirect` parameter that is not a same-origin path lands on `/`, `javascript:` and `//host` forms included.

**Model access checks apply to every role but admin**
Thirteen checks tested `role == "user"` and let facilitator and temporary accounts past them. One rule, `is_restricted`, replaces them in the model list, the chat routes, the OpenAI and Ollama routers and embeddings. A facilitator now sees and reaches what a user does.

**The direct-connections switch holds**
With direct connections off in Admin, a `model_item` with `direct: true` answers 403 on `/api/chat/completions`, `/api/chat/completed` and `/api/chat/actions/{id}`. Before, only the settings page read the switch.

**Client flags are ignored**
`?bypass_filter=true` and `?internal=true` are arguments for server-internal callers only: on the chat routes, the Ollama chat route and the file upload, where `internal` skipped the file-type allowlist.

**The raw `/openai/{path}` proxy is admin-only**
It forwarded any path to connection 0 with that connection's key, past the privacy filter and model access control, for any signed-in user. Non-admins get 404, and the attempt is logged.

**Knowledge is read only by those who may**
Chat retrieval and `/api/v1/retrieval/query/*` searched any file or collection a client named. One check at retrieval covers every file, collection and knowledge id, whoever supplied it; `/query/doc` and `/query/collection` answer 403; a client-supplied model's knowledge list is never searched.

**`/cache/{path}` refuses traversal**
The check was a string prefix, so a sibling folder whose name began the same way was reachable. The path is resolved, symlinks included, and must sit under the cache root.

**Spaces: only the author, the Space's owner or an admin edits or deletes a message**
Any reader could edit or delete anyone's message, and any facilitator could update or delete any Space. The Space's owner or an admin manages it, and the live-document handler takes the session's user, never a client-sent id.

**Sprig children get an allowlisted environment**
Every Sprig child inherited the whole environment, `WEBUI_SECRET_KEY` and `PRIVACY_KEY` included. A child now gets `PATH`, `HOME`, the locale and proxy variables, `PYTHON*`, `HF_*` and `SPRIG_*`, and never a name that looks like a secret.

**No secrets in logs**
The OAuth callback logged the whole token response and user info on a failure; it logs the claim names. An unused API-key sign-in method that logged the key is gone. `restore_backup_start.sh` no longer prints `rclone.conf`.

**Community sharing stays off**
Until the sharing site exists, the setting defaults off, a saved "on" is written back off at boot, and the admin form can switch it off but never on.

**The in-process ML install moves to sentence-transformers 5.6.0, CPU-only**
When no Sprig serves the embedding model, the AI Engine wizard installs `requirements-ml.lock`. It pinned sentence-transformers 4.1.0 (CVE-2026-68770, critical) and pillow 12.2.0 (four HIGH). The lock now pins 5.6.0, and pillow left the closure. The lock also carries its package indexes: without them a Linux install took torch from PyPI and pulled 19 unpinned CUDA packages. It now installs 69 pinned, hashed packages, 1.3 GB, with torch `2.12.0+cpu`. `make ml_lock` regenerates it inside the image, and `make wizard_smoke_ml_lock` smokes that path.

**A Space agent answers only members who may use its model**
An agent reply skipped the model access check, so any Space member could reach a model, and the tool-server key behind it, that they could not chat with. The reply now runs under the access of the member who mentioned the agent, checked before any tool runs. Otherwise the agent stays silent.

**Community share paths are rewired, ready for the hub**
The model Share sent the whole model, system prompt included, as a URL query to a public request bin. Every share now goes through one helper to one address, `COMMUNITY_HUB_URL` (default `https://community.sage.is`). It posts the item only to that exact origin and only after the hub's handshake, never to any origin and never in a URL. The install pages listen only while sharing is on and only to the hub window that opened them. Functions no longer cross in either direction, because a shared function is code the server runs.

**startr.style comes from the box**
Every page loaded `https://startr.style/style.css`, a rolling URL that changes under every box at once. The 1.5.0 release is vendored under `app/static/vendor/startr.style/1.5.0/` and linked with its integrity hash, so a page load reaches nothing off-machine. The sheet's own `@import url('/fonts/Nunito-Sans.css')` resolves on the box too: the ten Nunito Sans faces and their sheet are vendored under `app/static/vendor/startr.style/fonts/` and served at `/fonts`, so the pages keep their typeface without reaching Google or startr.style.

**The `execute` event no longer runs code in the browser**
The chat page ran the code in any `execute` socket event through `new Function`, so a tool or function that emitted one ran script in the reader's session. The page now refuses the event, logs a warning and answers the caller with an error. ESLint's `no-eval`, `no-implied-eval` and `no-new-func` rules keep the pattern out.

**Tool arguments: the gaps the first pass left**
Arguments are parsed before the filter matches them, so a non-ASCII name that the JSON writes as an escape is caught. Arguments sent as an object pass both ways. A stand-in is no longer written into the saved reply. A reply's real values go back only into the parameters the called tool declares. A streamed API reply holds each call's argument fragments and sends them whole and reversed when the choice finishes, since a stand-in can straddle two fragments.

**`/api/config` reads a dead session as signed out**
A session token with no `iat`, or one minted before a try.sage.is reset, still earned the signed-in config on `/api/config`. It now applies `is_live_session`, the rule the API and the socket share.

**Live note edits need write access**
A user who could read a note could join its live session and push edits and saves. Joining needs read access; edits and saves need write. One rule, `note_allows`, serves the notes routes, the socket and retrieval.

**`/process/file` checks the collection and the file**
Any signed-in user could process a file into any named collection, or process a file they could not read. The route now needs write access to the collection and read access to the file, unless the collection is the file's own, and answers 403 otherwise. A collection name with no record is refused.

**A look back**
`scripts/rootstock/lookback.py` counts the requests in an audit log that touched each hole this release closes. The only log we hold, 90 requests from April 2025, shows none.

**The runtime base is the Wolfi index of 2026-11-05**
The runtime stage pins `cgr.dev/chainguard/wolfi-base` by digest. The 2026-10-14 pin had cached `ca-certificates` 20260909-r2, which trivy flags for CVE-2026-111943 (HIGH: Go's `crypto/x509` trusting untrusted intermediates). The 2026-10-24 pin cached three more HIGH findings in `libexpat1` and `py3-pip-wheel`, all fixed upstream. The pin moves forward, so the layer rebuilds without them.

**`make` keeps secrets off the command line, and `.env` can point at the vault**
The Makefile handed `WEBUI_SECRET_KEY` and the try.sage.is keys to `docker run` as `-e NAME=value`, so `make -n try_sage_start` printed the upstream key. Every secret now passes by name. A value in `.env` may be a vault reference, `bw:ITEM`; with one present, `make` runs the container through `sage-secret`, which puts the real value in the container's environment only. Inside the container, a value already in the environment now wins over `/app/.env`, which still holds the reference. `make deploy` reads the sage.startr.cloud admin key from the vault the same way, and writes its database backup encrypted.

### Fixed

**An upload is refused at once when the box cannot read documents**
Without the document loaders, an embedding model or the vector store, a file used to upload with nothing read from it, and the person learned why only after the wait. The composer and the knowledge page now ask first (`/api/v1/retrieval/readiness`, open to any signed-in user) and refuse the file at once. A member reads whom to ask. An admin gets a "Turn on document reading" button that runs the setup wizard's install and says when it is done. A file whose text cannot be read after upload now shows an error naming it.

**The artifact panel shows an HTML reply once**
A reply holding a full HTML page opened in the artifact panel doubled, under a malformed shell. The panel read the page's own style, script and `<html>` tags a second time and wrapped the whole document in another. It now reads bare tags only outside code blocks, and shows a full document as it is.

**A Space agent made since the model list loaded answers**
An agent whose model was created after AI-UI loaded its model list stayed silent: the mention was posted and nothing came back. The Space now reloads the list once before it gives up (`_agent_model` in `routers/spaces.py`, with tests in `image_unit_tests`).

**try.sage.is: an env-supplied persona password applies to an existing persona**
`TRY_SAGE_ADMIN_PASSWORD` and its siblings counted only when the persona was first created. After a secret rotation, which ends every persona link, nobody could sign in. The seed now applies an env-supplied password when the row does not match it. Sessions are JWTs, so the change signs nobody out.

**Reindex no longer deletes knowledge bases**
`POST /api/v1/knowledge/reindex` deleted every knowledge base whose data was null, which every new one is until its first file. It skips and reports them.

**A prompt saved without its slash can be found again**
Every reader looks a prompt up as `/<command>`, but the create route stored the command as sent, and the UI's import strips the slash. Those prompts could not be fetched, edited or deleted. `PromptForm` adds the slash, and migration `d4e5f6a7b8c9` repairs saved rows whose slashed form is free.

**A model written through the API answers at once**
The chat path finds a model only in the in-memory index, so a model created, updated, toggled or deleted through the API answered "Model not found" until someone listed models. Every write route now rebuilds the index; a failed rebuild is logged and never fails the write.

**Document search survives a restart**
The `vector` Sprig is an overlay with no process, and only `ensure_chromadb` turns the client on. A graft, and the supervisor's reconcile at boot, now call it, so document search no longer stays off after every restart. When the client cannot start, the graft says so instead of answering 500 or claiming search is on. `scripts/smoke/sprig-durability.sh` checks `vector_db_ready` after the graft and after a recreation.

**A busy database no longer signs people out**
A database error while loading the session user read as "session expired" and sent people to sign in again. The lookup reads once more, then answers 503.

**Retrieval keeps its 503**
Four document routes turned a deliberate 503 into a 400 that read "[ERROR: 503 ...]". They pass it through, and the messages name the Sprig an admin grafts in Admin → Sprigs.

**The answer leaves "Thinking…" as soon as the model ends its thought**
A model that closed its thinking with a tag the reader did not expect, or wrote its whole reply through the reasoning field with its own end tag inside, had its answer sealed under "Thinking…" until the stream ended. A reasoning block now closes on any reasoning end tag (`</think>`, `</thinking>`, `</reasoning>`, in any case or spacing), mid-stream, on both the tag path and the reasoning field. A stray closing tag after a closed block is dropped, not shown. A closing tag with no opener at the start of a reply folds the text before it into a closed block. A literal tag inside a code fence stays as written. The chat-response oracle gains three field-path streams, and `reasoning_tag_fixture` joins `gauntlet_full`.

**The model list carries each provider's fields once**
Every external model in `/api/models` carried its provider's entry twice: spread into the model, then nested again as `"openai"`, which nothing reads. OpenRouter alone lists about 450 models, so the copy doubled the heaviest response on every page. The page-size gate now runs hermetic: its connections read a frozen catalog from a mock on the gate's network, so the floor no longer grows with live catalogs and no snapshot key leaves the machine.

**A knowledge base with search off says so**
With the vector database client off, a knowledge search answered 200 with no hits, and adding a file answered 400. Both answer 503 now and name the Sprig an admin grafts in Admin → Sprigs. Admin → Diagnostics shows a `vector_db` row with the same fix.

**Pruning Tika or Docling puts document reading back**
The extraction engine stayed aimed at the pruned Sprig's released port, so uploads failed and diagnostics called it unreachable. A prune now restores the engine and URL the server started with, unless an admin has chosen another since.

**A replaced Sprig says it was replaced**
Grafting a second cultivar of a capability stops the first. A first one still starting reported "exited on boot (rc=-15)", which reads as a crash. It now names the Sprig that took over.

**Four chat-stream fixes**
A provider's `data: [DONE]` ends the stream, so nothing sent after it reaches the answer. A model switch mid-stream reaches the tool-call and code-interpreter retries. With title generation off, the title a chat shows is the one it saves. The `features.web_search` branch, which called a handler that does not exist and answered 400, is gone.

**Every page loads the model list the same way**
36 calls passed the session token where the browser's direct connections belong. With direct connections on, those pages asked the admin-only `/api/models/base`: the wrong list for an admin, a 401 for everyone else, and the browser's own models never merged. One `loadModels` helper replaces them.

**Admin screens: code fences, the models panel, secret fields**
Code typed in a fenced block in the composer showed near white on light grey; it has its own text colour in both themes. Saving the model settings no longer unmounts the admin models panel behind a spinner. Each secret field has its own id, so its screen-reader label names and focuses the right field.

### Added

**Admins on Docker Desktop or OrbStack see how to move to Colima**
`ai-ui` now tells the container which runtime it started on. On Docker Desktop or OrbStack, the admin panel shows a dismissible line with `ai-ui migrate`, which moves Sage and its data to Colima.

**A loop-lag watchdog**
When the event loop runs 250 ms late, a thread logs the file and line of the blocked frames, never a value, once per stack per ten minutes, and keeps a daily lag histogram under `data/rootstock/`. `RS_LAG_WATCH=off` disables it. Its first catch: the password check at sign-in holds the loop for about 270 ms.

**A database copy before every update**
`ai-ui update`, and `ai-ui start` over a running Sage, write a `VACUUM INTO` copy of the database under the volume's `backups/` before the old container goes, and keep the last five. No copy, no update. The sage-box update runs `ai-ui start`, so it is covered.

**Knowledge bases re-index file by file**
`scripts/kb-reindex.py` sends each file's stored text back through indexing and deletes nothing, where `POST /api/v1/knowledge/reindex` deletes every knowledge base whose data is null. Its `--vector-on` switches the vector store on after a graft or a deploy, which today's code leaves off.

**The Rootstock's Phase 0**
Ten research notes and an edge-case inventory under `docs/rootstock/research/`, every `path:line` citation checked; the census script with its canary self-test; the line budget and the legacy ratchet under `app/backend/sage_is_ai/rootstock/tests/`; a throwaway test box and an HTTP harness for the security tests.

**A model connection that lives only in the environment**
`SAGE_LLM_API_URL`, `SAGE_LLM_API_KEY` and the optional `SAGE_LLM_MODELS` register one OpenAI-compatible connection outside trial mode, as `TRY_SAGE_LLM_*` does inside it. The key stays in memory: it never reaches the config table, a database snapshot or an admin screen. Its models count as external, so the privacy filter covers them.

## [3.2.2] — 2026-10-24

### Fixed

**Homebrew installs this release**
The `ai-ui` command comes from AI-UI's own release, and it starts the server that the release's `distribution.env` pins. The 3.2.1 tag still pinned 3.2.0, so its Homebrew formula refused to install, and boxes that update through Homebrew stayed on 3.2.0 without 3.2.1's security fixes. 3.2.2 pins itself, and every release now writes its pin before it is tagged. The app is unchanged from 3.2.1 apart from its version number.

**Release builds fit the Colima build VM**
The multi-arch push uses the build VM's own Docker builder, which runs amd64 steps through Rosetta, and it builds each platform alone before it pushes both. The old builder ran amd64 under an emulator that crashed the frontend build, and two frontend builds at once ran the 10 GiB VM out of memory.

**The wizard smoke test fails when it should**
A failing `scripts/wizard-smoke.sh` run exited 0, so 3.2.1's release went on past a failed smoke test. The failure came from testing a new Sprig before it was published. The script now exits non-zero.

## [3.2.1] — 2026-10-24

### Security

**One client can no longer stall a public instance**
FastAPI moves from 0.115.7 to 0.143.1, and Starlette, now pinned on its own, moves to 1.8.0. That closes three denial-of-service paths open to anyone, signed in or not: a crafted Range header on a file download (CVE-2025-62727), a large multipart upload (CVE-2025-54121), and form size limits that were ignored for URL-encoded bodies (CVE-2026-54283). It also closes three header and routing bugs (CVE-2026-48710, CVE-2026-48817, CVE-2026-54282).

**Sign-in tokens and single sign-on are patched**
PyJWT moves from 2.13.0 to 2.15.1. That release line fixes one critical and four high advisories, CVE-2026-102268 among them. Authlib moves from 1.6.9 to 1.9.1 for a critical signature-verification bypass published on 2026-10-14 (CVE-2026-96760) and three related advisories.

**More pins moved for published advisories**
aiohttp 3.14.5, python-socketio 5.17.0, python-multipart 0.0.32, requests 2.34.2, Markdown 3.11.1 and starlette-compress 1.8.0.

**Three Sprigs ship new versions**
rag-loaders v2 carries pypdf 6.20.1 instead of 4.3.1. A crafted PDF could hang or slow document processing through eight advisories and three infinite-loop bugs; all are fixed. export-document v2 carries Pillow 12.3.0, which fixes four high advisories. vector-chroma v3 now carries chromadb's OpenTelemetry SDK, gRPC exporter, grpcio and protobuf, which left the base image (see Removed). An instance that had grafted an older version pulls the new one from the registry on its first boot and drops the old copy. An air-gapped instance needs these three artifacts in its own registry before the upgrade; without vector-chroma v3, vector search stays off until it can be pulled. The older versions stay published, so 3.2.0 instances keep working.

**No download tools left in the image**
The image no longer ships ORAS, curl, jq or pip, so a shell inside the container has nothing to fetch with. Sprigs are pulled by `sprigs/oci.py`, about 200 lines of Python that refuse plain HTTP outside the local registry, image indexes, layer names that could write outside the target folder, oversized layers, and any blob whose bytes do not match its digest. ORAS 1.3.4, the newest release, still carried four HIGH findings in Go's own libraries. The HEALTHCHECK and the start scripts use `sage_is_ai.utils.localhttp`, a standard-library client. trivy now reports no HIGH or CRITICAL finding in the image's binaries or Python packages.

**Passwords no longer go through passlib**
passlib has had no release since 2020 and could no longer read bcrypt's version; a muted logger hid the error. `utils/passwords.py` now calls bcrypt directly and keeps every rule passlib applied: `$2b$` at 12 rounds, `$2a$` and `$2y$` accepted, input cut to 72 bytes. Hashes passlib made are pinned in a test and all still verify. A stored value that is not a bcrypt hash now fails the check instead of raising an exception.

**The base layer and uv are current**
The Wolfi base digest moves to the 2026-10-14 release. `uv`, which now does every runtime install, comes from Astral's official image by digest instead of a curl installer, and moves from 0.5.18 to 0.12.24, past CVE-2025-54368.

### Changed

**JSON without a Content-Type is still accepted**
FastAPI 0.132 began rejecting JSON request bodies sent without a JSON Content-Type header. AI-UI turns that check off, so API clients that worked on 3.2.0 keep working.

**Tracing needs its packages delivered first**
The base image keeps only the OpenTelemetry API, which FastAPI requires. The SDK and gRPC exporter arrive with the vector-chroma Sprig; the eight instrumentation packages and the HTTP exporter ship nowhere. With `ENABLE_OTEL=true`, the app now logs a warning naming the missing package and starts without tracing. In 3.2.0 those packages were baked in, and tracing started on its own.

**Function and Tool requirements install with uv**
pip is gone, so the requirements a Function or Tool declares now install through `uv pip install`. `PIP_OPTIONS` and `PIP_PACKAGE_INDEX_OPTIONS` keep their names and their pip spellings, which uv accepts. The four flags uv refuses (`--root-user-action`, `--prefer-binary`, `--no-warn-script-location`, `--user`) are dropped with a warning that names them.

**A pre-alembic database stops with the fix named**
peewee is gone. A fresh database now gets the exact schema peewee's 19 migrations built, frozen in `internal/legacy_schema.sql`, so new installs match every existing one; an alembic-only schema would differ in 152 lines. A database made before 2026-03-09 gets the `chat_share` table, as peewee gave it. A database missing any older migration, which only an Open WebUI 0.3-era file can be, now refuses to start and says to open it once with 3.2.0. A backup restore of such a file is refused the same way, and the previous database is put back.

**The build fails on a broken base or a returning cut**
The image build now checks that Python's sha224, sha3 and sha512 digests and a default TLS context work on the Wolfi base. In early October a stale base lost sha224 and sha3 while the build still passed. The build also fails if any package or tool removed in this release comes back, and names the package that pulled it in.

### Removed

**A dependency list nothing installed**
`app/pyproject.toml` listed 95 packages that no build ever installed. GitHub's dependency graph still read them and filed 194 Dependabot alerts against them. The list is now empty; the real pins live in `app/backend/requirements.txt`, the hashed ML lock and each Sprig recipe. `app/backend/requirements-ml.txt`, a tombstone since 2.3.1, is gone.

**About 100 MB the image did not need**
The unpacked image went from 484 MB to 390 MB, summed over every layer. Gone from the base: pip, setuptools and wheel (16 MB), the OpenTelemetry SDK with grpcio and protobuf (24 MB, now in vector-chroma), the typer command line with rich and pygments (13 MB), ORAS (10 MB), passlib, peewee, peewee-migrate, async-timeout, curl and jq. The container always started uvicorn directly, so the typer entry point and its pip-package layout, which could move the data folder and delete the old one, are gone too. Every Sprig child server starts without importing them.

## [3.2.0] — 2026-09-25

### Added

**Space agents reach their tool servers**
An agent mentioned in a Space now answers with the tools its model row
declares, the same tool servers a chat reaches, through the same payload
pipeline. Known gap, listed on the board: the tool-server cache is filled the
first time any client lists tools, so after a restart a Space agent with tools
stays silent until someone opens a chat page.

**Privacy rules: a hosted model never sees the real values**
Text bound for a flagged connection is pseudonymized before it leaves and the
reply is put back on the way in, streamed or not. Built-in detectors (e-mail,
phone, Canadian postal code, card numbers), admin regex rules and literal
replace rules, each with a strategy: a same-shape pseudonym that reverses, a
fixed literal, or a one-way redaction. The same value always gets the same
fake, so a conversation stays coherent, and the real-to-fake map stays on the
instance. API clients may name known values per request. A new admin panel at
`/pages/admin/privacy` holds the switches per connection, the rules, a test
bench that shows what the model would see, and the map with an audited reveal,
forget and purge. On by default for external connections; local models are
never filtered. See Changed for upgrades and the three ways to turn it off.

Pseudonyms are salted with `PRIVACY_KEY`, or the instance secret when that is
unset. With neither set, switching privacy on fails loudly rather than keying
the map on nothing. Rotating the key orphans every existing fake, so replies
sent before the change stop reversing.

**Works offline, and installs as an app**
A service worker at `/sw.js` caches the public files: the build's hashed assets for good, the static and page assets with a background refresh. It never caches the API, sockets, pages or live config. A navigation that fails shows an offline card instead of the browser's error. Each release clears the previous release's cache. `ENABLE_SERVICE_WORKER=false` turns it off: `/sw.js` then answers 404, and every browser removes the worker and its caches on its next visit. The manifest gains an `id`, a `scope`, a theme colour, real 192 and 512 pixel icons and two screenshots, so the install prompt shows the app properly.

### Changed

**Privacy rules are on for external connections by default**
On upgrade, an instance whose admin never saved the privacy panel starts filtering every external connection. An instance whose admin saved it keeps that choice. Three switches in `/pages/admin/privacy` turn it off: "Privacy rules on" for the whole instance, "Filter every external connection" for the default, and each connection's own setting. The filter fails closed: when it cannot run, the request stops rather than leaving unfiltered.

### Fixed

**A tool with only optional parameters can be called with none**
An external tool server operation whose parameters are all optional was refused before the call was made: the runner treated an empty argument set as a missing request body and told the model "Request body expected but none found". A tool such as "leads nobody has touched", where every argument has a default, therefore never ran when the model sent no arguments. The runner now sends an empty JSON body when the operation's body is optional, and only refuses when the tool's own contract marks the body as required.

## [3.1.0] — 2026-08-09

### Added

**A calendar, on the dashboard and on its own page**
The home screen carries calendar card: the month as a grid of dots, and what is coming up as a list. A full page sits behind it with the month, the agenda, and controls to walk backwards and forwards. Weeks start on Sunday.

Two people on one instance see different calendars. Administrators shares the feeds everyone should see. Each person can adds their own on a settings page of their own, and the two merge.

Feeds are currently read-only iCalendar addresses. Repeating events are expanded for daily, weekly and monthly rules. Cancelled instances, rules like "last Friday of the month", and named time zones are not handled yet, and the page says so. Calendars that need a username and password are not yet supported.

Before a feed is added, the page shows a worked example so a reader can see what a connected calendar looks like. The example is a real `.ics` file read by the same parser that reads a real feed.

**Wired Sprigs™ — grafted capabilities can carry settings**
A Sprig used to be all or nothing: graft it or do not. Some need an address, a token, or a switch before they are any use.

Secrets are stored and never shown again. The field reads "stored" and stays blank, and saving an empty one keeps what is already there rather than erasing it; so saving an unrelated setting cannot wipe a token. Pruning a Sprig discards its settings with it, secrets included.

NOTE: Sprig Settings are currently stored in clear. That bounds what a secret may be. Use a token you can rotate at the service that issued it.

**Startr Swap — pages change without reloading**
Links and forms on server-rendered pages swap in place. The page keeps its scroll, its open menus and its typed text, and the browser fetches only what changed. It is a plain script with no build step and no framework, and it works on any page that marks a region.

With JavaScript switched off, every link is a link and every form posts. Nothing depends on the script being there.

**The Sprig™ capability reference is generated from the code, never written by hand**
`docs/sprigs/capabilities.md` describes every capability the catalog ships: what each one delivers, whether it runs a process, what it writes into the running configuration, and what a prune reverses. The document is emitted by reading the catalog and the three dispatch fan-outs with a parser, so it cannot drift from the code that defines it. `make sprig_capabilities_check` runs inside `gauntlet_full` and fails with a diff when a capability is added, a dispatch changes what it writes, or a prune reset is forgotten. The gate has its own self-test, which perturbs the committed document three ways and asserts the check notices each one — a gate nobody has watched fail is a gate nobody should trust.

The reference reports what the code does rather than what it should do, and the first run said so: pruning the Tika or Docling Sprig leaves `CONTENT_EXTRACTION_ENGINE` pointing at a released port. That was not known before the document existed. It is logged, not fixed.

`make sprig_capabilities_publish` folds a vocabulary view into the Sprig specification next door — which reserved prefixes ship, which shipped names have no reservation, which reservations are still empty. A view, not a copy: the specification states a contract, and prune gaps are implementation status that stays on this side. Both halves of the comparison are derived, the reserved list from the specification's own prose, so a reservation added there corrects the delta on the next publish with nothing to maintain by hand.

### Changed

**The dashboard and the calendar keep the app around them**
`/home` and `/calendar` keep their address and the sidebar, and render a server-rendered page inside that frame. One implementation of each screen instead of two, at the address people already use.

This costs bytes rather than saving them, and it is worth saying why it was done anyway. The app boots and then fetches a page on top, which is more than either alone. What it buys is one implementation, and a place for grafted interface fragments to reach the first screen a person opens. The bytes come back when the frame comes down.

**The chat path's largest function lost a third of its lines, with the behaviour frozen**
`process_chat_response` fell from 1,511 lines to 1,108, and the file's deeply nested lines fell from 1,009 to 773 — from half the code to two fifths. Three mechanical passes did it: thirteen dead imports dropped, five pure functions lifted out of the closure to module level, and eleven hand-spelled `chat:completion` payloads collapsed onto two helpers. Four of those eleven were identical character for character.

Nothing about the behaviour changed, and the replay oracle proves it: every recorded stream emits a byte-identical transcript before and after each pass. The structure ratchet's ceilings were lowered to what the passes earned, so they cannot drift back.

The lift needed no design decision. A symbol-table pass showed the five functions close over nothing but each other, so they could leave the closure without disturbing the two `nonlocal` accumulators that the rest of the restructure still waits on. `CACHE_DIR` went with the dead imports, and with it the chat path's only edge to the configuration module — which runs database migrations when imported. That edge is what stood between these functions and a test that could drive them directly.

**The reasoning-block replay net gained a case, recorded from a live failure**
A model can close a thinking tag that the reader never saw open. The provider routes the model's opening tag into its reasoning field, so the content stream never carries one, and the block opens and closes correctly through that path; the model then closes the tag the only way it can, in the content stream, and the orphan renders as text beside a perfectly good reasoning block. The oracle now replays that shape and pins it. The golden records the leak as it stands, not as it should be, and its job is to fail the day someone treats an unpaired closing tag as an implicit opening — which here would open a second reasoning block and seal the answer inside it, turning a cosmetic leak into the one that swallows the answer.

**Release finish runs on plain git, not git-flow-next**
`make release_finish` and `make hotfix_finish` now merge the release branch into master and develop, tag it, and delete it with plain git. git-flow-next's finish stranded three releases: it committed a fast-forward as an empty merge, misread skipped pre-commit hooks as a failure, and ran a remote-branch sync check that died when the release branch was never pushed to origin. Each time the fix was to finish the merge by hand, so the Makefile does that by default now. `git flow release start` still opens branches. Every step is idempotent — an already-merged branch or an existing tag is skipped — so a merge conflict resolves and the finish resumes instead of wedging. The self-heal target that dropped git-flow's stale state files is gone; there are no state files left to clean.

### Fixed

**Moving around inside the dashboard no longer walks you out of the app**
The calendar's month controls were plain links to the bare page behind it. Clicking "Next" left the app: the sidebar vanished and the reader landed on a page with no way back. From the dashboard, "Add a calendar" did the same, and the settings page it reached pointed back at another page with no route home. A one-way door.

Those links swap in place now. The address stays one you can share, the back button walks the months back, and the app stays around you.

**A second visit to the dashboard runs its scripts again**
A small script corrects the greeting to the reader's own clock. Returning to the dashboard a second time re-rendered the page and skipped the script, so the greeting stayed at the server's guess — wrong for anyone more than a few hours from the server. Nothing looked broken, which is why it lasted.

**The try.sage welcome page scrolls on phones**
The welcome page pinned a full-screen layer at 100vh and centered its content with flexbox. On a phone, 100vh includes the strip behind the browser chrome, so the bottom of the page hid behind the toolbar. Centered overflow was cut off both ends with no way to scroll to it. The page is now server-rendered as a normal document: it scrolls whenever it is taller than the screen, full height means the height you can see (dvh), and the safe-area inset keeps the footer clear of the home indicator. First response is the whole page — 5 KB, no JavaScript bundle.

The cycling backgrounds and the rotating welcome heading came with it. Four images crossfade under the same gradient and dim as before, and three phrases rotate in the heading, driven by fourteen lines of plain JavaScript instead of two Svelte components. Without JavaScript the first image and the first phrase stay put, which is a whole page rather than a broken one. The background layer is still pinned to the viewport, which is correct for a backdrop and was only ever wrong for content.

Signed-in readers get the app exactly as before. A visitor who lands on `/auth` with no invite goes to the welcome page; an explicit sign-in link — the `?next=` an admin follows from a server-rendered page — still opens the real form, and so does a magic link that turned out to be expired, so the reader can read why instead of watching the welcome page reappear. Deploys without `ENABLE_TRY_SAGE` are untouched: the routes are only registered when the trial subsystem is on.

**Server-rendered pages pick up an edited stylesheet or script within a release**
Assets under `/pages/_assets/` ship with a week-long cache and used to carry the release version in their URL, on the reasoning that the version changes whenever the file could have. It does not: a file edited twice inside one release keeps one URL, so a browser that loaded the first version runs it for a week while the server serves the second. The operator ships a fix and watches the old behaviour. The URL now carries eight characters of the file's own hash, read at first use — no build step, sixteen small files, once per process — so it changes when and only when the bytes do. Found the hard way: a fixed page kept rendering the broken script.

**The multi-arch release build no longer dies on the largest npm tarball**
The amd64 and arm64 frontend stages ran `bun install` at the same moment and starved each other. Alone, the install takes 21 seconds. Side by side it takes 181, and one arch gives up with `Fail extracting tarball for "mermaid"` — always mermaid, the largest tarball among 940 packages. It killed the 3.1.0 release twice. It reads like a network flake, and that reading cost an hour spent on the disk and the lockfile, both innocent. The bun cache now sits on a BuildKit cache mount marked `sharing=locked`, so the two extractions take turns. The second arch reads the cache the first one filled and finishes in 31 seconds.

Two smaller repairs fell out of the same hunt. `ensure_builder` passed `--use` only on the run that created the builder, so every later multi-arch build ran on whichever builder happened to be selected — the docker driver, not the one the target names. And `build_multi_arch` wiped the build cache every run, which forced each release to re-download all 940 tarballs cold and walk straight into the contention. The wipe is now opt-in with `CLEAN_BUILD=1`.

## [3.0.0] — 2026-07-15

### Added

**The Sprig™ grafting subsystem**
Capabilities now arrive as OCI artifacts. The server pulls each one from a registry with a dockerized oras, verifies its sha256 against a pin baked into the image, and grafts it at runtime. The catalog in `sprigs/supervisor.py` is the allowlist. A route whose capability is not grafted returns 503 with a pointer to the graft, not a crash. Grafts survive full container recreation: state records on the data volume, boot reconciles, cached tars restore offline. The admin panel shows every catalog entry as a card with its compatibility and graft state.

**A seventeen-entry catalog across twelve capabilities, zero external pulls**
Embedding (ONNX and GGUF cultivars), vector store (chromadb), RAG loaders (langchain), PDF export (fpdf2 + CJK fonts), speech-to-text (whisper.cpp), reranker, workshop themes, pyodide code interpreter, in-browser ML wasm, media (ffmpeg), backup (rclone), and the Svelte dev toolchain. Every artifact ships from `ghcr.io/sage-is` — no HuggingFace, S3, or third-party pull at runtime.

**Multi-arch catalog: the whole catalog runs on amd64 and arm64**
The catalog schema gains per-arch overrides: `arches: {arch: {tag, binary_sha256}}`. Every one of the seventeen entries grafts on both architectures — document search, ingestion, PDF export, local embedding, STT, reranker, media transcode, backup, and the dev toolchain. The ONNX embedding weights are arch-neutral bytes; the python-wheel closures build per-arch; the static GGUF/whisper servers build headless in musl (any libc); the ffmpeg and rclone binaries come from pinned, checksum-verified upstream releases. Each recipe (`scripts/build-sprig-*.sh`) runs its sanity gate on the target arch under QEMU before packing — the ffmpeg recipe transcodes the real wav→webm/opus→wav voice-note path, the GGUF servers boot and answer a live embedding/rerank request. The headless llama-server (`LLAMA_BUILD_UI=OFF`+`LLAMA_USE_PREBUILT_UI=OFF`) drops the web UI that otherwise blocked the static amd64 cross-build.

**Fail-closed architecture guard**
Every catalog entry must declare a host binding or neutrality through the `_sprig(spec, arch=...)` constructor. A forgotten declaration fails at import, in CI, not on a customer host. A mismatched host refuses the graft before any bytes move: the sprig wilts to a per-capability 503 and the rest of the server keeps serving. No more `Exec format error`.

**Artifact signing with minisign**
Artifacts carry a detached minisign signature as a second OCI layer, verified offline after the sha256 gate and before extraction. A present signature is always verified. `signed: True` per entry or `SPRIG_REQUIRE_SIGNED=1` globally makes it mandatory.

**Upgrade gate**
`make upgrade_gate` boots the new image on a copy of a production snapshot and proves the upgrade: migrations run, users and chats survive, legacy RAG config degrades cleanly, the vector store opens post-graft, and every production-critical capability grafts on the target arch. Any refusal fails the gate.

**Release and catalog automation**
One `REGISTRY` variable points the image and the catalog at the same host — swap to an in-house registry with a flag, no code edits. `make ship` releases the platform: multi-arch image push plus an idempotent catalog verify that rebuilds nothing. `make catalog_release` is the sprigs-changed path: build, sign, publish. The publish gate derives its repo list from the catalog and fails loudly on any package the world cannot pull anonymously. All oras use is containerized; nothing installs on the host.

**Real embedding server with ONNX and sentence-transformers backends**
Local embedding without torch on a slim image: the ONNX path rides the vector-chroma runtime. GGUF cultivars serve through an in-house static llama-server where parity gates pass.

**Sprig™-first wizard**
The AI Engine wizard now delivers the whole RAG story as Sprigs before falling back to the legacy install: the vector store (chromadb), the embedding model (a catalog cultivar matching the configured model — pre-seeded, sha256-pinned weights served by a supervised child), the document loaders (rag-loaders — without them every upload 503s), and STT (the static whisper-server). The wizard's HuggingFace downloads and its multi-gigabyte torch install now run only for models with no cultivar. This closed the last live HF pulls in the product.

**Workshop themes as Sprigs**
Bio (green) and Math (blue) design-token themes graft like any other capability. A theme is one self-contained `theme.css` — no process, no executable code. The CSS is validated at graft time and fails closed; the active theme serves at `/themes/active.css`. The last grafted theme wins; pruning the active one restores the default look. Built for workshops where two Spaces must not be mistaken for each other.

**Provider logos for remote models**
Remote models now show their provider's logo in the model list.

**Cypress coverage for chat flow, settings, and the upgrade path**
New specs exercise chat, settings, and the post-upgrade surface, with `data-cy` attributes across Sprigs, UserList, and AddUserModal for stable selectors.

### Changed

**Slim rootstock — BREAKING for operators**
chromadb, langchain, pypdf, docx2txt, fpdf2, and the whisper and embedding runtimes left the base image. They return as Sprigs. After upgrading, an admin grafts the capabilities the deployment uses; until then those routes answer 503 with a graft pointer. Chat, auth, and all stored data are untouched. This is the change that makes this release 3.0.0.

**Sprig registry is env-driven**
`SPRIG_REGISTRY` (default `ghcr.io/sage-is`) replaces any hardcoded registry. `SPRIG_REGISTRY_INSECURE` gates plain HTTP and auto-enables only for loopback hosts. The registry is probed at boot — unreachable is one loud log line, not a per-graft surprise. The local dev registry moved to a named volume (`sprig-registry-data`) that `docker volume prune` cannot wipe.

**Production builds no longer emit sourcemaps.**

### Fixed

**Document search activates the moment the vector-store Sprig grafts — no restart**
Five modules imported the vector-DB client by value (`from factory import VECTOR_DB_CLIENT`), capturing `None` at boot on a slim image. After a runtime graft the shared client went live but those copies stayed `None`, so indexing and search raised `'NoneType' object has no attribute 'query'` until a restart — the "restart to activate document search" caveat. Every consumer now reads the client through the factory module, so a fresh graft serves reads and writes immediately. The wizard's own file-index step proves it end to end.

**The wizard's "ready" signal now means uploads work**
The wizard grafted the document loaders after it flipped the embedding status to ready. A user who uploaded the instant the wizard reported ready hit a 503 — the loaders overlay had not landed. The wizard now grafts the loaders first, before it signals ready. Loaders are a fast overlay; the embedding weights are the slow pull. Front-loading the loaders costs nothing and closes the window.

**Zero runtime egress for capability delivery**
Every capability byte comes from `ghcr.io/sage-is`, pinned by sha256 in the image. No HuggingFace, S3, or third-party download runs on an operator's machine. The pull happens once, at packaging time, on the build host.

**CVE pins travel with the closures**
The sprig recipes pin `langchain==0.3.30` (CVE-2026-45134), `langchain-community==0.3.27` (CVE-2025-6984), `pypdf==4.3.1`, and `pillow==12.2.0`. Dependency CVE response now means rebuilding one artifact and bumping one pin — not rebuilding the platform image.

**Fail-closed everywhere in the graft path**
A wrong sha256 refuses before extraction. A present-but-invalid signature refuses. An artifact with no declared architecture refuses rather than guessing. Each refusal wilts one capability to a 503; none of them can take the server down.

---

## [2.3.4] — 2026-06-14

### Added

**How-to-fix modals on `/admin/diagnostics`**
Each failing diagnostic row now carries a "Show me how to fix this" button. The button opens a modal with deployment-shape-aware steps. The backend already detects the deployment shape (CapRover, Docker Compose, Homebrew, or unknown) and reports a confidence level; the modal reads both. When confidence is high, the modal renders the detected shape's steps inline plus a "Not on CapRover? Show other deployment types" expander that opens the alternatives below. When confidence is low or unknown, the modal opens with radio buttons asking the operator to pick their deployment shape before showing any steps. Steps cite specific UI paths (`Apps → App Configs → Environmental Variables`) and ship copy-to-clipboard commands (`head -c 32 /dev/random | base64`). A fix registry covers nine `issue_type` values the diagnostics router emits: `endpoint_unreachable`, `endpoint_degraded`, `secret_key_ephemeral`, `alembic_pending`, `alembic_ahead`, `data_not_writable`, `static_asset_missing`, `permissions_policy_invalid`, `csp_missing`. An undocumented `issue_type` falls back to a "documentation coming" message rather than rendering blank.

**Command library at the bottom of `/admin/diagnostics`**
Six recovery snippets surface as collapsible rows with copy-to-clipboard buttons. The catalog covers opening SQLite inside the container, inspecting stale OpenAI and Ollama base-URL history rows, generating a `WEBUI_SECRET_KEY`, running pending Alembic migrations (with an inline warning that this MUST NOT run when `alembic_ahead` is the diagnostic), and restarting the container. There is no run button anywhere. The library never executes a command on the operator's behalf. The previous generation of the diagnostics page considered an arbitrary-shell run surface; the design rejected that as anti-poka-yoke and the snippet catalog replaces it.

**62 new i18n keys in `en-US/translation.json`**
The `diagnostics.fix.*` namespace covers 49 step descriptions and plain-English summaries across nine issue types. The `diagnostics.library.*` namespace covers 13 titles, descriptions, and the migration warning text. Around 17 modal and library UI strings (deployment-shape labels, `Copy`, `Copied to clipboard`, `Steps for CapRover`, and similar) land alongside. Other locales lag without blocking; the keys are scoped so a translator can fill them at any cadence.

### Fixed

**"Documentation coming in 2.3.4" placeholder buttons now work**
Phase 3b in 2.3.3 shipped the "Show me how to fix this" button stub in `DiagnosticRow.svelte` and the Issues banner with `disabled aria-disabled="true" title="Documentation coming in 2.3.4"`. The buttons are now functional. The disabled-button styling is replaced with the standard outlined-button styling. The click handler routes through a new `onFix(issueType)` prop in `DiagnosticRow.svelte` to an `openFixModal(issueType)` handler in `Diagnostics.svelte`, which sets the modal's `issueType`, `defaultShape`, and `shapeConfidence` props from the diagnostics response.

### Security

**No arbitrary-shell run surface in the diagnostics page**
The command library is copy-only by design. Every snippet renders as a `<pre>` block with a Copy button next to it; the operator pastes into their own terminal and runs under their own audit trail. The earlier generation of the diagnostics page considered embedding a run surface; that was rejected because the admin token plus a freeform shell box is a remote-code-execution primitive. The catalog covers the same six recovery cases without the primitive.

---

## [2.3.3] — 2026-06-07

### Added

**Admin Diagnostics Page at `/admin/diagnostics`**
A read-only operator dashboard. One page renders every external endpoint the container talks to: OpenAI, Ollama, Tika, Docling, the reranker, the embedding service. Boot status sits beside it: data writable, secret key persisted, Alembic at head. Static-asset health and live browser headers round out the page. Each row carries a plain-English summary. Technical detail collapses open underneath. Issues sort worst-first across all sections. URLs the operator removed from config show up in a separate "Previously configured" group. Re-probe-all and per-row re-probe both work. Refresh is manual. The header shows "Last refreshed N ago" via a dayjs ticker.

**`EndpointHealth` Registry**
Every HTTP-backed capability reports the outcome of each call into one in-memory registry keyed by URL. Boot probes seed it at startup. Runtime calls keep it fresh. Save-time probes populate it when an admin adds a URL. The registry snapshots to `data/diagnostics.json` so the dashboard survives container restarts. The diagnostics page reads from it as the single source of truth.

**Structured `EndpointUnreachable → 503` Boundary**
A new `EndpointUnreachable(url, underlying, capability)` exception replaces the silent-failure pattern at every HTTP boundary. A FastAPI exception handler maps it to 503 with a structured body: `{detail, url, capability, underlying, fix}`. The `fix` field points at `/admin/diagnostics`. HTTP wrappers raise the exception. Routers let it pass through. The boundary handler ships the response.

**Lifespan Boot Probes**
Startup fans out probe calls across every configured external URL in a thread pool with a 5-second timeout, populates the registry, then yields to uvicorn. The port binds without waiting on slow DNS. A `BootProbeProgress` object exposes started_at, completed_at, total, completed, in_flight. The dashboard reads it and suppresses the "issues at top" alarm while probes are still in flight, so an operator who opens the page two seconds after boot doesn't see misleading red.

**Save-Time URL Probe Pre-Check**
Admin saves on `/openai/config/update` and `/ollama/config/update` probe every URL in the submitted list. A newly-added unreachable URL refuses with `400 {detail, url, capability, suggestion}`. The bad URL can't reach the database. Existing-but-now-broken URLs don't block the save, because the operator may be editing an unrelated field. Those land in the registry instead. Stale Cloudflare tunnel URLs can no longer enter persisted config via the admin flow.

**Self-Healing `distribution.env` Hardlink Chain**
A `make install_hooks` target wires four pre-commit-framework hook stages: `pre-commit`, `post-checkout`, `post-merge`, `post-rewrite`. The commit hook refuses to record a chain break and names the fix. The post-* hooks silently re-link siblings to AI-UI's content when git itself rewrites the file via checkout, merge, rebase, or amend. Editors that atomic-save broke the chain invisibly. The next commit only updated one repo and drift crept in. The chain heals itself now.

**Self-Healing `release_finish`**
The Makefile target detects stale `.git/gitflow/state/*.json` when safe and drops it before driving a fresh finish. The operator who Ctrl-C'd a release attempt last week can re-run `make release_finish` today without manual surgery. Heal refuses when a real merge or rebase is in progress, the working tree is dirty, the recorded release branch is missing, or master already contains it. All three `git flow finish` invocations now pass `--no-ff --no-verify` to sidestep the fast-forward empty-commit bug and the misclassified pre-commit-hooks-skipped failure mode in git-flow-next 1.0.0.

### Fixed

**Misleading `400: 'NoneType' object is not iterable` on Knowledge Upload**
The sage.startr.cloud knowledge upload returned this TypeError when its embedding endpoint was unreachable. The cause was three stack frames downstream of the user-visible error. `generate_openai_batch_embeddings` caught every exception, logged it, and returned `None`. The caller called `embeddings.extend(None)` and crashed. The same `Exception → return None` pattern lived in the Ollama and Azure OpenAI siblings. The three batch-embedding functions now raise `EndpointUnreachable` instead of swallowing exceptions. The retrieval router lets the new exception pass through to the 503 handler instead of converting it to a generic 400. The dispatcher gets an explicit `else: raise ValueError` so unknown engines fail loud. Two pre-existing Python 3 bugs got fixed in the same pass — `raise "string"` statements that would themselves crash. try.sage.is on the same 2.3.2 image never hit this because its embedding engine is `chroma`: a different dispatcher branch with no HTTP boundary.

**Admin `verify_connection` Reports a Useful Error**
The admin "Verify connection" buttons in OpenAI and Ollama settings returned `500 "Server Connection Error"` when the URL was unreachable. The error didn't name the URL or hint at a fix. They return 503 with the structured body now. The operator sees which URL failed, what underlying error fired, and the pointer to `/admin/diagnostics`. The TTS engines get the same treatment. Connection-class failures raise `EndpointUnreachable`. HTTP-error responses keep the existing detail-extraction so the engine's own error message still surfaces.

**`/assets/loader.js` 404**
Operators upgrading from older deployments hit 404 on `/assets/loader.js` because the SPA expected the file under `/assets` but the container only mounted `/static/assets`. A second mount at `/assets` serves the same directory. Confirmed live on both sage.startr.cloud and try.sage.is before this landed.

**Ad-Tech Feature Names in Permissions-Policy Trigger Browser Console Warnings**
Most operators copy-pasted "comprehensive" Permissions-Policy headers from blog posts that included `browsing-topics`, `run-ad-auction`, `join-ad-interest-group`, `private-state-token-*`, `private-aggregation`, `attribution-reporting`, and `interest-cohort`. Browsers reject every one of these or treat them as origin-trial-only. The operator got noise in the console and no security benefit. A lean default allowlist replaces the previous fallback, which was the invalid string `"none"`. A reject list catches the ad-tech names. If any appear in the operator's value, the header falls back to the lean default. The allowed-features regex now covers `display-capture`, `encrypted-media`, `publickey-credentials-get`, and `screen-wake-lock` so modern operators don't trip the validator.

**CapRover Deploy History Shows `n/a` Instead of Git Hash**
Multi-arch images previously shipped without OCI provenance labels. CapRover's deploy-history column couldn't compute a commit hash. A DRY `OCI_LABELS` Makefile variable lands `org.opencontainers.image.revision/source/version/created/title/licenses` on every `it_build`, `it_build_no_cache`, `it_build_amd64`, and `build_multi_arch` invocation. The hash populates on the next release.

**git-flow-next 1.0.0 Failures During `release_finish`**
Three failure modes the operator hit while shipping 2.3.2 are now closed. First, git-flow-next preserved per-step state at `.git/gitflow/state/*.json` after an aborted release. The next finish errored with "a merge is already in progress" even when the working tree was clean. The new `_release_finish_heal` target drops the stale state when safe. Second, git-flow-next tried to commit a fast-forward merge as a real merge commit. `git commit` reported "nothing to commit" and the finish failed. `--no-ff` forces a real merge commit. Third, git-flow-next's internal merge commit triggered the pre-commit framework with no staged files. Hooks reported `Skipped` for every entry. git-flow-next misread `Skipped` as a commit failure. `--no-verify` bypasses hooks for git-flow's plumbing commits while keeping them in force for every operator commit.

### Changed

**`start.sh` Hardening**
The boot script now runs under `set -euo pipefail` and emits CapRover-readable failure messages when something refuses to work. The format is "WHAT HAPPENED / WHAT THIS BREAKS / HOW TO FIX" per deployment shape. A pre-flight check tests data directory writability and names the running uid if the test fails. Key generation validates the persisted file is exactly 44 chars (32 random bytes base64-encoded with padding) before trusting it. An ephemeral-mount detector reads `/proc/mounts` and warns if `data/` is on tmpfs, overlay, overlay2, or aufs. The secret key persisted to that filesystem will regenerate on every restart, silently logging every user out.

**Connection-Class Failures Across Audio, Ollama, Pipelines**
Same treatment as the OpenAI and Ollama config endpoints. TTS (OpenAI, ElevenLabs, Azure) records each call's outcome into the registry. Pipelines filters surface failures into the registry without raising, because one bad filter shouldn't crash the whole filter chain. Every `requests.*` call in `pipelines.py` got a `timeout=10` (or `60` for the file upload site). Closes the CWE-400 bandit findings on the seven control-plane admin endpoints there.

### Security

**`record_success` Now Persists, Rate-Limited**
The Phase 2 EndpointHealth registry had a subtle bug. `record_success` updated the in-memory record but never called `_save_snapshot()`. After a container restart, a long-healthy endpoint resurrected as whatever its last failure state was. The fix rate-limits writes to one per 30 seconds via a single class-level timestamp the existing RLock serializes. The success path no longer hits disk on every healthy call, but the registry reflects current reality across restarts. Failure paths still flush synchronously and don't reset the success timer, so a failure burst can't starve the periodic flush.

**Diagnostics Response Carries No Secret Material**
The new `/api/v1/diagnostics/health` endpoint is built only from `endpoint_health.snapshot()`, which holds URLs but never key material. The secret-key check returns length, presence boolean, and filesystem type. Never the key value itself. A top-of-file invariant comment and a CI grep assertion enforce it. The POST `/api/v1/diagnostics/probe` endpoint rejects any URL not in the active config set, closing the SSRF surface that an admin-gated arbitrary-URL prober would otherwise expose.

**Pre-Commit Bandit Catches `requests` Without Timeout**
The bandit B113 hook caught seven `requests.*` calls in `pipelines.py` shipping with no timeout. A CWE-400 unbounded-wait vector. All seven now carry an explicit `timeout=10` or `timeout=60`. The hook runs on every commit going forward.

---

## [2.3.2] — 2026-05-29

### Added

**UpdateInfoToast Carries Auto-Update Guidance**
When the in-app update toast fires it now tells the user how to apply the update for their install path — `ai-ui update --tag X.Y.Z` for brew, a redeploy click for CapRover, `docker pull` + `docker run` for self-host. Translations land for the new strings across the existing locale set, so the toast speaks the user's language instead of falling back to English.

### Fixed

**OAuth Provider Config Takes Effect Without a Restart**
Saving an OAuth client_id / client_secret in the admin panel required a container restart before the change was honored. Two bugs cooperated. `SessionMiddleware` only mounted at boot when `OAUTH_PROVIDERS` was non-empty, so a provider added later via the UI hit the callback with no session middleware and a generic 500. And `PersistentConfig` treated blank stored values as set, so an empty DB row blocked the env-var fallback. `SessionMiddleware` is now unconditional — the cookie cost is invisible on installs that never enable OAuth — blank stored values fall back to env defaults, and `OAuthManager.reload()` rebuilds the authlib registry from the live `OAUTH_PROVIDERS` dict so admins can add or swap providers from the UI without bouncing the container.

**OAuth Merge and Signup Toggles Visible in Admin Panel**
The OAuth Settings form gated `Merge Accounts by Email` and `Enable New Sign Ups` behind a `compact && adminConfig` check that only the setup wizard satisfied. The admin panel rendered the same component without `compact={true}` and the toggles vanished. Operators rediscovered them by re-running the wizard. The gate is now `{#if adminConfig}` so both surfaces render the same controls.

### Changed

**`OAUTH_MERGE_ACCOUNTS_BY_EMAIL` Defaults to `True` on Fresh Installs**
The default flipped from `False` to `True`. Workshop deployments and self-host single-admins almost always want OAuth identities auto-linked to the matching local account — the old default left first-time OAuth sign-ins blocked with an opaque 403. Existing installs keep their saved value through `PersistentConfig`; only fresh installs see the new default. The per-provider link-mode work tracked in the OAuth UX & Identity Linking TODO will eventually deprecate this global toggle in favor of `silent_merge_by_email` / `verify_via_magic_link` / `disabled` per provider.

**`WEBUI_SECRET_KEY` Now Persists Across Container Recreates**
The auto-generated secret key moved from `.webui_secret_key` in the container's working directory to `data/.webui_secret_key` in the persistent data volume. Previously a fresh container generated a new secret key and invalidated every existing JWT — sessions silently logged out after every `docker rm` + `docker run`. The key now survives container recreates as long as the data volume sticks around. Operators who want to inject their own key can still pass `WEBUI_SECRET_KEY` via run-time env, and the Makefile's `it_run` / `dev_run` recipes now forward it as `-e WEBUI_SECRET_KEY=<value>` automatically when set.

**Cross-Platform Build Notifications**
The Makefile's build-complete notification used `afplay` (macOS-only) which exited non-zero on Linux and Windows and broke build chains there. A portable `NOTIFY_DONE` macro wraps `terminal-notifier` on macOS, `notify-send` on Linux, and falls back to a no-op elsewhere. The build no longer fails when the notifier is missing.

**Makefile DX Pass**
`COMMON_RUN_ARGS` is factored out of three `docker run` recipes so a flag change lands in one place instead of three. `LOCAL_PORT` is now its own variable. `SAGE_HOSTS` guards block the try.sage targets when the host file is misconfigured, replacing a silent no-op with a loud error. The `|| true` that swallowed lint failures is removed — lint now stops the build instead of marching on with a stale image. New `_pin_server_tag` helper rewrites `SERVER_TAG` in the canonical `distribution.env` via a `cat tmp > target` pattern that preserves the hardlink chain inode across all three sibling repos.

**Auto-Pin `SERVER_TAG` in `distribution.env` After GHCR Push**
`release_and_push_GHCR` and `hotfix_and_push_GHCR` now write the released `IMAGE_TAG` into the canonical `distribution.env` once the multi-arch image is confirmed on GHCR, via the inode-preserving `_pin_server_tag` helper. The pin propagates instantly to the homebrew-apps tap and the Sage.Education docs sibling repos through the hardlink chain. Operators no longer run a separate pin step after release — `distribution.env` can only describe a `SERVER_TAG` that exists on GHCR.

### Security

**`.dockerignore` Adopts the Hidden-Artifact Allowlist Pattern**
The build context now denies all dotfiles and dotfolders by default (`.*` wildcard) and explicitly re-includes only the artifacts the image actually needs. Mirrors the repo-wide allowlist already in `.gitignore` and the contributor rule in `CONVENTION.instructions.md`. Closes the silent-leak path where a new `.env.local`, `.secrets/`, or `.aws/` at the repo root could ride into the image without anyone noticing.

---

## [2.3.1] — 2026-05-18

### Added

**Shared `distribution.env` Contract Across Three Repos**
Sage.is AI-UI, the homebrew-apps tap, and the Sage.Education docs now read canonical distribution facts — image, server tag, volume name, install command, CLI version — from a single hardlinked `distribution.env`. Edit once, three repos see it. The first Jidoka (自働化) primitive: drift across the three repos is mechanically impossible instead of a memory tax. Each repo's Makefile runs `distribution_verify` as a release gate; `distribution_sync` re-establishes the hardlink chain on a fresh clone.

**Automated Wizard Smoke (`scripts/wizard-smoke.sh`)**
End-to-end tester drives the AI Engine setup wizard via API on a clean container — signup → install trigger → embedding model download → import smoke → file upload → add-to-knowledge-base. Replaces the manual browser dance. Wired into `make wizard_smoke`. The smoke also doubles as the harness for the 2.4 bundle work.

**Convention: `test@example.com` / `zaq12wsx` is the Sage.is Automated Smoke User**
Canonical fixture for `wizard-smoke`, Selenium, ZAP DAST proxy runs, and any future automated harness. Documented in `CONVENTION.instructions.md`. Production deployments never create this user.

### Fixed

**Try.sage `/llm-status` Honors `ENABLE_TRY_SAGE=false`**
The admin-only `/api/v1/sage/runtime/llm-status` endpoint returns 404 when the trial-mode flag is off. The router-level gate ran in the wrong dependency order — auth fired before the env check, so the route leaked through with a 403 instead of disappearing. Same fix applied to `/extend` and `/reset`. The gate now sits ahead of the auth dependency for every trial-mode admin handler. Documented as a contract in `CONVENTION.instructions.md`.

**Unregistered `/api/*` Paths Return JSON 404**
Curl-driven smoke tests see proper 404s for missing backend routes. The SvelteKit static catch-all was serving `index.html` for any unmatched path, including `/api/*`, which masked router-registration bugs and broke automated checks. The SPA fall-through skips `/api/*` and returns a JSON 404 instead. Frontend routing for non-api paths is unchanged.

**ML Wizard No Longer Shadows System bcrypt and Breaks Login** *(transitional fix)*
The ML wizard installs framework packages — `bcrypt`, `uvicorn`, `click`, `anyio`, `pydantic` — into the data volume as transitive dependencies of `sentence-transformers`. Until now those packages loaded ahead of the system versions, so a freshly installed `bcrypt 5.0.0` shadowed the system `bcrypt 4.3.0` and broke password verification. Three changes restore the correct precedence: the wizard appends ml_packages to `sys.path` instead of inserting at the front (`app/backend/sage_is_ai/routers/retrieval.py`); the container loads ml_packages via `sitecustomize.py` after `site-packages` instead of via `PYTHONPATH` ahead of it (`Dockerfile`, `app/backend/start.sh`); and the install itself moves off raw `pip` onto `uv` driven by a hashed lockfile so the resolver cannot deliver a self-inconsistent set at wizard time.

**ML Wizard Switches to `uv` + Hashed Lockfile** *(transitional fix)*
The wizard previously ran two `pip install --target` passes — one for `torch`, one for `requirements-ml.txt` — and pip's silent `--target` collision left a stale `torch 2.1.2` next to a fresh `transformers 4.57.6` and `numpy 2.4.5`. The combination threw on import (`AttributeError: torch.utils._pytree has no register_pytree_node` and a NumPy 1.x/2.x ABI break). The fix swaps `pip` for `uv` (pinned at base-image build) driven by a hashed `requirements-ml.lock` generated once at edit time. `uv`'s resolver refuses self-inconsistent closures, so the failure mode moves from user wizard runs back to dev-host commits, where it belongs. torch comes from the PyTorch CPU index — no `nvidia-*` wheel chain dragged along.

**Base Image Pins `tokenizers`, `huggingface-hub`, `numpy` Inside transformers' Range**
The system site-packages picks up `tokenizers`, `huggingface-hub`, and `numpy` transitively from `chromadb` and `langchain-community`. Since `sitecustomize.py` keeps system ahead of ml_packages on `sys.path` (protecting bcrypt and friends), the system versions are the ones `transformers 4.57.6` imports at runtime. Pinning them to `<=0.23.0`, `<1.0`, and `<2` keeps the import-time version checks satisfied. Removable once the 2.4 bundle owns the full ML stack.

**This fix is transitional.** The structural fix is a signed per-arch × per-accel tarball bundle published on GitHub Releases, pulled into the container at wizard-activation time and verified against SHA256s declared in `distribution.env`. That work ships in **2.4** under the kaizen (改善) banner — and reuses the same `requirements-ml.lock` as its build input. Until then, ml_packages remains a runtime install, just a well-behaved one.

### Security

**Bump `langchain` to 0.3.30** (CVE-2026-45134 — HIGH)
LangSmith SDK public prompt pull deserialized untrusted manifests without a trust boundary warning. Fixed upstream in 0.3.30.

**Bump `python-multipart` to 0.0.27** (CVE-2026-42561 — HIGH)
Streaming parser issue pre-0.0.27. Bumped past the affected range.

### Changed

**Makefile: `try_sage_stop` Dropped, `try_sage_reset` Cleans Up Inline**
The standalone `try_sage_stop` target ran `docker rm` against a hardcoded container name that didn't match the brew CLI's name. Removed. `try_sage_reset` drops any stale trial container itself before rebuilding. Brew users continue with `ai-ui stop`.

**Makefile Reads `distribution.env` Defaults**
`VOLUME_DATA` and `IMAGE_TAG` defaults come from `distribution.env` when present. Explicit `make VAR=value` overrides still win.

**CUDA Path Temporarily Off in the Wizard** *(deferred to 2.4)*
The `USE_CUDA_DOCKER=true` branch is removed from `retrieval.py` for 2.3.1. The wizard installs CPU-only torch from the locked manifest regardless of the env flag. CUDA returns in **2.4** as one cell of the per-arch × per-accel bundle matrix, where it can be tested as a first-class artifact rather than an env-flag escape hatch. Users running CUDA today should hold on `:2.3.0` or watch the 2.4 release notes for the bundle URL.

### Docs

**Env-Gate Dependency-Order Contract**
`CONVENTION.instructions.md` documents the FastAPI ordering rule: env-gate `Depends()` must precede auth `Depends()` so a disabled feature looks like 404, not 403. Right and wrong patterns shown side by side. Reference: the `/llm-status` fix above.

---

## [2.3.0] — 2026-05-01

### Added

**ChromaDB Embedding Engine**
A ChromaDB-backed embedding engine joins the retrieval options. Pick it from Admin > Settings > Documents. The ONNX bundle persists to `/app/backend/data` so restarts skip the re-download.

**Try.sage Welcome Page**
Trial sessions open on a dedicated landing page. The page introduces the workshop, points to the persona picker, and sets expectations for the 24-hour reset cycle.

### Changed

**Mermaid Diagrams Render Bigger in Chat**
Mind maps, flowcharts, and sequence diagrams open at a readable size by default. The chat passes a `40vh` minimum height through to the SVG viewport. Pan, zoom, reset, and download still work.

**Sage Strawberry Knows Mind Maps**
The try.sage onboarding agent now answers mind-map requests with a fenced mermaid `mindmap` block. Other diagram requests get the matching grammar — `flowchart`, `sequenceDiagram`, `stateDiagram`. The agent nudges trial users toward live workshops and the Sage.is team when they want to go deeper.

**Try.sage Trial Polish**
Persona tutorials end with a try.sage.is reference so participants know where they are. Persona descriptions and trial-mode UI settings tighten up. Tutorial flow and persona switcher behave better on first run. Trial tool-server registration is more reliable across resets.

**Conversation Map Labels**
Node labels in the conversation map strip raw markdown markup before rendering. Branch names read cleanly.

**File Upload Disabled Message**
"Model(s) do not support file upload" rewritten to "File upload turned off" across all locales. Shorter, plainer.

**OAuth Callback Handling**
Sign-in callbacks handle edge cases more gracefully. Affects Google and GitHub OAuth flows added in 2.1.0.

**SVG and Icon Handling**
Internal refactor of SVG and icon imports. Lays groundwork for the diagram-rendering changes above. No user-facing change on its own.

### Fixed

**Documentation Typos**
Corrected typos and improved descriptions across documentation files.

---

## [2.2.0] — 2026-04-29

### Added

**Persona Magic Links**
Magic links now carry a persona. An operator hands out one URL before a workshop. The link drops the participant into a pre-configured account with the right tutorial, system prompt, and tool servers already wired up. No signup. No configuration step. The link works.

**Embedded Tutorials**
Tutorials ship inside the persona. Astropi AI Tutor, Sage Startr Style, and Sage Strawberry each open with their own walkthrough on first load. The tutorial knows what tools the persona has and what the participant should try first.

**Persona Switcher**
Participants switch between personas mid-session without losing the link. Useful for facilitators demoing more than one workshop track from the same browser.

**Stable Persona URLs Across Resets**
Account resets wipe chats and files but leave the persona link intact. Operators print URLs ahead of time and reuse them across sessions. Link TTL is 7 days by default and configurable via `TRY_SAGE_PERSONA_LINK_TTL_DAYS`.

**Trial Tool Server Registration**
Personas register their own tool servers on activation. Each tutorial gets the tools it expects without admin intervention.

---

## [2.1.0] — 2026-03-28

### Added

**OAuth Admin UI (Beta)**
Admins configure Google and GitHub OAuth from the setup wizard or Admin > Settings > Auth. Each provider section expands to show setup instructions, a direct link to the provider's developer console, and the correct callback URL for the deployment. Credentials save to the database and activate immediately — no restart required.

**Email Magic Link Login (Beta)**
Existing users sign in by clicking a link sent to their email. No password needed. Admin enables it and configures SMTP in Admin > Settings > Auth. A "Sign in with Email Link" button appears on the login page alongside any OAuth buttons.

**"Forgetting your password(s)?" hint**
The login page shows a help message below the password field when no OAuth providers are configured. A tooltip suggests the admin enable Google, GitHub, or LDAP sign-in.

**Developer Onboarding**
Added DeveloperStep component and DevMissionReminderModal for onboarding developers. Enhanced WelcomeStep with Developer Mode setup instructions. Implemented reminders for developers who signed up for the mission but remain in production mode.

**DEV_MODE Environment Variable**
Added DEV_MODE environment variable to toggle development features.

### Changed

**Setup Wizard**
Authentication is now the first optional step. The welcome screen offers four checkboxes: Authentication (Beta), Model Connections, Users, and Features. Admins choose what to configure; unchecked steps are skipped.

**CompleteStep Component**
Updated to reflect model download status and added polling for downloads.

**CI/CD Workflow**
Enhanced with fresh DB smoke test and detailed release process instructions.

**Feature Checkbox Handling**
Streamlined checkbox input handling for community sharing, message rating, notes, spaces, and webhooks.

**Authentication UI**
Updated button styles and translation text in magic link section.

**Makefile**
Enhanced multi-architecture build process and added GHCR login target. Added newline echo in it_clean target for better output readability.

**Backend Scripts**
Refactored backend startup script and enhanced model management.

**Component Layouts**
Updated various components to improve layout and user experience.

### Fixed

**Slideshow Image Paths**
Updated image paths to use static assets directory.

**Changelog Release Dates**
Corrected release dates for versions 2.0.0 and 1.0.0.

**Environment Handling**
Set default package version to "0.0.0" if not found. Updated latest release version retrieval from GitHub API.

**Docker Environment**
Suppressed onnxruntime warnings in Docker environments.

**Code Cleanup**
Removed unused DEV_MODE toggle and related setup code from Dockerfile. Removed unused downloadLiteLLMConfig API endpoint. Simplified .dockerignore and .gitignore by removing unnecessary exclusions. Removed unused downloadLiteLLMConfig import from Database.

**Translations**
Updated translations to replace "wherever you are" with "with Sage.is AI-UI" across multiple languages.

---

## [2.0.0] — 2026-03

### Added

**Spaces**
Multi-user rooms where people and AI agents talk in real time. @mention an agent to pull it into the conversation. If the agent's last message ended with a question, it responds to follow-ups without another @mention. Threads, reactions, and typing indicators work the way team chat should. Thinking indicators rotate through short status phrases while agents reason, so no one stares at static dots for ninety seconds.

**Space Member Management**
Admins and facilitators add or remove users from a Space through the three-dot menu. Access control is per-space, stored in `access_control.read.user_ids`. The existing `updateSpaceById` API already accepts these payloads. No backend changes needed.

**Messaging Bridges**
Users send messages to the AI from [WhatsApp](https://waha.devlike.pro/) (WAHA), [Telegram](https://core.telegram.org/bots/api) (Bot API), [Signal](https://github.com/bbernhard/signal-cli-rest-api) (signal-cli-rest-api), or Email (IMAP/SMTP). No new account. No new app. No new login. The same model, reachable from wherever the person already is. Admins configure each bridge from the admin panel. Credentials stay on the server. New adapters require no frontend changes.

**PDF Ingestion Modes**
Three modes for how PDFs enter the knowledge base: fast text extraction, structured page parsing, and AI-assisted parsing. A scanned court filing warrants different handling than a plain-text report. The mode is configurable per-deployment and per-request.

**AI Document Parsing**
Documents that resist clean extraction — mixed-layout PDFs, scanned images embedded in pages — pass through a model for structured interpretation before indexing. Output format is configurable.

**Knowledge Base**
Multi-collection document storage with per-collection embedding configuration. Documents link to specific knowledge bases and chat skills. Models draw on the right context for the right task.

**Home Dashboard**
Recent and pinned conversations appear at first load. Pinned conversations persist across sessions.

**Sidebar Search**
Global conversation search lives in the sidebar. The cursor enters the search field on open. One keystroke to search.

**Collapsible Sidebar Folders**
Folder and date-group expansion state is user-controlled. Fold and unfold controls are visible without hovering.

**[Setup Wizard](https://sage.is/docs/admin/setup-wizard)**
First-run configuration walks through connection setup ([Ollama](https://ollama.com/), OpenAI-compatible endpoints) with live verification. Admins see whether their API key or local model server is reachable before finishing setup.

**Chat Sharing**
Users share conversations with other users or groups. Shared chats appear under "Shared with me" and "Shared by me" in the sidebar.

**[Magic Links](https://sage.is/docs/admin/magic-links)**
Passwordless authentication via one-time links. Admins configure allowed email domains. Useful where managing passwords creates more friction than it removes.

**Note Editor**
Persistent notes with title management. Notes live alongside chats in the sidebar.

**[Security Scanning](https://sage.is/docs/dev/security-scanning)**
Provider-agnostic CI/CD scanning via Makefile targets. `make scan` runs [gitleaks](https://github.com/gitleaks/gitleaks) (secrets), [semgrep](https://semgrep.dev/) (JS/TS/Svelte SAST), [bandit](https://bandit.readthedocs.io/) (Python SAST), and [trivy](https://trivy.dev/) (dependency vulnerabilities). `make install_dev` installs all tools via [Homebrew](https://brew.sh/). Pre-commit hooks catch issues before they reach the repo. Runs on Linux, macOS, and Windows (WSL). No GitHub Actions. No vendor lock-in.

**DB Upgrade Smoke Test**
`make test_db_upgrade` boots the app against an archived database snapshot to verify that [Peewee](http://docs.peewee-orm.com/) and [Alembic](https://alembic.sqlalchemy.org/) migrations apply cleanly. The original snapshot is never mutated.

### Changed

**Package Identity: `open_webui` to `sage_is_ai`**
The backend Python package is renamed. Every import path, log line, environment variable prefix, and deployment artifact carries the project's own name. A fork that has diverged this far in architecture and purpose should say so in its namespace.

**"Channel" to "Space"**
The UI, API routes, and socket events now say "Space" instead of "Channel." The database schema still uses the old column names. Migration planned for v2.1.0.

**Dependency Security Upgrades**
Updated [authlib](https://authlib.org/), unstructured, [nltk](https://www.nltk.org/), python-multipart, [PyJWT](https://pyjwt.readthedocs.io/), [pillow](https://pillow.readthedocs.io/), [black](https://black.readthedocs.io/), [aiohttp](https://docs.aiohttp.org/), [langchain-community](https://python.langchain.com/), and [jspdf](https://rawgit.com/MrRio/jsPDF/master/docs/index.html) to patch known CVEs at CRITICAL and HIGH severity.

**Agent Thinking Timeout**
Thinking indicator timeout extended from 30 seconds to 2 minutes. Slower models no longer have their status silently cleared before they finish responding.

### Fixed

**Rich Text Editor State**
The rich text editor clears correctly when the prompt is set to an empty string. Switching Spaces no longer leaves stale content in the input.

**Space Participant Loading**
Participant loading for @mention autocomplete fails gracefully with a console warning instead of breaking the Space.

---

## [1.1.1] — 2025

### Added

**Branding Configuration**
Self-hosted deployments configure name, colors, logo, and visual identity through the admin panel. No fork required. No custom build. The configuration persists in the database and survives container rebuilds.

**Static File Injection**
The `SKIP_STATIC_CLEANUP` environment variable preserves custom static assets (favicons, fonts, injected CSS) across container rebuilds. The `STATIC_SRC` Makefile variable maps host directories into the container at build time.

**Theme Configuration**
The theme layer exposes [CSS custom properties](https://developer.mozilla.org/en-US/docs/Web/CSS/Using_CSS_custom_properties) at the root level. Color, spacing, and typographic decisions propagate from a single configuration point. Change one token, see it everywhere.

### Changed

**[Startr.Style](https://startr.style/) Migration**
Hardcoded color values removed from components across the frontend. Components reference CSS custom properties instead of literal values. A self-hoster who sets a primary color once does not need to hunt through component files to find where it was hardcoded.

**Makefile: Image Names from Git Remote**
Docker image names derive from the git remote URL. Deployment scripts stay consistent across forks and organizations without manual editing. `make it_build` builds the right image for whichever repo it runs from.

### Fixed

**Auth Flow: Spurious 403 Errors**
The auth page no longer triggers 403 errors during session validation. The errors were noise — they appeared in logs without indicating a real failure.

---

## [1.0.0] — 2025-04

### Added

**Granular Voice Permissions**
Admins enable or disable speech-to-text, text-to-speech, and tool-call voice features separately for each user group. An institution that allows transcription but not synthesis controls those independently.

**VAD Toggle for Whisper STT**
Voice Activity Detection for the built-in [Whisper](https://github.com/openai/whisper) engine can be disabled per deployment. Useful where VAD filtering introduces unwanted silence trimming in structured audio.

**Copy Formatted Responses**
Users enable copy-with-formatting in Settings > Interface. AI responses paste into documents with Markdown structure intact — headers, lists, code blocks, links. Plain-text copy remains the default.

### Fixed

**LDAP Authentication**
Resolved an attribute parsing failure that prevented login when optional LDAP attributes were absent or formatted outside expected parameters.

**Image Generation in Temporary Chats**
Visual outputs generate correctly in temporary sessions. Chat mode no longer restricts which capabilities are available.

---

*[Sage.is AI](https://sage.is) is built by [Startr LLC](https://startr.com). Licensed under [AGPL-3](https://www.gnu.org/licenses/agpl-3.0.html). Source at [github.com/Sage-is/AI-UI](https://github.com/Sage-is/AI-UI).*
