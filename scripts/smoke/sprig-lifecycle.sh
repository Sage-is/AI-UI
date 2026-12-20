#!/usr/bin/env bash
# Sprig™ lifecycle gate (Bonsai™ 8.I) — the rootstock boots without langchain/
# numpy/fpdf/fonts/pyodide/wasm/chromadb, every capability 503s cleanly with a
# graft pointer, then grafts back (most WITHOUT a restart). Includes the GGUF
# cultivar on a bare rootstock and a live onnx->gguf top-graft.
#
# Usage: scripts/smoke/sprig-lifecycle.sh [image]   (default sage-is/ai-ui:develop)
# Requires: the local sprig registry (`local-registry` on sage-network) seeded
# with the catalog artifacts. Runs a FRESH container; safe to re-run.
set -uo pipefail
IMG="${1:-sage-is/ai-ui:develop}"
NET="${SPRIG_SMOKE_NET:-sage-network}"; ROOT="${SPRIG_SMOKE_NAME:-sage-sprig-smoke}"; VOL="${ROOT}-data"  # never sage-wolfi: that instance is kept, and this gate deletes its volume
. "$(dirname "${BASH_SOURCE[0]}")/../lib/gate.sh"   # PASS/FAIL + ok/no/require
PORT="${SPRIG_SMOKE_PORT:-$(free_port)}"; BASE="http://localhost:${PORT}"
. "$(dirname "${BASH_SOURCE[0]}")/../lib/test-admin.env"   # the ONE fresh-boot admin
. "$(dirname "${BASH_SOURCE[0]}")/../lib/rootstock-net.sh" # netcurl: loopback calls, no curl in the image
. "$(dirname "${BASH_SOURCE[0]}")/../lib/mount-tmp.sh"
NETCURL_DIR="$(mount_tmp sprig-lifecycle)"
# The box and its volume weigh about 6 GB. Left up, they filled the Docker disk
# under the next gate (upgrade_gate, 2026-11-05). KEEP=1 keeps them to inspect.
cleanup(){
  rm -rf "$NETCURL_DIR"
  [ -n "${KEEP:-}" ] && { echo "KEEP=1: leaving $ROOT up at $BASE"; return; }
  docker rm -f "$ROOT" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT
X(){ docker exec "$ROOT" sh -lc "$1"; }

echo "== fresh 8.I.2 rootstock =="
docker rm -f "$ROOT" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true
docker run -d --name "$ROOT" --network "$NET" -p "$PORT:8080" -e SPRIG_REGISTRY=local-registry:5000 -e ENABLE_SIGNUP=True -e WEBUI_AUTH=True -v "$VOL:/app/backend/data" "$IMG" >/dev/null
for i in $(seq 1 120); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health" 2>/dev/null)" = "200" ] && break; sleep 2; done
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health")" = "200" ] && ok "BOOTS without langchain/numpy/fpdf/chromadb" || { no "boot failed"; docker logs --tail 40 "$ROOT"; exit 1; }

echo "== 1. absences =="
for m in langchain numpy fpdf tokenizers huggingface_hub chromadb; do
  X "python3 -c 'import $m' 2>&1 | grep -q ModuleNotFoundError" && ok "$m absent" || no "$m still present"
done
X 'python3 -c "import langchain_core, langsmith"' && ok "langchain_core + langsmith stay (interface layer)" || no "langchain_core missing!"
X 'test -d /app/static/fonts' >/dev/null 2>&1 && no "CJK fonts still shipped" || ok "fonts dir gone"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/pyodide/pyodide.js")" = "404" ] && ok "pyodide 404 pre-graft" || no "pyodide unexpectedly present"
WCT=$(curl -s -o /dev/null -w '%{content_type}' "$BASE/wasm/ort-wasm-simd-threaded.jsep.wasm")
echo "$WCT" | grep -q wasm && no "real wasm still shipped" || ok "wasm not shipped pre-graft (SPA fallback: $WCT)"

TOK=$(curl -s -X POST "$BASE/api/v1/auths/signup" -H 'Content-Type: application/json' -d "{\"name\":\"$TEST_ADMIN_NAME\",\"email\":\"$TEST_ADMIN_EMAIL\",\"password\":\"$TEST_ADMIN_PASSWORD\"}" | jq -r '.token // empty')
AUTH="Authorization: Bearer $TOK"; [ -n "$TOK" ] && ok "admin signup (PyJWT alive)" || { no "signup"; exit 1; }
# Re-sign-in and refresh the shared $TOK/$AUTH. The gate holds ONE session across
# a chain of grafts that each block up to 600s, so a JWT minted at signup can age
# out mid-run (seen 2026-07-19: section 2f's theme grafts 401'd with "session has
# expired" after the 2b/2d/2e pulls, cascading 5 failures). Any long section can
# hit this; G() self-heals below, and section 4 also re-auths explicitly.
reauth(){
  TOK=$(curl -s -X POST "$BASE/api/v1/auths/signin" -H 'Content-Type: application/json' -d "{\"email\":\"$TEST_ADMIN_EMAIL\",\"password\":\"$TEST_ADMIN_PASSWORD\"}" | jq -r '.token // empty')
  AUTH="Authorization: Bearer $TOK"
}
# 600s ceiling: by section 9 the rootstock runs several grafted server children
# while pulling the biggest artifacts (dev-svelte ~1.1GB) — 300s flaked under load.
# On an expired-token response, refresh $AUTH once and retry — the refreshed token
# is global, so the rest of the section rides the fresh session too. A busy
# database answers 503 "try again in a moment" since 2026-11-02; wait and retry,
# twice at most.
G(){
  local r wait
  r=$(curl -s --max-time 600 -X POST "$BASE/api/v1/retrieval/sprigs/graft" -H "$AUTH" -H 'Content-Type: application/json' -d "{\"name\":\"$1\",\"capability\":\"$2\"}")
  if printf '%s' "$r" | grep -qiE 'session has expired|token is invalid'; then
    reauth
    r=$(curl -s --max-time 600 -X POST "$BASE/api/v1/retrieval/sprigs/graft" -H "$AUTH" -H 'Content-Type: application/json' -d "{\"name\":\"$1\",\"capability\":\"$2\"}")
  fi
  for wait in 5 10; do
    printf '%s' "$r" | grep -qi 'database is busy' || break
    echo "  … $1: database busy; retrying in ${wait}s" >&2
    sleep "$wait"
    r=$(curl -s --max-time 600 -X POST "$BASE/api/v1/retrieval/sprigs/graft" -H "$AUTH" -H 'Content-Type: application/json' -d "{\"name\":\"$1\",\"capability\":\"$2\"}")
  done
  printf '%s' "$r"
}
# Authed GET that self-heals on an expired/invalid token, same as G(). Direct
# authed reads (e.g. the wizard status poll) are otherwise a false-error source:
# a stale token returns a 401 body that a bare `jq -e ... >/dev/null` misreads as
# the asserted-for value being absent. Returns the (possibly re-fetched) body.
QG(){
  local r wait
  r=$(curl -s -H "$AUTH" "$1")
  if printf '%s' "$r" | grep -qiE 'session has expired|token is invalid'; then
    reauth
    r=$(curl -s -H "$AUTH" "$1")
  fi
  for wait in 5 10; do
    printf '%s' "$r" | grep -qi 'database is busy' || break
    sleep "$wait"
    r=$(curl -s -H "$AUTH" "$1")
  done
  printf '%s' "$r"
}
PDF(){ curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/utils/pdf" -H "$AUTH" -H 'Content-Type: application/json' -d '{"title":"t","messages":[{"role":"user","content":"hello sprig"}]}'; }

echo "== 2. clean degradation pre-graft =="
E5=$(G multilingual-e5-large embedding)
echo "$E5" | grep -q "vector-chroma" && ok "e5 pre-check names vector-chroma" || no "e5 pre-check wrong: $(echo "$E5" | head -c 150)"
[ "$(PDF)" = "503" ] && ok "pdf export 503 pre-graft" || no "pdf export not 503: $(PDF)"
PT=$(curl -s -X POST "$BASE/api/v1/retrieval/process/text" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"d","content":"x","collection_name":"precol"}')
echo "$PT" | jq -e '.status==true' >/dev/null 2>&1 && no "RAG worked without vector?!" || ok "RAG unavailable pre-vector"

echo "== 2b. GGUF cultivar: embedding with ZERO python ML deps (bare rootstock!) =="
GG=$(G e5-large-gguf embedding)
echo "$GG" | jq -e '.status==true' >/dev/null 2>&1 && ok "e5-large-gguf grafts pre-vector (static llama-server)" || no "gguf graft: $(echo "$GG" | head -c 200)"
GURL=$(echo "$GG" | jq -r '.base_url // empty')
DIM=$(netcurl -s "${GURL}/embeddings" -H 'Content-Type: application/json' -d '{"input":["hello gguf sprig"]}' | jq '.data[0].embedding | length')
[ "$DIM" = "1024" ] && ok "1024-dim vector from the static binary (no python in child)" || no "gguf embed dim: $DIM"

echo "== 2d. reranker cultivar: /v1/rerank from the static llama-server (bare rootstock) =="
RR=$(G bge-reranker-v2-m3-gguf reranker)
echo "$RR" | jq -e '.status==true' >/dev/null 2>&1 && ok "reranker grafts pre-vector (zero python deps)" || no "reranker graft: $(echo "$RR" | head -c 200)"
RURL=$(echo "$RR" | jq -r '.base_url // empty')
RES=$(netcurl -s "${RURL}/rerank" -H 'Content-Type: application/json' -d '{"model":"reranker","query":"what is a panda?","documents":["the kernel reserves an ephemeral loopback port","The giant panda is a bear species endemic to China."],"top_n":2}')
RTOP=$(echo "$RES" | jq -r '.results | sort_by(-.relevance_score) | .[0].index' 2>/dev/null)
[ "$RTOP" = "1" ] && ok "rerank orders the panda doc first (relevance contract)" || no "rerank ordering: $(echo "$RES" | head -c 200)"
RCFG=$(curl -s "$BASE/api/v1/retrieval/config" -H "$AUTH")
echo "$RCFG" | jq -e '.RAG_RERANKING_ENGINE=="external" and (.RAG_EXTERNAL_RERANKER_URL|endswith("/rerank"))' >/dev/null 2>&1 \
  && ok "reranking config points at the sprig" || no "reranking config not pointed: $(echo "$RCFG" | jq -c '{RAG_RERANKING_ENGINE,RAG_EXTERNAL_RERANKER_URL}' 2>/dev/null | head -c 150)"
PRR=$(curl -s -X POST "$BASE/api/v1/retrieval/sprigs/prune" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"bge-reranker-v2-m3-gguf"}')
echo "$PRR" | jq -e '.reranking_reset==true' >/dev/null 2>&1 && ok "prune resets reranking dispatch" || no "prune reranking reset: $(echo "$PRR" | head -c 150)"
curl -s "$BASE/api/v1/retrieval/config" -H "$AUTH" | jq -e '.RAG_RERANKING_ENGINE==""' >/dev/null 2>&1 \
  && ok "reranking engine cleared post-prune" || no "stale reranking engine after prune"
G bge-reranker-v2-m3-gguf reranker | jq -e '.status==true' >/dev/null 2>&1 && ok "re-graft (revive) reranker" || no "reranker revive failed"

echo "== 2e. stt cultivar: whisper-server transcription (bare rootstock) =="
# Written into NETCURL_DIR, where netcurl's container reads it (/w/gate.wav).
python3 - "$NETCURL_DIR/gate.wav" <<'WAV' && ok "test wav generated" || no "wav generation failed"
import math, struct, sys, wave
w = wave.open(sys.argv[1], "w")
w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
w.writeframes(b"".join(struct.pack("<h", int(12000*math.sin(2*math.pi*440*t/16000))) for t in range(16000)))
w.close()
WAV
ST=$(G whisper-base-ggml stt)
echo "$ST" | jq -e '.status==true' >/dev/null 2>&1 && ok "whisper sprig grafts (static binary, zero python deps)" || no "stt graft: $(echo "$ST" | head -c 200)"
SURL=$(echo "$ST" | jq -r '.base_url // empty')
SDIRECT=$(netcurl -s "${SURL}/audio/transcriptions" -F file=@/w/gate.wav -F response_format=json)
echo "$SDIRECT" | jq -e 'has("text")' >/dev/null 2>&1 && ok "whisper-server answers with {text} (direct)" || no "direct transcription: $(echo "$SDIRECT" | head -c 150)"
# type= matters: the endpoint gates on content_type audio/* and curl would
# otherwise send application/octet-stream -> 400 before reaching the sprig.
SAPP=$(netcurl -s -o /dev/null -w '%{http_code}' -X POST http://localhost:8080/api/v1/audio/transcriptions -H "$AUTH" -F 'file=@/w/gate.wav;type=audio/wav')
[ "$SAPP" = "200" ] && ok "app /audio/transcriptions 200 through the grafted sprig" || no "app transcription: HTTP $SAPP"
# Poll (self-healing auth): the wizard status flips when stt dispatch points at
# the graft; give it a few tries so a propagation lag can't false-fail, and dump
# the real status object if it genuinely never flips.
WHOK=0; WS=""
for _ in $(seq 1 8); do
  WS=$(QG "$BASE/api/v1/retrieval/models/status")
  echo "$WS" | jq -e '.models.whisper=="ready" or .whisper=="ready"' >/dev/null 2>&1 && { WHOK=1; break; }
  sleep 1
done
[ "$WHOK" = 1 ] && ok "wizard whisper status ready (HF download skippable)" \
  || no "whisper status not ready post-graft: $(echo "$WS" | jq -c '.models // .' 2>/dev/null | head -c 200)"

echo "== 2f. theme cultivar: design tokens served at /themes/active.css =="
fetch_has "$BASE/themes/active.css" "no theme grafted" \
  && ok "active.css serves the empty default pre-graft" || no "default theme sheet wrong"
TB=$(G theme-workshop-bio theme)
echo "$TB" | jq -e '.delivered==true' >/dev/null 2>&1 && ok "bio theme grafts (deliver, no process)" || no "theme graft: $(echo "$TB" | head -c 200)"
fetch_has "$BASE/themes/active.css" "sprig-theme:workshop-bio" \
  && ok "active.css serves the bio tokens" || no "bio tokens not served"
G theme-workshop-math theme | jq -e '.delivered==true' >/dev/null 2>&1 \
  && ok "math theme grafts over bio" || no "math theme graft failed"
fetch_has "$BASE/themes/active.css" "sprig-theme:workshop-math" \
  && ok "last grafted theme wins the active pointer" || no "active theme did not swap"
PTM=$(curl -s -X POST "$BASE/api/v1/retrieval/sprigs/prune" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"theme-workshop-math"}')
echo "$PTM" | jq -e '.theme_reset==true' >/dev/null 2>&1 \
  && ok "pruning the active theme resets the pointer" || no "theme prune reset: $(echo "$PTM" | head -c 150)"
fetch_has "$BASE/themes/active.css" "no theme grafted" \
  && ok "default look restored post-prune" || no "stale theme after prune"
G theme-workshop-bio theme | jq -e '.delivered==true' >/dev/null 2>&1 \
  && ok "bio re-grafted for the restart check" || no "bio re-graft failed"

echo "== 3. vector-chroma v3 (numpy+tokenizers+hf, and the OpenTelemetry SDK + grpc) =="
VR=$(G vector-chroma vector)
echo "$VR" | jq -e '.delivered==true' >/dev/null 2>&1 && ok "vector-chroma v3 delivered" || no "vector delivery: $(echo "$VR" | head -c 200)"
docker restart "$ROOT" >/dev/null
for i in $(seq 1 120); do [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health" 2>/dev/null)" = "200" ] && break; sleep 2; done
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/health" 2>/dev/null)" = "200" ] \
  && ok "restarted healthy" || { no "did NOT come back healthy after restart"; docker logs --tail 30 "$ROOT"; }
# Reconcile re-points every server capability grafted before the restart
# (gguf embedding from 2b, reranker from 2d, stt from 2e) at FRESH ports.
RCFG2=$(curl -s "$BASE/api/v1/retrieval/config" -H "$AUTH")
echo "$RCFG2" | jq -e '.RAG_RERANKING_ENGINE=="external"' >/dev/null 2>&1 \
  && ok "reranker re-pointed by boot reconcile" || no "reranker config lost across restart"
ACFG2=$(curl -s "$BASE/api/v1/audio/config" -H "$AUTH")
echo "$ACFG2" | jq -e '.stt.ENGINE=="openai" and (.stt.OPENAI_API_BASE_URL|startswith("http://127.0.0.1"))' >/dev/null 2>&1 \
  && ok "stt re-pointed by boot reconcile" || no "stt config lost across restart: $(echo "$ACFG2" | jq -c '.stt' 2>/dev/null | head -c 150)"
fetch_has "$BASE/themes/active.css" "sprig-theme:workshop-bio" \
  && ok "active theme survives restart (volume css + persisted pointer)" || no "theme lost across restart"
X 'python3 -c "import chromadb, numpy, tokenizers, huggingface_hub"' && ok "chromadb + numpy + tokenizers + hf via overlay" || no "overlay imports failed"
X 'python3 -c "import grpc, opentelemetry.sdk, google.protobuf"' && ok "OpenTelemetry SDK + grpc + protobuf via the overlay (v3; the base has none)" || no "v3 overlay lacks the SDK/grpc chromadb imports"

echo "== 4. mock grafts; chunking blocked until rag-loaders =="
TOK=$(curl -s -X POST "$BASE/api/v1/auths/signin" -H 'Content-Type: application/json' -d "{\"email\":\"$TEST_ADMIN_EMAIL\",\"password\":\"$TEST_ADMIN_PASSWORD\"}" | jq -r .token)
AUTH="Authorization: Bearer $TOK"
G mock-embedding embedding | jq -e '.status==true' >/dev/null 2>&1 && ok "mock grafts (pure-python, no numpy)" || no "mock graft"
PT=$(curl -s -X POST "$BASE/api/v1/retrieval/process/text" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"d","content":"x","collection_name":"ragcol"}')
echo "$PT" | grep -q "rag-loaders" && ok "chunking 503s naming rag-loaders" || no "chunking error wrong: $(echo "$PT" | head -c 150)"

echo "== 5. rag-loaders graft — NO restart =="
G rag-loaders rag | jq -e '.delivered==true' >/dev/null 2>&1 && ok "rag-loaders delivered" || no "rag-loaders delivery"
PT=$(curl -s -X POST "$BASE/api/v1/retrieval/process/text" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"d","content":"the rootstock grafts its rag engines back","collection_name":"ragcol2"}')
echo "$PT" | jq -e '.status==true' >/dev/null 2>&1 && ok "chunk+embed+store works RESTART-FREE" || no "process/text: $(echo "$PT" | head -c 150)"
Q=$(curl -s -X POST "$BASE/api/v1/retrieval/query/collection" -H "$AUTH" -H 'Content-Type: application/json' -d '{"collection_names":["ragcol2"],"query":"what does the rootstock do","k":1}')
echo "$Q" | jq -e '(.distances|length)>0' >/dev/null 2>&1 && ok "query round-trip" || no "query failed"

echo "== 6. e5-large now grafts (runtime via vector-chroma v3) =="
E5G=$(G multilingual-e5-large embedding)
echo "$E5G" | jq -e '.status==true' >/dev/null 2>&1 && ok "e5-large grafts" || no "e5 graft failed: $(echo "$E5G" | head -c 200)"
PT=$(curl -s -X POST "$BASE/api/v1/retrieval/process/text" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"e","content":"onnx on the slim rootstock","collection_name":"e5col"}')
echo "$PT" | jq -e '.status==true' >/dev/null 2>&1 && ok "1024-dim embed through onnx server" || no "e5 embed failed: $(echo "$PT" | head -c 200)"

echo "== 6b. live top-graft swap: onnx -> gguf, same width, RAG keeps working =="
G e5-large-gguf embedding | jq -e '.status==true' >/dev/null 2>&1 && ok "top-graft onnx->gguf" || no "gguf top-graft failed"
PT=$(curl -s -X POST "$BASE/api/v1/retrieval/process/text" -H "$AUTH" -H 'Content-Type: application/json' -d '{"name":"g","content":"gguf serving the whole rag path now","collection_name":"e5col"}')
echo "$PT" | jq -e '.status==true' >/dev/null 2>&1 && ok "process/text through gguf cultivar (1024-dim, no reindex)" || no "gguf rag: $(echo "$PT" | head -c 150)"

echo "== 6c. minilm-onnx-inhoused: the chroma-onnx seed path (in-housed MiniLM) =="
# The ONLY catalog entry using artifact.py's chroma-onnx seed mode (extract ->
# _seed_chroma_cache -> DefaultEmbeddingFunction serves offline). NOT covered by
# 6/6b (those are model-dir seeds). (all-MiniLM-onnx, the old live-pull twin of
# this entry, was retired 2026-07-05 — the whole catalog is zero-egress now.)
MI=$(G minilm-onnx-inhoused embedding)
echo "$MI" | jq -e '.status==true' >/dev/null 2>&1 && ok "minilm-onnx-inhoused grafts (chroma-onnx seed)" || no "minilm graft: $(echo "$MI" | head -c 200)"
MURL=$(echo "$MI" | jq -r '.base_url // empty')
MDIM=$(netcurl -s "${MURL}/embeddings" -H 'Content-Type: application/json' -d '{"input":["in-housed minilm"]}' | jq '.data[0].embedding | length')
[ "$MDIM" = "384" ] && ok "384-dim vector from the seeded chroma cache (offline)" || no "minilm embed dim: $MDIM"
X 'cat /app/backend/data/sage-is/sprigs/state.json' 2>/dev/null | jq -e '.grafted | length > 0' >/dev/null 2>&1 && ok "state.json on the volume records grafts (restart durability)" || no "state.json missing/empty"

echo "== 7. export-document graft — NO restart, pdf renders =="
G export-document export | jq -e '.delivered==true' >/dev/null 2>&1 && ok "export-document delivered" || no "export delivery"
[ "$(PDF)" = "200" ] && ok "pdf export 200 RESTART-FREE (fpdf + CJK fonts live)" || no "pdf export still failing: $(PDF)"
X 'test -f /app/static/fonts/NotoSansSC-Regular.ttf' && ok "CJK fonts delivered to static" || no "fonts missing"

echo "== 8. code-pyodide + browser-ml graft — assets serve =="
G code-pyodide code | jq -e '.delivered==true' >/dev/null 2>&1 && ok "code-pyodide delivered" || no "pyodide delivery"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/pyodide/pyodide.js")" = "200" ] && ok "/pyodide/ serves post-graft" || no "pyodide 404 after graft"
G browser-ml browser-ml | jq -e '.delivered==true' >/dev/null 2>&1 && ok "browser-ml delivered" || no "browser-ml delivery"
WCT=$(curl -s -o /dev/null -w '%{http_code} %{content_type}' "$BASE/wasm/ort-wasm-simd-threaded.jsep.wasm")
echo "$WCT" | grep -q "200.*wasm" && ok "/wasm/ serves REAL wasm post-graft" || no "wasm wrong after graft: $WCT"

echo "== 9. binaries + dev toolchain still deliver =="
FF=$(G media-ffmpeg media); echo "$FF" | jq -e '.delivered==true' >/dev/null 2>&1 && ok "media-ffmpeg" || no "ffmpeg delivery: $(echo "$FF" | head -c 200)"
RC=$(G backup-rclone backup); echo "$RC" | jq -e '.delivered==true' >/dev/null 2>&1 && ok "backup-rclone" || no "rclone delivery: $(echo "$RC" | head -c 200)"
DS=$(G dev-svelte dev); echo "$DS" | jq -e '.delivered==true' >/dev/null 2>&1 && ok "dev-svelte" || no "dev-svelte delivery: $(echo "$DS" | head -c 200)"

echo "== 10. UI serves to a fresh admin =="
fetch_has "$BASE/" "[Hh][Tt][Mm][Ll]" && ok "/ serves SPA" || no "SPA broken"
# Assert the icons `app/src/app.html` DECLARES, not one somebody remembers.
#
# This asked for `favicon.svg` until 2026-08-09, and that file was deleted on
# 2026-08-02 — deliberately, because it was 203 kB of two 2036x2040 PNGs
# base64-embedded in an SVG wrapper, fetched to draw a 16-pixel tab icon. So the
# gate spent a week failing on the absence of something nobody wanted, which is
# the worst kind: it blocks every push while checking nothing true.
#
# So the list is derived, never typed: every `/static/icons/` path in app/src
# plus every icon the served `/manifest.json` lists. Adding an icon enrols it,
# deleting one retires it, and there is nothing to keep in step. HTML comments
# are stripped first, because app.html still names favicon.svg inside one. An
# empty list fails: a scan that finds nothing must not pass by checking nothing.
SRC="$(dirname "${BASH_SOURCE[0]}")/../../app/src"
ICONS=$( { find "$SRC" -type f \( -name '*.html' -o -name '*.svelte' -o -name '*.ts' -o -name '*.js' \) \
             -exec perl -0pe 's/<!--.*?-->//gs' {} +; curl -s "$BASE/manifest.json"; } \
         | grep -oE '/static/icons/[A-Za-z0-9._-]+' | sort -u)
[ -n "$ICONS" ] || no "icon scan found nothing in $SRC or /manifest.json"
for ICON in $ICONS; do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE$ICON")" = "200" ] \
    && ok "icon $ICON" || no "icon $ICON missing — app/src or /manifest.json names it"
done

echo ""
echo "================  8.I.2 RESULT: ${PASS} passed, ${FAIL} failed  ================"
echo "rootstock: 3.78GB -> 1.43 -> 1.12 -> $(docker images sage-is/ai-ui:develop --format '{{.Size}}')"
[ "$FAIL" -eq 0 ]
