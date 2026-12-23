#!/usr/bin/env python3
"""Index a 130,000-character file on a running box and prove the box stays up.

usage: scripts/index-load.py BASE_URL CONTAINER     (SAGE_TOKEN = an admin's token)

That size took sage.startr.cloud down twice (2026-10-24, 2026-12-21). A slow
embedder inside the container stands in for a weak CPU. The checks:
  1. /health answers within 2 s all the way through;
  2. a small file uploaded meanwhile finishes first;
  3. after a kill halfway, a retry embeds only what was not saved yet;
  4. adding the file to a knowledge base embeds nothing again;
  5. a file sent to a knowledge base answers at once and is listed later, the same
     text under another name is not embedded again, and the same file is refused.
scripts/wizard-smoke.sh runs it last, so `release_smoke` covers it on both arches.
It leaves the box pointing at the slow embedder: use a throwaway one.
"""
import json, os, subprocess, sys, threading, time, urllib.error, urllib.request, uuid

# Emulated, everything is several times slower: wizard-smoke.sh sets PLATFORM then.
SLACK = 4 if os.environ.get("PLATFORM") else 1
BASE, BOX = sys.argv[1].rstrip("/"), sys.argv[2]
TOKEN = os.environ["SAGE_TOKEN"]
MOCK = '''
import json, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
made = [0]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, body):
        body = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self): self.out(made[0])
    def do_POST(self):
        texts = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
        time.sleep(0.3 * len(texts)); made[0] += len(texts)
        self.out({"data": [{"index": i, "embedding": [float(len(t)), 1.0, 2.0]} for i, t in enumerate(texts)]})
ThreadingHTTPServer(("127.0.0.1", 9911), H).serve_forever()
'''


def call(method, path, body=None, raw=None, ctype="application/json", timeout=600):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": ctype, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]
    except Exception as e:  # the kill cuts this request, on purpose
        return None, f"{type(e).__name__}: {e}"


def upload(name, text, process=True, path=None):
    edge = uuid.uuid4().hex
    raw = (f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
           f"Content-Type: text/plain\r\n\r\n{text}\r\n--{edge}--\r\n").encode()
    return call("POST", path or f"/api/v1/files/?process={str(process).lower()}", raw=raw,
                ctype=f"multipart/form-data; boundary={edge}")


def docker(*args):
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout


def made():
    return int(docker("exec", BOX, "python3", "-c",
                      "import urllib.request as u; print(u.urlopen('http://127.0.0.1:9911').read().decode())"))


def need(ok, what):
    print(f"[index-load] {'ok' if ok else 'FAIL'}: {what}", flush=True)
    if not ok:
        sys.exit(1)


def until(test, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return
        time.sleep(0.5)
    need(False, f"{what} within {seconds}s")


def ready():
    """Start the slow embedder, point the box at it, switch the vector store on."""
    docker("exec", "-d", BOX, "python3", "-c", MOCK)
    until(lambda: call("GET", "/health", timeout=5)[0] == 200, 180 * SLACK, "the box answers")
    call("POST", "/api/v1/retrieval/models/download", {"components": []})
    until(lambda: (lambda r: isinstance(r, dict) and r.get("vector_db_ready"))(
        call("GET", "/api/v1/retrieval/models/status")[1]), 180 * SLACK, "the vector store is on")
    status, res = call("POST", "/api/v1/retrieval/embedding/update", {
        "embedding_engine": "openai", "embedding_model": "slow-mock", "embedding_batch_size": 1,
        "openai_config": {"url": "http://127.0.0.1:9911/v1", "key": "none"}})
    need(status == 200, f"the slow embedder is wired ({status} {'' if status == 200 else res})")


def index_in_background(file_id):
    out = {}

    def go():
        out["answer"] = call("POST", "/api/v1/retrieval/process/file", {"file_id": file_id})
        out["at"] = time.monotonic()

    thread = threading.Thread(target=go)
    thread.start()
    return thread, out


ready()
text = "\n".join(f"Ligne {n} : un long document qui ne parle de rien en particulier." for n in range(2000))[:130_000]
status, big = upload("long.txt", text, process=False)
need(status == 200, f"the long file is stored ({status} {'' if status == 200 else big})")

# 1 and 3: index, watch /health, kill halfway.
thread, out = index_in_background(big["id"])
slowest = 0.0
start = made()
while made() - start < 48 and thread.is_alive():
    began = time.monotonic()
    code = call("GET", "/health", timeout=10 * SLACK)[0]
    slowest = max(slowest, time.monotonic() - began if code == 200 else 99)
    time.sleep(0.2)
need(thread.is_alive(), f"the long file is still going ({out.get('answer', '')})")
need(slowest < 2 * SLACK, f"/health answered while indexing (slowest {slowest:.2f}s)")
docker("kill", BOX)
thread.join()
docker("start", BOX)
ready()

# 2: the retry, with a small file slipped in.
thread, out = index_in_background(big["id"])
until(lambda: made() > 0 or not thread.is_alive(), 60, "the retry starts")
status, small = upload("short.txt", "Un petit document.", process=True)
small_at = time.monotonic()
need(status == 200, f"a small file is indexed meanwhile ({status} {'' if status == 200 else small})")
thread.join()
need(out["answer"][0] == 200, f"the retry finishes ({out['answer'][0]} {'' if out['answer'][0] == 200 else out['answer'][1]})")
need(small_at < out["at"], "the small file finished first")
again = made() - 1
total = len(text) / 900
need(again < total - 30, f"the retry kept the saved chunks (embedded {again} of about {total:.0f})")

# 4: into a knowledge base.
kb = call("POST", "/api/v1/knowledge/create", {"name": "index-load", "description": "load gate", "data": {}, "access_control": None})[1]
before = made()
status, res = call("POST", f"/api/v1/knowledge/{kb['id']}/file/add", {"file_id": big["id"]})
need(status == 200, f"the file joins a knowledge base ({status} {'' if status == 200 else res})")
need(made() == before, f"and embeds nothing again ({made() - before} chunks)")
# 5: in the background.
def listed():
    return {f["meta"]["name"] for f in call("GET", f"/api/v1/knowledge/{kb['id']}")[1]["files"]}


into = f"/api/v1/knowledge/{kb['id']}/files"
text = "\n".join(f"Line {n} of a handout for the class." for n in range(300))
before, began = made(), time.monotonic()
status, res = upload("handout.txt", text, path=into)
took = time.monotonic() - began
need(status == 200 and took < 2 * SLACK, f"an upload answers at once ({status}, {took:.2f}s {'' if status == 200 else res})")
status, res = upload("handout-again.txt", text, path=into)
need(status == 409, f"the same file is refused while it is on its way ({status} {res})")
kb2 = call("POST", "/api/v1/knowledge/create", {"name": "index-load-2", "description": "load gate", "data": {}, "access_control": None})[1]
upload("handout-copy.txt", text, path=f"/api/v1/knowledge/{kb2['id']}/files")
until(lambda: "handout.txt" in listed() and call("GET", f"/api/v1/knowledge/{kb2['id']}")[1]["files"], 120 * SLACK, "both are listed")
once = -(-len(text) // 900) + 1
need(0 < made() - before <= once, f"one text for two people is embedded once ({made() - before} chunks, at most {once})")
print("[index-load] PASS", flush=True)
