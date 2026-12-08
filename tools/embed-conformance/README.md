# Embed conformance check

`check.py` checks a Sage chat host against [the embed contract](../../docs/contracts/embed.md). It needs Python 3.9 or later and no packages.

1. Add the host as a site on the AI-UI box's Sites page, and sign in to the host as a test person.
2. Copy that person's session cookie and CSRF token into `HOST_COOKIE` and `HOST_CSRF`. The script never prints them.
3. Run it with the signed-in page that carries the chat, the four endpoints and the box:

```
python3 check.py --page https://host.example/records/12/ \
  --ticket /chat/ticket --mcp /chat/mcp --apply /chat/apply --transcript /chat/transcript \
  --aiui https://box.example --read-tool get_record --read-args '{"id": 12}' \
  --write-tool propose_note --write-args '{"id": 12, "text": "Checked."}'
```

Each check prints PASS, FAIL or SKIP and one line why. Any FAIL exits 1, so the script can gate a host's CI.

- The write tool's cards are dismissed, never applied.
- `--sink` with `SINK_SECRET` checks the host's sink refuses unsigned and wrongly signed events. `--sink-write` sends one signed test event twice and files a test lead: use it on a test host only.
- The loader's hello and real-click rules hold for the stock loader. A host that changes the loader tests them in a browser.

[The example host](../../examples/embed-host/) passes every check.
