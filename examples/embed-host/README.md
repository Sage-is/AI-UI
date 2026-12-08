# An example host for the Sage chat

`host.py` is a host in one file with no packages: one page, one note, one read tool (`get_note`), one tool that proposes a change (`propose_note_text`) and the four endpoints the [embed contract](../../docs/contracts/embed.md) asks for. Its sign-in is a stand-in with no password. Swap in your own; keep the rest.

1. On the AI-UI box's Sites page, add a site with the origin `http://localhost:8097`, a team agent, the `host` transcript mode, and the terms accepted. Keep the secret it shows once.
2. Put that secret in `SAGE_SITE_SECRET` in the environment, never on a command line or in a file you commit.
3. Run it:

```
SAGE_AIUI=http://localhost:8191 SAGE_SITE=example-host SAGE_AGENT=<agent id> python3 host.py
```

4. Open `http://localhost:8097/`, sign in, and open the chat. A proposed change shows as a card in the page. A real click on Apply changes the note once.

What it shows:

- The page signs its marker; the ticket endpoint refuses any other.
- Each endpoint refuses a request from another site, with no session or with no CSRF token.
- The MCP endpoint runs a read and answers a write with a card. The note comes from the page's marker, never from the model.
- Apply works once, for the person who asked.
- The loader comes from the box by version with its integrity value. A production host pastes the Sites page's snippet instead of trusting its first fetch.

Check it with [the conformance script](../../tools/embed-conformance/).
