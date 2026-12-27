import asyncio
import json
import logging
import mimetypes
import os
import sys
import time

# Suppress onnxruntime cpuid_info C-level stderr warning on virtualized CPUs
# (Docker Desktop on macOS reports "Unknown CPU vendor")
_devnull = os.open(os.devnull, os.O_WRONLY)
_saved_stderr = os.dup(2)
os.dup2(_devnull, 2)
os.close(_devnull)
try:
    import onnxruntime  # noqa: F401
except ImportError:
    pass
os.dup2(_saved_stderr, 2)
os.close(_saved_stderr)
del _devnull, _saved_stderr

from contextlib import asynccontextmanager
from urllib.parse import urlencode, parse_qs, urlparse
from pydantic import BaseModel
from sqlalchemy import text

import aiohttp
import anyio.to_thread
import requests


from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    status,
    BackgroundTasks,
)
from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html
from fastapi.openapi.utils import get_openapi

from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles

from starlette_compress import CompressMiddleware

from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response
from starlette.datastructures import Headers


from sage_is_ai.utils import logger
from sage_is_ai.utils.audit import AuditLevel, AuditLoggingMiddleware
from sage_is_ai.utils.logger import start_logger
from sage_is_ai.socket.main import (
    app as socket_app,
    periodic_usage_pool_cleanup,
    get_models_in_use,
    get_active_user_ids,
)
from sage_is_ai.routers import (
    audio,
    bridges,
    images,
    ollama,
    openai,
    retrieval,
    sprigs,
    pipelines,
    tasks,
    auths,
    spaces,
    chat_shares,
    chats,
    notes,
    folders,
    configs,
    diagnostics,
    groups,
    files,
    functions,
    magic_links,
    sage_dummy_tools,
    embed as embed_router,
    embed_sites,
    sage_runtime,
    tinker_node,
    memories,
    models,
    knowledge,
    prompts,
    evaluations,
    tools,
    users,
    utils,
)

from sage_is_ai.routers.retrieval import (
    get_embedding_function,
    get_reranking_function,
    get_ef,
    get_rf,
)

from sage_is_ai.internal.db import Session, engine

from sage_is_ai.models.functions import Functions
from sage_is_ai.models.models import Models
from sage_is_ai.models.users import Users
from sage_is_ai.models.chats import Chats

from sage_is_ai.config import (
    LICENSE_KEY,
    # Ollama
    ENABLE_OLLAMA_API,
    OLLAMA_BASE_URLS,
    OLLAMA_API_CONFIGS,
    # OpenAI
    ENABLE_OPENAI_API,
    OPENAI_API_BASE_URLS,
    OPENAI_API_KEYS,
    OPENAI_API_CONFIGS,
    PRIVACY_CONFIG,
    # Direct Connections
    ENABLE_DIRECT_CONNECTIONS,
    # Model list
    ENABLE_BASE_MODELS_CACHE,
    # Thread pool size for FastAPI/AnyIO
    THREAD_POOL_SIZE,
    # Tool Server Configs
    TOOL_SERVER_CONNECTIONS,
    # Code Execution
    ENABLE_CODE_EXECUTION,
    CODE_EXECUTION_ENGINE,
    CODE_EXECUTION_JUPYTER_URL,
    CODE_EXECUTION_JUPYTER_AUTH,
    CODE_EXECUTION_JUPYTER_AUTH_TOKEN,
    CODE_EXECUTION_JUPYTER_AUTH_PASSWORD,
    CODE_EXECUTION_JUPYTER_TIMEOUT,
    ENABLE_CODE_INTERPRETER,
    CODE_INTERPRETER_ENGINE,
    CODE_INTERPRETER_PROMPT_TEMPLATE,
    CODE_INTERPRETER_JUPYTER_URL,
    CODE_INTERPRETER_JUPYTER_AUTH,
    CODE_INTERPRETER_JUPYTER_AUTH_TOKEN,
    CODE_INTERPRETER_JUPYTER_AUTH_PASSWORD,
    CODE_INTERPRETER_JUPYTER_TIMEOUT,
    # Image
    AUTOMATIC1111_API_AUTH,
    AUTOMATIC1111_BASE_URL,
    AUTOMATIC1111_CFG_SCALE,
    AUTOMATIC1111_SAMPLER,
    AUTOMATIC1111_SCHEDULER,
    COMFYUI_BASE_URL,
    COMFYUI_API_KEY,
    COMFYUI_WORKFLOW,
    COMFYUI_WORKFLOW_NODES,
    ENABLE_IMAGE_GENERATION,
    ENABLE_IMAGE_PROMPT_GENERATION,
    IMAGE_GENERATION_ENGINE,
    IMAGE_GENERATION_MODEL,
    IMAGE_SIZE,
    IMAGE_STEPS,
    IMAGES_OPENAI_API_BASE_URL,
    IMAGES_OPENAI_API_KEY,
    IMAGES_GEMINI_API_BASE_URL,
    IMAGES_GEMINI_API_KEY,
    # Audio
    AUDIO_STT_ENGINE,
    AUDIO_STT_MODEL,
    AUDIO_STT_SUPPORTED_CONTENT_TYPES,
    AUDIO_STT_OPENAI_API_BASE_URL,
    AUDIO_STT_OPENAI_API_KEY,
    AUDIO_STT_AZURE_API_KEY,
    AUDIO_STT_AZURE_REGION,
    AUDIO_STT_AZURE_LOCALES,
    AUDIO_STT_AZURE_BASE_URL,
    AUDIO_STT_AZURE_MAX_SPEAKERS,
    AUDIO_TTS_API_KEY,
    AUDIO_TTS_ENGINE,
    AUDIO_TTS_MODEL,
    AUDIO_TTS_OPENAI_API_BASE_URL,
    AUDIO_TTS_OPENAI_API_KEY,
    AUDIO_TTS_SPLIT_ON,
    AUDIO_TTS_VOICE,
    AUDIO_TTS_AZURE_SPEECH_REGION,
    AUDIO_TTS_AZURE_SPEECH_BASE_URL,
    AUDIO_TTS_AZURE_SPEECH_OUTPUT_FORMAT,
    WHISPER_MODEL,
    WHISPER_VAD_FILTER,
    DEEPGRAM_API_KEY,
    RAG_TEMPLATE,
    RAG_FULL_CONTEXT,
    BYPASS_EMBEDDING_AND_RETRIEVAL,
    RAG_EMBEDDING_MODEL,
    RAG_RERANKING_ENGINE,
    RAG_RERANKING_MODEL,
    RAG_EXTERNAL_RERANKER_URL,
    RAG_EXTERNAL_RERANKER_API_KEY,
    SPRIG_ACTIVE_THEME,
    SPRIG_ACTIVE_UI,
    HOME_CALENDAR_ICS_URL,
    SPRIG_WIRES,
    SPRIG_UI_SCRIPTING_GRANT,
    RAG_EMBEDDING_ENGINE,
    RAG_EMBEDDING_BATCH_SIZE,
    RAG_TOP_K,
    RAG_TOP_K_RERANKER,
    RAG_RELEVANCE_THRESHOLD,
    RAG_HYBRID_BM25_WEIGHT,
    RAG_ALLOWED_FILE_EXTENSIONS,
    RAG_FILE_MAX_COUNT,
    RAG_FILE_MAX_SIZE,
    FILE_IMAGE_COMPRESSION_WIDTH,
    FILE_IMAGE_COMPRESSION_HEIGHT,
    RAG_OPENAI_API_BASE_URL,
    RAG_OPENAI_API_KEY,
    RAG_AZURE_OPENAI_BASE_URL,
    RAG_AZURE_OPENAI_API_KEY,
    RAG_AZURE_OPENAI_API_VERSION,
    RAG_OLLAMA_BASE_URL,
    RAG_OLLAMA_API_KEY,
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    CONTENT_EXTRACTION_ENGINE,
    DATALAB_MARKER_API_KEY,
    DATALAB_MARKER_LANGS,
    DATALAB_MARKER_SKIP_CACHE,
    DATALAB_MARKER_FORCE_OCR,
    DATALAB_MARKER_PAGINATE,
    DATALAB_MARKER_STRIP_EXISTING_OCR,
    DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION,
    DATALAB_MARKER_OUTPUT_FORMAT,
    DATALAB_MARKER_USE_LLM,
    EXTERNAL_DOCUMENT_LOADER_URL,
    EXTERNAL_DOCUMENT_LOADER_API_KEY,
    TIKA_SERVER_URL,
    DOCLING_SERVER_URL,
    DOCLING_OCR_ENGINE,
    DOCLING_OCR_LANG,
    DOCLING_DO_PICTURE_DESCRIPTION,
    DOCLING_PICTURE_DESCRIPTION_MODE,
    DOCLING_PICTURE_DESCRIPTION_LOCAL,
    DOCLING_PICTURE_DESCRIPTION_API,
    DOCUMENT_INTELLIGENCE_ENDPOINT,
    DOCUMENT_INTELLIGENCE_KEY,
    MISTRAL_OCR_API_KEY,
    AI_PARSE_ENABLED,
    AI_PARSE_DEFAULT_MODEL,
    AI_PARSE_DEFAULT_PROMPT,
    AI_PARSE_CHUNK_BEFORE_LLM,
    AI_PARSE_MAX_CHUNK_SIZE,
    RAG_TEXT_SPLITTER,
    TIKTOKEN_ENCODING_NAME,
    PDF_EXTRACT_IMAGES,
    YOUTUBE_LOADER_LANGUAGE,
    YOUTUBE_LOADER_PROXY_URL,
    GOOGLE_DRIVE_CLIENT_ID,
    GOOGLE_DRIVE_API_KEY,
    ONEDRIVE_CLIENT_ID,
    ONEDRIVE_SHAREPOINT_URL,
    ONEDRIVE_SHAREPOINT_TENANT_ID,
    ENABLE_RAG_HYBRID_SEARCH,
    ENABLE_WEB_LOADER_SSL_VERIFICATION,
    ENABLE_GOOGLE_DRIVE_INTEGRATION,
    ENABLE_ONEDRIVE_INTEGRATION,
    WEBUI_AUTH,
    WEBUI_NAME,
    WEBUI_BANNERS,
    WEBUI_BRANDING,
    WEBHOOK_URL,
    ADMIN_EMAIL,
    SHOW_ADMIN_DETAILS,
    JWT_EXPIRES_IN,
    ENABLE_SIGNUP,
    ENABLE_LOGIN_FORM,
    ENABLE_API_KEY,
    ENABLE_API_KEY_ENDPOINT_RESTRICTIONS,
    API_KEY_ALLOWED_ENDPOINTS,
    ENABLE_SPACES,
    ENABLE_NOTES,
    ENABLE_COMMUNITY_SHARING,
    COMMUNITY_HUB_URL,
    ENABLE_MESSAGE_RATING,
    ENABLE_USER_WEBHOOKS,
    ENABLE_EVALUATION_ARENA_MODELS,
    USER_PERMISSIONS,
    DEFAULT_USER_ROLE,
    PENDING_USER_OVERLAY_CONTENT,
    PENDING_USER_OVERLAY_TITLE,
    DEFAULT_PROMPT_SUGGESTIONS,
    DEFAULT_MODELS,
    MODEL_ORDER_LIST,
    DEFAULT_MODEL_SELECTOR_FILTER,
    EVALUATION_ARENA_MODELS,
    SIMPLE_REDIRECTS,
    # AI-UI(OAuth)
    ENABLE_OAUTH_ROLE_MANAGEMENT,
    OAUTH_ROLES_CLAIM,
    OAUTH_EMAIL_CLAIM,
    OAUTH_PICTURE_CLAIM,
    OAUTH_USERNAME_CLAIM,
    OAUTH_ALLOWED_ROLES,
    OAUTH_ADMIN_ROLES,
    # AI-UI(LDAP)
    ENABLE_LDAP,
    LDAP_SERVER_LABEL,
    LDAP_SERVER_HOST,
    LDAP_SERVER_PORT,
    LDAP_ATTRIBUTE_FOR_MAIL,
    LDAP_ATTRIBUTE_FOR_USERNAME,
    LDAP_SEARCH_FILTERS,
    LDAP_SEARCH_BASE,
    LDAP_APP_DN,
    LDAP_APP_PASSWORD,
    LDAP_USE_TLS,
    LDAP_CA_CERT_FILE,
    LDAP_VALIDATE_CERT,
    LDAP_CIPHERS,
    # LDAP Group Management
    ENABLE_LDAP_GROUP_MANAGEMENT,
    ENABLE_LDAP_GROUP_CREATION,
    LDAP_ATTRIBUTE_FOR_GROUPS,
    # Bridges
    ENABLE_BRIDGES,
    BRIDGE_DEFAULT_MODEL,
    BRIDGE_AUTO_CREATE_USERS,
    BRIDGE_DEFAULT_USER_ROLE,
    BRIDGE_RATE_LIMIT_PER_MINUTE,
    # try.sage trial mode (runtime-tunable; env-only secrets live in env.py)
    TRY_SAGE_RESET_INTERVAL_HOURS,
    TRY_SAGE_ADMIN_EXTEND_HOURS,
    TRY_SAGE_PERSONA_LINK_TTL_DAYS,
    TRY_SAGE_RESET_AT,
    TRY_SAGE_SESSIONS_INVALIDATED_AT,
    TRY_SAGE_TOOL_SERVER_URL,
    TRY_SAGE_DUMMY_TOOL_SERVER_URL,
    TRY_SAGE_PERSONA_SEED_ENABLED,
    TRY_SAGE_USER_SEAT_COUNT,
    TRY_SAGE_TUTORIAL_STEPS_JSON,
    TRY_SAGE_BANNER_TEXT,
    # Analytics shim (provider-agnostic; frontend decides which to load)
    ANALYTICS_MATOMO_URL,
    ANALYTICS_MATOMO_SITE_ID,
    ANALYTICS_GA_MEASUREMENT_ID,
    ANALYTICS_PLAUSIBLE_DOMAIN,
    ANALYTICS_PLAUSIBLE_SCRIPT_URL,
    # Misc
    CACHE_DIR,
    STATIC_DIR,
    FRONTEND_BUILD_DIR,
    CORS_ALLOW_CREDENTIALS,
    CORS_ALLOW_ORIGIN,
    DEFAULT_LOCALE,
    OAUTH_PROVIDERS,
    ENABLE_MAGIC_LINK_LOGIN,
    WEBUI_URL,
    RESPONSE_WATERMARK,
    # Admin
    ENABLE_ADMIN_CHAT_ACCESS,
    ENABLE_ADMIN_EXPORT,
    # Tasks
    TASK_MODEL,
    TASK_MODEL_EXTERNAL,
    ENABLE_TAGS_GENERATION,
    ENABLE_TITLE_GENERATION,
    ENABLE_FOLLOW_UP_GENERATION,
    ENABLE_RETRIEVAL_QUERY_GENERATION,
    ENABLE_AUTOCOMPLETE_GENERATION,
    TITLE_GENERATION_PROMPT_TEMPLATE,
    FOLLOW_UP_GENERATION_PROMPT_TEMPLATE,
    TAGS_GENERATION_PROMPT_TEMPLATE,
    IMAGE_PROMPT_GENERATION_PROMPT_TEMPLATE,
    TOOLS_FUNCTION_CALLING_PROMPT_TEMPLATE,
    QUERY_GENERATION_PROMPT_TEMPLATE,
    AUTOCOMPLETE_GENERATION_PROMPT_TEMPLATE,
    AUTOCOMPLETE_GENERATION_INPUT_MAX_LENGTH,
    AppConfig,
    reset_config,
)
from sage_is_ai.env import (
    AUDIT_EXCLUDED_PATHS,
    AUDIT_LOG_LEVEL,
    CHANGELOG,
    REDIS_URL,
    REDIS_KEY_PREFIX,
    REDIS_SENTINEL_HOSTS,
    REDIS_SENTINEL_PORT,
    GLOBAL_LOG_LEVEL,
    MAX_BODY_LOG_SIZE,
    SAFE_MODE,
    SRC_LOG_LEVELS,
    VERSION,
    INSTANCE_ID,
    WEBUI_BUILD_HASH,
    DEV_MODE,
    SAGE_RUNTIME,
    WEBUI_SECRET_KEY,
    WEBUI_SESSION_COOKIE_SAME_SITE,
    WEBUI_SESSION_COOKIE_SECURE,
    WEBUI_AUTH_TRUSTED_EMAIL_HEADER,
    WEBUI_AUTH_TRUSTED_NAME_HEADER,
    WEBUI_AUTH_SIGNOUT_REDIRECT_URL,
    ENABLE_COMPRESSION_MIDDLEWARE,
    ENABLE_WEBSOCKET_SUPPORT,
    BYPASS_MODEL_ACCESS_CONTROL,
    RESET_CONFIG_ON_START,
    ENABLE_VERSION_UPDATE_CHECK,
    ENABLE_SERVICE_WORKER,
    ENABLE_OTEL,
    EXTERNAL_PWA_MANIFEST_URL,
    AIOHTTP_CLIENT_SESSION_SSL,
    # try.sage trial-mode master switch and env-only secrets. Imported here
    # so the /api/config response can advertise enabled-state to the
    # frontend; URL/key are NEVER returned in any response.
    ENABLE_TRY_SAGE,
)


from sage_is_ai.utils.models import (
    get_all_models,
    get_all_base_models,
    check_model_access,
)
from sage_is_ai.utils.chat import (
    generate_chat_completion as chat_completion_handler,
    chat_completed as chat_completed_handler,
    chat_action as chat_action_handler,
)
from sage_is_ai.utils.embeddings import generate_embeddings
from sage_is_ai.utils.middleware import process_chat_payload, process_chat_response
from sage_is_ai.utils.access_control import has_access, is_restricted
from sage_is_ai.utils.chat_guards import refuse_foreign_chat
from sage_is_ai.utils.misc import get_available_models
from sage_is_ai.utils.task import resolve_task_model_id
from sage_is_ai.privacy import insist
from sage_is_ai.utils import embed as embed_contract, gone_models
from sage_is_ai.env import ENABLE_EMBED

from sage_is_ai.utils.auth import (
    get_license_data,
    get_http_authorization_cred,
    decode_token,
    get_admin_user,
    get_verified_user,
    is_live_session,
)
from sage_is_ai.utils.plugin import install_tool_and_function_dependencies
from sage_is_ai.utils.oauth import OAuthManager
from sage_is_ai.utils.security_headers import SecurityHeadersMiddleware
from sage_is_ai.utils.redis import get_redis_connection

from sage_is_ai.tasks import (
    redis_task_command_listener,
    list_task_ids_by_item_id,
    stop_task,
    list_tasks,
)  # Import from tasks.py

from sage_is_ai.utils.redis import get_sentinels_from_env


if SAFE_MODE:
    print("SAFE MODE ENABLED")
    Functions.deactivate_all_functions()

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)
log.setLevel(SRC_LOG_LEVELS["MAIN"])


class SPAStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except (HTTPException, StarletteHTTPException) as ex:
            if ex.status_code == 404:
                if path.endswith(".js"):
                    # Return 404 for javascript files
                    raise ex
                if path == "api" or path.startswith("api/"):
                    # Never serve the SPA index for unmatched backend paths.
                    # An unregistered /api/* route must look like a 404, not
                    # like a 200 HTML page — otherwise smoke tests pass on
                    # routes that don't exist and router-registration bugs
                    # hide behind the SPA shell.
                    return JSONResponse(
                        status_code=404,
                        content={"detail": "Not Found"},
                    )
                return await super().get_response("index.html", scope)
            else:
                raise ex
        # Assets under _app/immutable/ are content-hashed by SvelteKit — a new
        # deploy changes the filename — so they are safe to cache forever. This
        # ends the per-asset revalidation round-trips that inflate repeat-visit
        # load. The SPA shell (index.html) is intentionally NOT cached here.
        if path.startswith("_app/immutable/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


import os as _banner_os

_port = _banner_os.environ.get("PORT", "8080")
print(
    rf"""

MP"'"'"'`MM                               oo               d8' MMP'"'"'"'MM M""M
M  mmmmm..M                                               d8'  M' .mmmm  MM M  M
M.      `YM .d8888b. .d8888b. .d8888b.    dP .d8888b.    d8'   M         `M M  M
MMMMMMM.  M 88'  `88 88'  `88 88ooood8    88 Y8ooooo.   d8'    M  MMMMM  MM M  M
M. .MMM'  M 88.  .88 88.  .88 88.  ... dP 88       88  d8'     M  MMMMM  MM M  M
Mb.     .dM `88888P8 `8888P88 `88888P' 88 dP `88888P' 88       M  MMMMM  MM M  M
MMMMMMMMMMM               .88                                  MMMMMMMMMMMM MMMM
                      d8888P

v{VERSION} - building the Open Source AI user interface.
{f"Commit: {WEBUI_BUILD_HASH}" if WEBUI_BUILD_HASH != "dev-build" else ""}
Open in your browser:  http://localhost:{_port}
{"Vite HMR:            http://localhost:5173" if DEV_MODE else ""}
Source:                https://github.com/Sage-is/AI-UI

> The best way to predict the future is to build it.
> Your models are local. Your data is yours. No cloud required.
> Teach it everything. It forgets nothing.
> Built by humans who think AI should work for everyone.
> Welcome aboard. Let's make something worth shipping.

""",
    flush=True,
)


async def periodic_temporary_account_cleanup():
    """Periodically deactivate expired temporary accounts (runs every 5 minutes)."""
    from sage_is_ai.models.users import Users

    while True:
        try:
            await asyncio.sleep(300)  # 5 minutes
            expired_users = Users.get_expired_temporary_users()
            for u in expired_users:
                # Deactivate by setting role to "pending" so they can't log in
                Users.update_user_role_by_id(u.id, "pending")
                log.info(f"Deactivated expired temporary account: {u.id} ({u.email})")
        except Exception as e:
            log.error(f"Error in temporary account cleanup: {e}")


async def periodic_try_sage_reset(app):
    """Sleep-loop that fires the trial reset when the deadline passes.

    Wakes every 5 minutes. The actual wipe only runs when
    TRY_SAGE_RESET_AT <= now, so 99% of ticks are a cheap dict read.
    The 5-minute cadence is a deliberate trade: it bounds the
    worst-case drift on the deadline at ~5 minutes (fine for a 24h
    workshop window) while staying well inside the Anthropic prompt
    cache window for any tooling that observes this loop's logs.
    Polling more often would burn cache hits for no behavioural gain.

    Loops forever; lifespan teardown cancels the task.
    """
    # Deferred imports — match periodic_temporary_account_cleanup's
    # pattern, avoid lifespan-time circulars, and keep the cold path
    # off the import graph for non-trial deployments.
    from datetime import datetime, timedelta, timezone

    from sage_is_ai.utils.try_sage_seed import reset_persona_state
    from sage_is_ai.utils.try_sage_tool_servers import (
        register_try_sage_tool_servers,
    )
    from sage_is_ai.utils.try_sage_hidden_connections import (
        register_hidden_connections,
    )

    POLL_SECONDS = 300  # 5 minutes — see docstring.

    while True:
        try:
            await asyncio.sleep(POLL_SECONDS)
            cfg = app.state.config
            raw = cfg.TRY_SAGE_RESET_AT
            if not raw:
                # Lifespan startup or /status will initialise it.
                continue

            try:
                deadline = datetime.fromisoformat(raw)
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=timezone.utc)
            except ValueError:
                log.warning("try_sage.reset.skip reason=parse_error raw=%r", raw)
                continue

            now = datetime.now(timezone.utc)
            if now < deadline:
                continue

            # Deadline passed — run the reset. The order matches the
            # lifespan startup order: tool servers re-registered first
            # (idempotent against config drift in long-running pods),
            # hidden connection re-registered next (memory-only, so a
            # warm-reloaded pod refreshes its in-process state if env
            # vars were rotated since boot), then persona state wiped.
            # Doing the wipe last means the registries are healthy
            # before any new persona-issued chat hits inference.
            await register_try_sage_tool_servers(app)
            register_hidden_connections(app)
            await reset_persona_state(app)

            new_deadline = now + timedelta(hours=cfg.TRY_SAGE_RESET_INTERVAL_HOURS)
            cfg.TRY_SAGE_RESET_AT = new_deadline.isoformat()
            log.info(
                "try_sage.reset.complete next_reset=%s",
                new_deadline.isoformat(),
            )
        except Exception:
            # Per-iteration error containment — match the existing
            # cleanup task's pattern. A single bad reset must never
            # kill the loop; the next tick retries cleanly.
            log.exception("try_sage.reset.error")


def internal_request(app: FastAPI) -> Request:
    """A request nobody sent, for what the box does by itself. It names no person."""
    return Request(
        {
            "type": "http",
            "asgi.version": "3.0",
            "asgi.spec_version": "2.0",
            "method": "GET",
            "path": "/internal",
            "query_string": b"",
            "headers": Headers({}).raw,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 80),
            "scheme": "http",
            "app": app,
        }
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.instance_id = INSTANCE_ID
    start_logger()

    # Rootstock F0: log where the event loop stalls (file:line, never values).
    # RS_LAG_WATCH=off disables it; see utils/loop_watch.py.
    from sage_is_ai.env import DATA_DIR
    from sage_is_ai.utils.loop_watch import start_loop_watch

    loop_watch = start_loop_watch(asyncio.get_running_loop(), data_dir=DATA_DIR)

    if RESET_CONFIG_ON_START:
        reset_config()

    if LICENSE_KEY:
        get_license_data(app, LICENSE_KEY)

    # This should be blocking (sync) so functions are not deactivated on first /get_models calls
    # when the first user lands on the / route.
    log.info("Installing external dependencies of functions and tools...")
    install_tool_and_function_dependencies()

    app.state.redis = get_redis_connection(
        redis_url=REDIS_URL,
        redis_sentinels=get_sentinels_from_env(
            REDIS_SENTINEL_HOSTS, REDIS_SENTINEL_PORT
        ),
        async_mode=True,
    )

    if app.state.redis is not None:
        app.state.redis_task_command_listener = asyncio.create_task(
            redis_task_command_listener(app)
        )

    # Migrate service prefixes from open-webui -> sage-is-ai (idempotent)
    from sage_is_ai.utils.prefix_migration import run_prefix_migrations

    await run_prefix_migrations(app)

    if THREAD_POOL_SIZE and THREAD_POOL_SIZE > 0:
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = THREAD_POOL_SIZE

    # try.sage trial mode bootstrap. Order matters:
    #   1. Tool servers (markdown-search + dummy-tools) — idempotent,
    #      deduped by URL across reboots and resets.
    #   2. Hidden inference connection — memory-only, never persisted.
    #      The connection lives on app.state.try_sage_hidden_connections,
    #      separate from app.state.config.OPENAI_API_BASE_URLS, so admin
    #      endpoints structurally cannot leak the URL or key.
    #   3. Persona seed + agents + KBs + magic-link cache. Safe to skip
    #      when ENABLE_TRY_SAGE is False; the helper short-circuits.
    #      The seed gracefully no-ops on KBs when the vector backend is
    #      missing — the next step picks up the slack in the background.
    #   4. Vector backend auto-install (fire-and-forget). chromadb is
    #      intentionally absent from `requirements.txt` (the marketed
    #      app expects an admin to run the AI Engine wizard); for trial
    #      mode that's wrong, since the seed needs a working vector
    #      store to ingest KB markdown. We launch the install in a
    #      background task so lifespan returns immediately; once the
    #      install finishes, the helper itself re-runs `seed_try_sage`
    #      so KBs ingest without operator action. Safe no-op when
    #      chromadb is already importable (subsequent boots find the
    #      install on PYTHONPATH via `start.sh`).
    from sage_is_ai.utils.try_sage_tool_servers import register_try_sage_tool_servers
    from sage_is_ai.utils.try_sage_hidden_connections import register_hidden_connections
    from sage_is_ai.utils.try_sage_seed import seed_try_sage

    await register_try_sage_tool_servers(app)
    register_hidden_connections(app)
    await seed_try_sage(app)
    # NOTE: ensure_try_sage_vector_backend now fires AFTER the SprigSupervisor
    # is up (below) — its bootstrap is Sprig™-first and needs the supervisor.

    # Phase 2c — seed the EndpointHealth registry with every configured
    # external URL before the first user request arrives. Fire-and-forget
    # so uvicorn doesn't wait on slow DNS at boot. Failures are diagnostic,
    # never fatal — the registry captures them for /admin/diagnostics.
    from sage_is_ai.diagnostics import run_boot_probes

    asyncio.create_task(run_boot_probes(app))

    asyncio.create_task(periodic_usage_pool_cleanup())
    asyncio.create_task(periodic_temporary_account_cleanup())
    # Trial-mode reset loop. Spawned only when try mode is on so
    # non-trial deployments don't carry an idle 5-minute-tick task.
    if ENABLE_TRY_SAGE:
        asyncio.create_task(periodic_try_sage_reset(app))

    if app.state.config.ENABLE_BASE_MODELS_CACHE:
        await get_all_models(internal_request(app), None)

    # Agents whose model is gone. Its first look waits until the box is up.
    app.state.gone_models_watch = asyncio.create_task(
        gone_models.keep_watch(internal_request(app))
    )

    # Initialize Bridge Manager
    if app.state.config.ENABLE_BRIDGES:
        from sage_is_ai.bridges.manager import BridgeManager

        app.state.bridge_manager = BridgeManager(app)
        await app.state.bridge_manager.start()
    else:
        app.state.bridge_manager = None

    # Initialize Sprig™ Supervisor — grafts capabilities at runtime as loopback
    # child processes / overlays; start() reconciles durable grafts from the
    # volume-resident state.json.
    from sage_is_ai.sprigs.supervisor import SprigSupervisor

    app.state.sprig_supervisor = SprigSupervisor(app)
    await app.state.sprig_supervisor.start()

    # try.sage vector backend — AFTER the supervisor so the Sprig™-first
    # chromadb bootstrap (vector-chroma: volume tar → registry → pip fallback)
    # can graft. Background task: lifespan returns immediately; on success the
    # helper re-runs seed_try_sage so trial KBs ingest without operator action.
    if ENABLE_TRY_SAGE:
        from sage_is_ai.utils.try_sage_engine_install import (
            ensure_try_sage_vector_backend,
        )

        asyncio.create_task(ensure_try_sage_vector_backend(app))

    yield

    app.state.gone_models_watch.cancel()

    if loop_watch:
        loop_watch.stop()

    # Shutdown Bridge Manager
    if getattr(app.state, "bridge_manager", None):
        await app.state.bridge_manager.shutdown()

    # Shutdown Sprig™ Supervisor — SIGTERM (then SIGKILL) grafted child processes
    if getattr(app.state, "sprig_supervisor", None):
        await app.state.sprig_supervisor.shutdown()

    if hasattr(app.state, "redis_task_command_listener"):
        app.state.redis_task_command_listener.cancel()


app = FastAPI(
    title="Sage.is AI",
    docs_url=None,  # Served via explicit routes below to avoid SPA mount conflict
    openapi_url=None,  # Served via explicit routes below
    redoc_url=None,  # Served via explicit routes below
    lifespan=lifespan,
    # FastAPI 0.132 began rejecting JSON bodies sent without a JSON
    # Content-Type. Kept off in 3.2.1 (2026-10-14) so API clients that worked
    # on 3.2.0 keep working; turning it on is its own decision.
    strict_content_type=False,
)

oauth_manager = OAuthManager(app)
app.state.oauth_manager = oauth_manager

app.state.instance_id = None
app.state.config = AppConfig(
    redis_url=REDIS_URL,
    redis_sentinels=get_sentinels_from_env(REDIS_SENTINEL_HOSTS, REDIS_SENTINEL_PORT),
    redis_key_prefix=REDIS_KEY_PREFIX,
)
app.state.redis = None

app.state.WEBUI_NAME = WEBUI_NAME
app.state.LICENSE_METADATA = None


########################################
#
# OPENTELEMETRY
#
########################################

if ENABLE_OTEL:
    # Since 3.2.1 the base image carries only the OpenTelemetry API. The SDK and
    # gRPC exporter arrive with the vector-chroma Sprig (chromadb imports them);
    # the HTTP exporter and the instrumentors ship nowhere. Tracing needs them
    # delivered first; without them the app boots untraced instead of dying.
    try:
        from sage_is_ai.utils.telemetry.setup import setup as setup_opentelemetry
    except ImportError as e:
        log.warning(
            f"ENABLE_OTEL is set but an OpenTelemetry package is missing ({e}). "
            "Running without tracing. Install opentelemetry-exporter-otlp and the "
            "opentelemetry-instrumentation-* packages at 1.45.1 / 0.66b1."
        )
    else:
        setup_opentelemetry(app=app, db_engine=engine)


########################################
#
# OLLAMA
#
########################################


app.state.config.ENABLE_OLLAMA_API = ENABLE_OLLAMA_API
app.state.config.OLLAMA_BASE_URLS = OLLAMA_BASE_URLS
app.state.config.OLLAMA_API_CONFIGS = OLLAMA_API_CONFIGS

app.state.OLLAMA_MODELS = {}

########################################
#
# OPENAI
#
########################################

app.state.config.ENABLE_OPENAI_API = ENABLE_OPENAI_API
app.state.config.OPENAI_API_BASE_URLS = OPENAI_API_BASE_URLS
app.state.config.OPENAI_API_KEYS = OPENAI_API_KEYS
app.state.config.OPENAI_API_CONFIGS = OPENAI_API_CONFIGS
app.state.config.PRIVACY_CONFIG = PRIVACY_CONFIG

app.state.OPENAI_MODELS = {}

########################################
#
# TOOL SERVERS
#
########################################

app.state.config.TOOL_SERVER_CONNECTIONS = TOOL_SERVER_CONNECTIONS
app.state.TOOL_SERVERS = []

########################################
#
# DIRECT CONNECTIONS
#
########################################

app.state.config.ENABLE_DIRECT_CONNECTIONS = ENABLE_DIRECT_CONNECTIONS

########################################
#
# MODELS
#
########################################

app.state.config.ENABLE_BASE_MODELS_CACHE = ENABLE_BASE_MODELS_CACHE
# None = never fetched. [] = fetched, and every provider offered nothing. The two
# are not the same, and conflating them made the cache unable to hold the only
# result worth holding. See get_all_models() in utils/models.py.
app.state.BASE_MODELS = None

########################################
#
# WEBUI
#
########################################

app.state.config.WEBUI_URL = WEBUI_URL
app.state.config.ENABLE_SIGNUP = ENABLE_SIGNUP
app.state.config.ENABLE_LOGIN_FORM = ENABLE_LOGIN_FORM

app.state.config.ENABLE_API_KEY = ENABLE_API_KEY
app.state.config.ENABLE_API_KEY_ENDPOINT_RESTRICTIONS = (
    ENABLE_API_KEY_ENDPOINT_RESTRICTIONS
)
app.state.config.API_KEY_ALLOWED_ENDPOINTS = API_KEY_ALLOWED_ENDPOINTS

app.state.config.JWT_EXPIRES_IN = JWT_EXPIRES_IN

app.state.config.SHOW_ADMIN_DETAILS = SHOW_ADMIN_DETAILS
app.state.config.ADMIN_EMAIL = ADMIN_EMAIL


app.state.config.DEFAULT_MODELS = DEFAULT_MODELS
app.state.config.DEFAULT_PROMPT_SUGGESTIONS = DEFAULT_PROMPT_SUGGESTIONS
app.state.config.DEFAULT_USER_ROLE = DEFAULT_USER_ROLE
app.state.config.SIMPLE_REDIRECTS = SIMPLE_REDIRECTS

########################################
#
# Cloud Storage Integrations
#
########################################

app.state.config.ENABLE_GOOGLE_DRIVE_INTEGRATION = ENABLE_GOOGLE_DRIVE_INTEGRATION
app.state.config.GOOGLE_DRIVE_CLIENT_ID = GOOGLE_DRIVE_CLIENT_ID
app.state.config.GOOGLE_DRIVE_API_KEY = GOOGLE_DRIVE_API_KEY

app.state.config.ENABLE_ONEDRIVE_INTEGRATION = ENABLE_ONEDRIVE_INTEGRATION
app.state.config.ONEDRIVE_CLIENT_ID = ONEDRIVE_CLIENT_ID
app.state.config.ONEDRIVE_SHAREPOINT_URL = ONEDRIVE_SHAREPOINT_URL
app.state.config.ONEDRIVE_SHAREPOINT_TENANT_ID = ONEDRIVE_SHAREPOINT_TENANT_ID

app.state.config.PENDING_USER_OVERLAY_CONTENT = PENDING_USER_OVERLAY_CONTENT
app.state.config.PENDING_USER_OVERLAY_TITLE = PENDING_USER_OVERLAY_TITLE

app.state.config.RESPONSE_WATERMARK = RESPONSE_WATERMARK

app.state.config.USER_PERMISSIONS = USER_PERMISSIONS
app.state.config.WEBHOOK_URL = WEBHOOK_URL
app.state.config.BANNERS = WEBUI_BANNERS
app.state.config.BRANDING = WEBUI_BRANDING
app.state.config.MODEL_ORDER_LIST = MODEL_ORDER_LIST
app.state.config.DEFAULT_MODEL_SELECTOR_FILTER = DEFAULT_MODEL_SELECTOR_FILTER


app.state.config.ENABLE_SPACES = ENABLE_SPACES
app.state.config.ENABLE_NOTES = ENABLE_NOTES

# Bridges
app.state.config.ENABLE_BRIDGES = ENABLE_BRIDGES
app.state.config.BRIDGE_DEFAULT_MODEL = BRIDGE_DEFAULT_MODEL
app.state.config.BRIDGE_AUTO_CREATE_USERS = BRIDGE_AUTO_CREATE_USERS
app.state.config.BRIDGE_DEFAULT_USER_ROLE = BRIDGE_DEFAULT_USER_ROLE
app.state.config.BRIDGE_RATE_LIMIT_PER_MINUTE = BRIDGE_RATE_LIMIT_PER_MINUTE
app.state.config.ENABLE_COMMUNITY_SHARING = ENABLE_COMMUNITY_SHARING
app.state.config.COMMUNITY_HUB_URL = COMMUNITY_HUB_URL
app.state.config.ENABLE_MESSAGE_RATING = ENABLE_MESSAGE_RATING
app.state.config.ENABLE_USER_WEBHOOKS = ENABLE_USER_WEBHOOKS

app.state.config.ENABLE_EVALUATION_ARENA_MODELS = ENABLE_EVALUATION_ARENA_MODELS
app.state.config.EVALUATION_ARENA_MODELS = EVALUATION_ARENA_MODELS

# try.sage trial-mode runtime config. Secrets (URL/key) stay in env.py
# and are imported directly where needed; everything here is admin-safe.
app.state.config.TRY_SAGE_RESET_INTERVAL_HOURS = TRY_SAGE_RESET_INTERVAL_HOURS
app.state.config.TRY_SAGE_ADMIN_EXTEND_HOURS = TRY_SAGE_ADMIN_EXTEND_HOURS
app.state.config.TRY_SAGE_PERSONA_LINK_TTL_DAYS = TRY_SAGE_PERSONA_LINK_TTL_DAYS
app.state.config.TRY_SAGE_RESET_AT = TRY_SAGE_RESET_AT
app.state.config.TRY_SAGE_SESSIONS_INVALIDATED_AT = TRY_SAGE_SESSIONS_INVALIDATED_AT
app.state.config.TRY_SAGE_TOOL_SERVER_URL = TRY_SAGE_TOOL_SERVER_URL
app.state.config.TRY_SAGE_DUMMY_TOOL_SERVER_URL = TRY_SAGE_DUMMY_TOOL_SERVER_URL
app.state.config.TRY_SAGE_PERSONA_SEED_ENABLED = TRY_SAGE_PERSONA_SEED_ENABLED
app.state.config.TRY_SAGE_USER_SEAT_COUNT = TRY_SAGE_USER_SEAT_COUNT
app.state.config.TRY_SAGE_TUTORIAL_STEPS_JSON = TRY_SAGE_TUTORIAL_STEPS_JSON
app.state.config.TRY_SAGE_BANNER_TEXT = TRY_SAGE_BANNER_TEXT

# Analytics shim. Empty values mean "not enabled"; multiple providers
# can be configured at once and the frontend will dispatch to all of them.
app.state.config.ANALYTICS_MATOMO_URL = ANALYTICS_MATOMO_URL
app.state.config.ANALYTICS_MATOMO_SITE_ID = ANALYTICS_MATOMO_SITE_ID
app.state.config.ANALYTICS_GA_MEASUREMENT_ID = ANALYTICS_GA_MEASUREMENT_ID
app.state.config.ANALYTICS_PLAUSIBLE_DOMAIN = ANALYTICS_PLAUSIBLE_DOMAIN
app.state.config.ANALYTICS_PLAUSIBLE_SCRIPT_URL = ANALYTICS_PLAUSIBLE_SCRIPT_URL

app.state.config.OAUTH_USERNAME_CLAIM = OAUTH_USERNAME_CLAIM
app.state.config.OAUTH_PICTURE_CLAIM = OAUTH_PICTURE_CLAIM
app.state.config.OAUTH_EMAIL_CLAIM = OAUTH_EMAIL_CLAIM

app.state.config.ENABLE_OAUTH_ROLE_MANAGEMENT = ENABLE_OAUTH_ROLE_MANAGEMENT
app.state.config.OAUTH_ROLES_CLAIM = OAUTH_ROLES_CLAIM
app.state.config.OAUTH_ALLOWED_ROLES = OAUTH_ALLOWED_ROLES
app.state.config.OAUTH_ADMIN_ROLES = OAUTH_ADMIN_ROLES

app.state.config.ENABLE_LDAP = ENABLE_LDAP
app.state.config.LDAP_SERVER_LABEL = LDAP_SERVER_LABEL
app.state.config.LDAP_SERVER_HOST = LDAP_SERVER_HOST
app.state.config.LDAP_SERVER_PORT = LDAP_SERVER_PORT
app.state.config.LDAP_ATTRIBUTE_FOR_MAIL = LDAP_ATTRIBUTE_FOR_MAIL
app.state.config.LDAP_ATTRIBUTE_FOR_USERNAME = LDAP_ATTRIBUTE_FOR_USERNAME
app.state.config.LDAP_APP_DN = LDAP_APP_DN
app.state.config.LDAP_APP_PASSWORD = LDAP_APP_PASSWORD
app.state.config.LDAP_SEARCH_BASE = LDAP_SEARCH_BASE
app.state.config.LDAP_SEARCH_FILTERS = LDAP_SEARCH_FILTERS
app.state.config.LDAP_USE_TLS = LDAP_USE_TLS
app.state.config.LDAP_CA_CERT_FILE = LDAP_CA_CERT_FILE
app.state.config.LDAP_VALIDATE_CERT = LDAP_VALIDATE_CERT
app.state.config.LDAP_CIPHERS = LDAP_CIPHERS

# For LDAP Group Management
app.state.config.ENABLE_LDAP_GROUP_MANAGEMENT = ENABLE_LDAP_GROUP_MANAGEMENT
app.state.config.ENABLE_LDAP_GROUP_CREATION = ENABLE_LDAP_GROUP_CREATION
app.state.config.LDAP_ATTRIBUTE_FOR_GROUPS = LDAP_ATTRIBUTE_FOR_GROUPS


app.state.AUTH_TRUSTED_EMAIL_HEADER = WEBUI_AUTH_TRUSTED_EMAIL_HEADER
app.state.AUTH_TRUSTED_NAME_HEADER = WEBUI_AUTH_TRUSTED_NAME_HEADER
app.state.WEBUI_AUTH_SIGNOUT_REDIRECT_URL = WEBUI_AUTH_SIGNOUT_REDIRECT_URL
app.state.EXTERNAL_PWA_MANIFEST_URL = EXTERNAL_PWA_MANIFEST_URL

app.state.USER_COUNT = None

app.state.FUNCTIONS = {}
app.state.FUNCTION_CONTENTS = {}

########################################
#
# RETRIEVAL
#
########################################


app.state.config.TOP_K = RAG_TOP_K
app.state.config.TOP_K_RERANKER = RAG_TOP_K_RERANKER
app.state.config.RELEVANCE_THRESHOLD = RAG_RELEVANCE_THRESHOLD
app.state.config.HYBRID_BM25_WEIGHT = RAG_HYBRID_BM25_WEIGHT


app.state.config.ALLOWED_FILE_EXTENSIONS = RAG_ALLOWED_FILE_EXTENSIONS
app.state.config.FILE_MAX_SIZE = RAG_FILE_MAX_SIZE
app.state.config.FILE_MAX_COUNT = RAG_FILE_MAX_COUNT
app.state.config.FILE_IMAGE_COMPRESSION_WIDTH = FILE_IMAGE_COMPRESSION_WIDTH
app.state.config.FILE_IMAGE_COMPRESSION_HEIGHT = FILE_IMAGE_COMPRESSION_HEIGHT


app.state.config.RAG_FULL_CONTEXT = RAG_FULL_CONTEXT
app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL = BYPASS_EMBEDDING_AND_RETRIEVAL
app.state.config.ENABLE_RAG_HYBRID_SEARCH = ENABLE_RAG_HYBRID_SEARCH
app.state.config.ENABLE_WEB_LOADER_SSL_VERIFICATION = ENABLE_WEB_LOADER_SSL_VERIFICATION

app.state.config.CONTENT_EXTRACTION_ENGINE = CONTENT_EXTRACTION_ENGINE
app.state.config.DATALAB_MARKER_API_KEY = DATALAB_MARKER_API_KEY
app.state.config.DATALAB_MARKER_LANGS = DATALAB_MARKER_LANGS
app.state.config.DATALAB_MARKER_SKIP_CACHE = DATALAB_MARKER_SKIP_CACHE
app.state.config.DATALAB_MARKER_FORCE_OCR = DATALAB_MARKER_FORCE_OCR
app.state.config.DATALAB_MARKER_PAGINATE = DATALAB_MARKER_PAGINATE
app.state.config.DATALAB_MARKER_STRIP_EXISTING_OCR = DATALAB_MARKER_STRIP_EXISTING_OCR
app.state.config.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION = (
    DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION
)
app.state.config.DATALAB_MARKER_USE_LLM = DATALAB_MARKER_USE_LLM
app.state.config.DATALAB_MARKER_OUTPUT_FORMAT = DATALAB_MARKER_OUTPUT_FORMAT
app.state.config.EXTERNAL_DOCUMENT_LOADER_URL = EXTERNAL_DOCUMENT_LOADER_URL
app.state.config.EXTERNAL_DOCUMENT_LOADER_API_KEY = EXTERNAL_DOCUMENT_LOADER_API_KEY
app.state.config.TIKA_SERVER_URL = TIKA_SERVER_URL
app.state.config.DOCLING_SERVER_URL = DOCLING_SERVER_URL
app.state.config.DOCLING_OCR_ENGINE = DOCLING_OCR_ENGINE
app.state.config.DOCLING_OCR_LANG = DOCLING_OCR_LANG
app.state.config.DOCLING_DO_PICTURE_DESCRIPTION = DOCLING_DO_PICTURE_DESCRIPTION
app.state.config.DOCLING_PICTURE_DESCRIPTION_MODE = DOCLING_PICTURE_DESCRIPTION_MODE
app.state.config.DOCLING_PICTURE_DESCRIPTION_LOCAL = DOCLING_PICTURE_DESCRIPTION_LOCAL
app.state.config.DOCLING_PICTURE_DESCRIPTION_API = DOCLING_PICTURE_DESCRIPTION_API
app.state.config.DOCUMENT_INTELLIGENCE_ENDPOINT = DOCUMENT_INTELLIGENCE_ENDPOINT
app.state.config.DOCUMENT_INTELLIGENCE_KEY = DOCUMENT_INTELLIGENCE_KEY
app.state.config.MISTRAL_OCR_API_KEY = MISTRAL_OCR_API_KEY

app.state.config.AI_PARSE_ENABLED = AI_PARSE_ENABLED
app.state.config.AI_PARSE_DEFAULT_MODEL = AI_PARSE_DEFAULT_MODEL
app.state.config.AI_PARSE_DEFAULT_PROMPT = AI_PARSE_DEFAULT_PROMPT
app.state.config.AI_PARSE_CHUNK_BEFORE_LLM = AI_PARSE_CHUNK_BEFORE_LLM
app.state.config.AI_PARSE_MAX_CHUNK_SIZE = AI_PARSE_MAX_CHUNK_SIZE

app.state.config.TEXT_SPLITTER = RAG_TEXT_SPLITTER
app.state.config.TIKTOKEN_ENCODING_NAME = TIKTOKEN_ENCODING_NAME

app.state.config.CHUNK_SIZE = CHUNK_SIZE
app.state.config.CHUNK_OVERLAP = CHUNK_OVERLAP

app.state.config.RAG_EMBEDDING_ENGINE = RAG_EMBEDDING_ENGINE
app.state.config.RAG_EMBEDDING_MODEL = RAG_EMBEDDING_MODEL
app.state.config.RAG_EMBEDDING_BATCH_SIZE = RAG_EMBEDDING_BATCH_SIZE

app.state.config.RAG_RERANKING_ENGINE = RAG_RERANKING_ENGINE
app.state.config.RAG_RERANKING_MODEL = RAG_RERANKING_MODEL
app.state.config.RAG_EXTERNAL_RERANKER_URL = RAG_EXTERNAL_RERANKER_URL
app.state.config.RAG_EXTERNAL_RERANKER_API_KEY = RAG_EXTERNAL_RERANKER_API_KEY
app.state.config.SPRIG_ACTIVE_THEME = SPRIG_ACTIVE_THEME
app.state.config.SPRIG_ACTIVE_UI = SPRIG_ACTIVE_UI
app.state.config.HOME_CALENDAR_ICS_URL = HOME_CALENDAR_ICS_URL
app.state.config.SPRIG_WIRES = SPRIG_WIRES
app.state.config.SPRIG_UI_SCRIPTING_GRANT = SPRIG_UI_SCRIPTING_GRANT

app.state.config.RAG_TEMPLATE = RAG_TEMPLATE

app.state.config.RAG_OPENAI_API_BASE_URL = RAG_OPENAI_API_BASE_URL
app.state.config.RAG_OPENAI_API_KEY = RAG_OPENAI_API_KEY

app.state.config.RAG_AZURE_OPENAI_BASE_URL = RAG_AZURE_OPENAI_BASE_URL
app.state.config.RAG_AZURE_OPENAI_API_KEY = RAG_AZURE_OPENAI_API_KEY
app.state.config.RAG_AZURE_OPENAI_API_VERSION = RAG_AZURE_OPENAI_API_VERSION

app.state.config.RAG_OLLAMA_BASE_URL = RAG_OLLAMA_BASE_URL
app.state.config.RAG_OLLAMA_API_KEY = RAG_OLLAMA_API_KEY

app.state.config.PDF_EXTRACT_IMAGES = PDF_EXTRACT_IMAGES

app.state.config.YOUTUBE_LOADER_LANGUAGE = YOUTUBE_LOADER_LANGUAGE
app.state.config.YOUTUBE_LOADER_PROXY_URL = YOUTUBE_LOADER_PROXY_URL


def _embedding_not_ready(*args, **kwargs):
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Document search is not set up yet: an admin grafts an embedding Sprig™ in Admin → Sprigs.",
    )


app.state.EMBEDDING_FUNCTION = _embedding_not_ready
app.state.RERANKING_FUNCTION = None
app.state.ef = None
app.state.rf = None

app.state.YOUTUBE_LOADER_TRANSLATION = None

# Track download status for each component: pending | downloading | ready | error
# Tiktoken is baked into the image (~1MB) so always ready.
app.state.MODEL_DOWNLOAD_STATUS = {
    "embedding": "pending",
    "whisper": "pending",
    "tiktoken": "ready",
    # `chromadb` is the vector backend. On the slim rootstock it is NOT in the
    # base image — it arrives via the vector-chroma Sprig or the trial-mode
    # bootstrap. Start "pending" (honest): the trial path sets "downloading" →
    # "ready"/"error", and a vector-chroma graft flips it "ready". A literal
    # "ready" here on a slim boot lied — the backend is absent until grafted.
    "chromadb": "pending",
    "error": None,
}

# Try loading models from cache only (no network downloads).
# If cached, set EMBEDDING_FUNCTION normally. If not, the guard stays in place
# and the user can trigger downloads from the setup wizard.
try:
    app.state.ef = get_ef(
        app.state.config.RAG_EMBEDDING_ENGINE,
        app.state.config.RAG_EMBEDDING_MODEL,
        False,  # auto_update=False — local cache only, no download
    )

    app.state.rf = get_rf(
        app.state.config.RAG_RERANKING_ENGINE,
        app.state.config.RAG_RERANKING_MODEL,
        app.state.config.RAG_EXTERNAL_RERANKER_URL,
        app.state.config.RAG_EXTERNAL_RERANKER_API_KEY,
        False,
    )
except Exception as e:
    log.info(f"Models not cached yet, will be available after setup wizard: {e}")


def _build_embedding_function(ef):
    """Build the embedding function from a loaded SentenceTransformer or API config."""
    return get_embedding_function(
        app.state.config.RAG_EMBEDDING_ENGINE,
        app.state.config.RAG_EMBEDDING_MODEL,
        embedding_function=ef,
        url=(
            app.state.config.RAG_OPENAI_API_BASE_URL
            if app.state.config.RAG_EMBEDDING_ENGINE == "openai"
            else (
                app.state.config.RAG_OLLAMA_BASE_URL
                if app.state.config.RAG_EMBEDDING_ENGINE == "ollama"
                else app.state.config.RAG_AZURE_OPENAI_BASE_URL
            )
        ),
        key=(
            app.state.config.RAG_OPENAI_API_KEY
            if app.state.config.RAG_EMBEDDING_ENGINE == "openai"
            else (
                app.state.config.RAG_OLLAMA_API_KEY
                if app.state.config.RAG_EMBEDDING_ENGINE == "ollama"
                else app.state.config.RAG_AZURE_OPENAI_API_KEY
            )
        ),
        embedding_batch_size=app.state.config.RAG_EMBEDDING_BATCH_SIZE,
        azure_api_version=(
            app.state.config.RAG_AZURE_OPENAI_API_VERSION
            if app.state.config.RAG_EMBEDDING_ENGINE == "azure_openai"
            else None
        ),
    )


# Restart-safety BACKSTOP for grafted embedding Sprigs™. This runs at import,
# BEFORE the lifespan's SprigSupervisor boot reconcile re-grafts from state.json
# and re-points the config at a fresh loopback port (supervisor.py). A grafted
# embedding Sprig™ persists RAG_EMBEDDING_ENGINE="openai" +
# RAG_OPENAI_API_KEY="sprig-local" (sprigs/embedding_dispatch.py) pointing at a
# loopback subprocess that does NOT survive a Rootstock™ restart. Without this,
# the block below would rebuild the embedding function against the dead
# 127.0.0.1 port and report embedding "ready" until reconcile runs — and stay
# broken-but-"ready" if reconcile fails (worker without the flock, corrupt
# state.json, missing artifact). The "sprig-local" sentinel is set only by a
# graft, so this never touches a real user RAG endpoint. Reset the dispatch so
# it fails clean and shows un-ready; reconcile (or a manual re-graft from
# Admin → Sprigs) restores it.
if (
    app.state.config.RAG_EMBEDDING_ENGINE == "openai"
    and app.state.config.RAG_OPENAI_API_KEY == "sprig-local"
):
    log.warning(
        "Embedding was grafted to a Sprig™ that did not survive restart "
        "(RAG_OPENAI_API_BASE_URL=%s is a dead loopback); resetting embedding "
        "dispatch. Re-graft an embedding cultivar from Admin → Sprigs.",
        app.state.config.RAG_OPENAI_API_BASE_URL,
    )
    app.state.config.RAG_EMBEDDING_ENGINE = ""
    app.state.config.RAG_EMBEDDING_MODEL = ""
    app.state.config.RAG_OPENAI_API_BASE_URL = ""
    app.state.config.RAG_OPENAI_API_KEY = ""
    app.state.ef = None

if app.state.ef is not None:
    app.state.EMBEDDING_FUNCTION = _build_embedding_function(app.state.ef)
    app.state.MODEL_DOWNLOAD_STATUS["embedding"] = "ready"
    log.info("Embedding model loaded from cache")
elif app.state.config.RAG_EMBEDDING_ENGINE in ["openai", "ollama", "azure_openai"]:
    # API-based embedding engines don't need local model downloads
    app.state.EMBEDDING_FUNCTION = _build_embedding_function(None)
    app.state.MODEL_DOWNLOAD_STATUS["embedding"] = "ready"

# Restart-safety BACKSTOP for grafted reranker Sprigs™ — same reasoning as the
# embedding backstop above: the graft persisted engine="external" + the
# "sprig-local" key pointing at a loopback child that did not survive restart.
# Reset so hybrid search degrades to "no rerank" honestly; the supervisor's
# boot reconcile (or a manual re-graft) restores it.
if (
    app.state.config.RAG_RERANKING_ENGINE == "external"
    and app.state.config.RAG_EXTERNAL_RERANKER_API_KEY == "sprig-local"
):
    log.warning(
        "Reranking was grafted to a Sprig™ that did not survive restart "
        "(RAG_EXTERNAL_RERANKER_URL=%s); resetting reranking dispatch.",
        app.state.config.RAG_EXTERNAL_RERANKER_URL,
    )
    app.state.config.RAG_RERANKING_ENGINE = ""
    app.state.config.RAG_RERANKING_MODEL = ""
    app.state.config.RAG_EXTERNAL_RERANKER_URL = ""
    app.state.config.RAG_EXTERNAL_RERANKER_API_KEY = ""
    app.state.rf = None

app.state.RERANKING_FUNCTION = get_reranking_function(
    app.state.config.RAG_RERANKING_ENGINE,
    app.state.config.RAG_RERANKING_MODEL,
    reranking_function=app.state.rf,
)

# Check whisper cache status
import os as _os

_whisper_dir = _os.environ.get("WHISPER_MODEL_DIR", "")
if _whisper_dir and _os.path.isdir(_whisper_dir) and _os.listdir(_whisper_dir):
    app.state.MODEL_DOWNLOAD_STATUS["whisper"] = "ready"

########################################
#
# CODE EXECUTION
#
########################################

app.state.config.ENABLE_CODE_EXECUTION = ENABLE_CODE_EXECUTION
app.state.config.CODE_EXECUTION_ENGINE = CODE_EXECUTION_ENGINE
app.state.config.CODE_EXECUTION_JUPYTER_URL = CODE_EXECUTION_JUPYTER_URL
app.state.config.CODE_EXECUTION_JUPYTER_AUTH = CODE_EXECUTION_JUPYTER_AUTH
app.state.config.CODE_EXECUTION_JUPYTER_AUTH_TOKEN = CODE_EXECUTION_JUPYTER_AUTH_TOKEN
app.state.config.CODE_EXECUTION_JUPYTER_AUTH_PASSWORD = (
    CODE_EXECUTION_JUPYTER_AUTH_PASSWORD
)
app.state.config.CODE_EXECUTION_JUPYTER_TIMEOUT = CODE_EXECUTION_JUPYTER_TIMEOUT

app.state.config.ENABLE_CODE_INTERPRETER = ENABLE_CODE_INTERPRETER
app.state.config.CODE_INTERPRETER_ENGINE = CODE_INTERPRETER_ENGINE
app.state.config.CODE_INTERPRETER_PROMPT_TEMPLATE = CODE_INTERPRETER_PROMPT_TEMPLATE

app.state.config.CODE_INTERPRETER_JUPYTER_URL = CODE_INTERPRETER_JUPYTER_URL
app.state.config.CODE_INTERPRETER_JUPYTER_AUTH = CODE_INTERPRETER_JUPYTER_AUTH
app.state.config.CODE_INTERPRETER_JUPYTER_AUTH_TOKEN = (
    CODE_INTERPRETER_JUPYTER_AUTH_TOKEN
)
app.state.config.CODE_INTERPRETER_JUPYTER_AUTH_PASSWORD = (
    CODE_INTERPRETER_JUPYTER_AUTH_PASSWORD
)
app.state.config.CODE_INTERPRETER_JUPYTER_TIMEOUT = CODE_INTERPRETER_JUPYTER_TIMEOUT

########################################
#
# IMAGES
#
########################################

app.state.config.IMAGE_GENERATION_ENGINE = IMAGE_GENERATION_ENGINE
app.state.config.ENABLE_IMAGE_GENERATION = ENABLE_IMAGE_GENERATION
app.state.config.ENABLE_IMAGE_PROMPT_GENERATION = ENABLE_IMAGE_PROMPT_GENERATION

app.state.config.IMAGES_OPENAI_API_BASE_URL = IMAGES_OPENAI_API_BASE_URL
app.state.config.IMAGES_OPENAI_API_KEY = IMAGES_OPENAI_API_KEY

app.state.config.IMAGES_GEMINI_API_BASE_URL = IMAGES_GEMINI_API_BASE_URL
app.state.config.IMAGES_GEMINI_API_KEY = IMAGES_GEMINI_API_KEY

app.state.config.IMAGE_GENERATION_MODEL = IMAGE_GENERATION_MODEL

app.state.config.AUTOMATIC1111_BASE_URL = AUTOMATIC1111_BASE_URL
app.state.config.AUTOMATIC1111_API_AUTH = AUTOMATIC1111_API_AUTH
app.state.config.AUTOMATIC1111_CFG_SCALE = AUTOMATIC1111_CFG_SCALE
app.state.config.AUTOMATIC1111_SAMPLER = AUTOMATIC1111_SAMPLER
app.state.config.AUTOMATIC1111_SCHEDULER = AUTOMATIC1111_SCHEDULER
app.state.config.COMFYUI_BASE_URL = COMFYUI_BASE_URL
app.state.config.COMFYUI_API_KEY = COMFYUI_API_KEY
app.state.config.COMFYUI_WORKFLOW = COMFYUI_WORKFLOW
app.state.config.COMFYUI_WORKFLOW_NODES = COMFYUI_WORKFLOW_NODES

app.state.config.IMAGE_SIZE = IMAGE_SIZE
app.state.config.IMAGE_STEPS = IMAGE_STEPS


########################################
#
# AUDIO
#
########################################

app.state.config.STT_ENGINE = AUDIO_STT_ENGINE
app.state.config.STT_MODEL = AUDIO_STT_MODEL
app.state.config.STT_SUPPORTED_CONTENT_TYPES = AUDIO_STT_SUPPORTED_CONTENT_TYPES

app.state.config.STT_OPENAI_API_BASE_URL = AUDIO_STT_OPENAI_API_BASE_URL
app.state.config.STT_OPENAI_API_KEY = AUDIO_STT_OPENAI_API_KEY

app.state.config.WHISPER_MODEL = WHISPER_MODEL
app.state.config.WHISPER_VAD_FILTER = WHISPER_VAD_FILTER
app.state.config.DEEPGRAM_API_KEY = DEEPGRAM_API_KEY

app.state.config.AUDIO_STT_AZURE_API_KEY = AUDIO_STT_AZURE_API_KEY
app.state.config.AUDIO_STT_AZURE_REGION = AUDIO_STT_AZURE_REGION
app.state.config.AUDIO_STT_AZURE_LOCALES = AUDIO_STT_AZURE_LOCALES
app.state.config.AUDIO_STT_AZURE_BASE_URL = AUDIO_STT_AZURE_BASE_URL
app.state.config.AUDIO_STT_AZURE_MAX_SPEAKERS = AUDIO_STT_AZURE_MAX_SPEAKERS

app.state.config.TTS_OPENAI_API_BASE_URL = AUDIO_TTS_OPENAI_API_BASE_URL
app.state.config.TTS_OPENAI_API_KEY = AUDIO_TTS_OPENAI_API_KEY
app.state.config.TTS_ENGINE = AUDIO_TTS_ENGINE
app.state.config.TTS_MODEL = AUDIO_TTS_MODEL
app.state.config.TTS_VOICE = AUDIO_TTS_VOICE
app.state.config.TTS_API_KEY = AUDIO_TTS_API_KEY
app.state.config.TTS_SPLIT_ON = AUDIO_TTS_SPLIT_ON


app.state.config.TTS_AZURE_SPEECH_REGION = AUDIO_TTS_AZURE_SPEECH_REGION
app.state.config.TTS_AZURE_SPEECH_BASE_URL = AUDIO_TTS_AZURE_SPEECH_BASE_URL
app.state.config.TTS_AZURE_SPEECH_OUTPUT_FORMAT = AUDIO_TTS_AZURE_SPEECH_OUTPUT_FORMAT


app.state.faster_whisper_model = None
app.state.speech_synthesiser = None
app.state.speech_speaker_embeddings_dataset = None

# Restart-safety BACKSTOP for grafted STT Sprigs™ — same reasoning as the
# embedding/reranker backstops: engine="openai" + the "sprig-local" key mark a
# graft-owned config pointing at a whisper-server child that did not survive
# restart. Reset so STT fails clean (engine "" = local path with a clear
# ImportError on a slim rootstock) instead of POSTing a dead loopback; the
# supervisor's boot reconcile (or a manual re-graft) restores it.
if (
    app.state.config.STT_ENGINE == "openai"
    and app.state.config.STT_OPENAI_API_KEY == "sprig-local"
):
    log.warning(
        "STT was grafted to a Sprig™ that did not survive restart "
        "(STT_OPENAI_API_BASE_URL=%s); resetting STT dispatch.",
        app.state.config.STT_OPENAI_API_BASE_URL,
    )
    app.state.config.STT_ENGINE = ""
    app.state.config.STT_MODEL = ""
    app.state.config.STT_OPENAI_API_BASE_URL = ""
    app.state.config.STT_OPENAI_API_KEY = ""


########################################
#
# TASKS
#
########################################


app.state.config.TASK_MODEL = TASK_MODEL
app.state.config.TASK_MODEL_EXTERNAL = TASK_MODEL_EXTERNAL


app.state.config.ENABLE_RETRIEVAL_QUERY_GENERATION = ENABLE_RETRIEVAL_QUERY_GENERATION
app.state.config.ENABLE_AUTOCOMPLETE_GENERATION = ENABLE_AUTOCOMPLETE_GENERATION
app.state.config.ENABLE_TAGS_GENERATION = ENABLE_TAGS_GENERATION
app.state.config.ENABLE_TITLE_GENERATION = ENABLE_TITLE_GENERATION
app.state.config.ENABLE_FOLLOW_UP_GENERATION = ENABLE_FOLLOW_UP_GENERATION


app.state.config.TITLE_GENERATION_PROMPT_TEMPLATE = TITLE_GENERATION_PROMPT_TEMPLATE
app.state.config.TAGS_GENERATION_PROMPT_TEMPLATE = TAGS_GENERATION_PROMPT_TEMPLATE
app.state.config.IMAGE_PROMPT_GENERATION_PROMPT_TEMPLATE = (
    IMAGE_PROMPT_GENERATION_PROMPT_TEMPLATE
)
app.state.config.FOLLOW_UP_GENERATION_PROMPT_TEMPLATE = (
    FOLLOW_UP_GENERATION_PROMPT_TEMPLATE
)

app.state.config.TOOLS_FUNCTION_CALLING_PROMPT_TEMPLATE = (
    TOOLS_FUNCTION_CALLING_PROMPT_TEMPLATE
)
app.state.config.QUERY_GENERATION_PROMPT_TEMPLATE = QUERY_GENERATION_PROMPT_TEMPLATE
app.state.config.AUTOCOMPLETE_GENERATION_PROMPT_TEMPLATE = (
    AUTOCOMPLETE_GENERATION_PROMPT_TEMPLATE
)
app.state.config.AUTOCOMPLETE_GENERATION_INPUT_MAX_LENGTH = (
    AUTOCOMPLETE_GENERATION_INPUT_MAX_LENGTH
)


########################################
#
# WEBUI
#
########################################

app.state.MODELS = {}


class RedirectMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, config):
        super().__init__(app)
        self.config = config

    async def dispatch(self, request: Request, call_next):
        # Check if the request is a GET request
        if request.method == "GET":
            path = request.url.path
            query_params = dict(parse_qs(urlparse(str(request.url)).query))

            # Check for the specific watch path and the presence of 'v' parameter
            if path.endswith("/watch") and "v" in query_params:
                # Extract the first 'v' parameter
                video_id = query_params["v"][0]
                encoded_video_id = urlencode({"youtube": video_id})
                redirect_url = f"/?{encoded_video_id}"
                return RedirectResponse(url=redirect_url)

        # Proceed with the normal flow of other requests
        response = await call_next(request)
        return response


# Add the middleware to the app
if ENABLE_COMPRESSION_MIDDLEWARE:
    app.add_middleware(CompressMiddleware)

app.add_middleware(RedirectMiddleware, config=app.state.config)
app.add_middleware(SecurityHeadersMiddleware)


@app.middleware("http")
async def commit_session_after_request(request: Request, call_next):
    response = await call_next(request)
    # log.debug("Commit session after request")
    Session.commit()
    return response


@app.middleware("http")
async def check_url(request: Request, call_next):
    start_time = int(time.time())
    request.state.token = get_http_authorization_cred(
        request.headers.get("Authorization")
    )

    request.state.enable_api_key = app.state.config.ENABLE_API_KEY
    response = await call_next(request)
    process_time = int(time.time()) - start_time
    response.headers["X-Process-Time"] = str(process_time)
    return response


@app.middleware("http")
async def inspect_websocket(request: Request, call_next):
    if (
        "/ws/socket.io" in request.url.path
        and request.query_params.get("transport") == "websocket"
    ):
        upgrade = (request.headers.get("Upgrade") or "").lower()
        connection = (request.headers.get("Connection") or "").lower().split(",")
        # Check that there's the correct headers for an upgrade, else reject the connection
        # This is to work around this upstream issue:
        # https://github.com/miguelgrinberg/python-engineio/issues/367
        if upgrade != "websocket" or "upgrade" not in connection:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"detail": "Invalid WebSocket upgrade request"},
            )
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGIN,
    allow_credentials=CORS_ALLOW_CREDENTIALS,
    allow_methods=["*"],
    allow_headers=["*"],
)


from sage_is_ai.diagnostics import EndpointUnreachable


@app.exception_handler(EndpointUnreachable)
async def _endpoint_unreachable_handler(request, exc: EndpointUnreachable):
    underlying = (
        f"{type(exc.underlying).__name__}: {exc.underlying}"
        if exc.underlying is not None
        else None
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": str(exc),
            "url": exc.url,
            "capability": exc.capability,
            "underlying": underlying,
            "fix": "Visit /admin/diagnostics for endpoint status and how-to-fix.",
        },
    )


app.mount("/ws", socket_app)


# Routes that reach a model past the privacy filter, or take no `privacy` field:
# a call that sends one asking for `require` or `memory` is refused there.
UNFILTERED = [Depends(insist.refuse_here)]

app.include_router(ollama.router, prefix="/ollama", tags=["ollama"], dependencies=UNFILTERED)
app.include_router(openai.router, prefix="/openai", tags=["openai"], dependencies=UNFILTERED)


app.include_router(pipelines.router, prefix="/api/v1/pipelines", tags=["pipelines"])
app.include_router(tasks.router, prefix="/api/v1/tasks", tags=["tasks"], dependencies=UNFILTERED)
app.include_router(images.router, prefix="/api/v1/images", tags=["images"], dependencies=UNFILTERED)

app.include_router(audio.router, prefix="/api/v1/audio", tags=["audio"], dependencies=UNFILTERED)
app.include_router(sprigs.router, prefix="/api/v1/retrieval/sprigs", tags=["sprigs"])
app.include_router(retrieval.router, prefix="/api/v1/retrieval", tags=["retrieval"])

app.include_router(configs.router, prefix="/api/v1/configs", tags=["configs"])

app.include_router(auths.router, prefix="/api/v1/auths", tags=["auths"])
app.include_router(users.router, prefix="/api/v1/users", tags=["users"])


app.include_router(spaces.router, prefix="/api/v1/spaces", tags=["spaces"])
app.include_router(bridges.router, prefix="/api/v1/bridges", tags=["bridges"])
app.include_router(chat_shares.router, prefix="/api/v1/chats", tags=["chat-shares"])
app.include_router(chats.router, prefix="/api/v1/chats", tags=["chats"])
app.include_router(notes.router, prefix="/api/v1/notes", tags=["notes"])


app.include_router(models.router, prefix="/api/v1/models", tags=["models"])
app.include_router(knowledge.router, prefix="/api/v1/knowledge", tags=["knowledge"])
app.include_router(prompts.router, prefix="/api/v1/prompts", tags=["prompts"])
app.include_router(tools.router, prefix="/api/v1/tools", tags=["tools"])

app.include_router(memories.router, prefix="/api/v1/memories", tags=["memories"])
app.include_router(folders.router, prefix="/api/v1/folders", tags=["folders"])
app.include_router(groups.router, prefix="/api/v1/groups", tags=["groups"])
app.include_router(
    magic_links.router, prefix="/api/v1/magic-links", tags=["magic-links"]
)
app.include_router(
    sage_dummy_tools.router,
    prefix="/api/v1/sage/dummy-tools",
    tags=["sage-dummy-tools"],
)
app.include_router(
    sage_runtime.router,
    prefix="/api/v1/sage/runtime",
    tags=["sage-runtime"],
)
# Web Tinker's node login. Upstream's path, so at the root; it must come before
# the SPA mount at "/" and answers its own 404 while ENABLE_TINKER_NODE is off.
app.include_router(tinker_node.router, tags=["tinker-node"])
# The chat on other sites (docs/contracts/embed.md). Its frame and loader sit at
# /embed, so it too comes before the SPA mount and answers its own 404 while
# ENABLE_EMBED is off.
app.include_router(embed_router.router, tags=["embed"])
# The same sites, set up by an admin's own program with a key of its own.
app.include_router(embed_sites.router, tags=["embed"])
app.include_router(files.router, prefix="/api/v1/files", tags=["files"])
app.include_router(functions.router, prefix="/api/v1/functions", tags=["functions"])
app.include_router(
    evaluations.router, prefix="/api/v1/evaluations", tags=["evaluations"]
)
app.include_router(utils.router, prefix="/api/v1/utils", tags=["utils"])
app.include_router(
    diagnostics.router, prefix="/api/v1/diagnostics", tags=["diagnostics"]
)


try:
    audit_level = AuditLevel(AUDIT_LOG_LEVEL)
except ValueError as e:
    logger.error(f"Invalid audit level: {AUDIT_LOG_LEVEL}. Error: {e}")
    audit_level = AuditLevel.NONE

if audit_level != AuditLevel.NONE:
    app.add_middleware(
        AuditLoggingMiddleware,
        audit_level=audit_level,
        excluded_paths=AUDIT_EXCLUDED_PATHS,
        max_body_size=MAX_BODY_LOG_SIZE,
    )
##################################
#
# Chat Endpoints
#
##################################


@app.get("/api/models")
async def get_models(
    request: Request, refresh: bool = False, user=Depends(get_verified_user)
):
    def get_filtered_models(models, user):
        filtered_models = []
        for model in models:
            if model.get("arena"):
                if has_access(
                    user.id,
                    type="read",
                    access_control=model.get("info", {})
                    .get("meta", {})
                    .get("access_control", {}),
                ):
                    filtered_models.append(model)
                continue

            model_info = Models.get_model_by_id(model["id"])
            if model_info:
                if user.id == model_info.user_id or has_access(
                    user.id, type="read", access_control=model_info.access_control
                ):
                    filtered_models.append(model)

        return filtered_models

    all_models = await get_all_models(request, refresh=refresh, user=user)

    models = []
    for model in all_models:
        # Filter out filter pipelines
        if "pipeline" in model and model["pipeline"].get("type", None) == "filter":
            continue

        try:
            model_tags = [
                tag.get("name")
                for tag in model.get("info", {}).get("meta", {}).get("tags", [])
            ]
            tags = [tag.get("name") for tag in model.get("tags", [])]

            tags = list(set(model_tags + tags))
            model["tags"] = [{"name": tag} for tag in tags]
        except Exception as e:
            log.debug(f"Error processing model tags: {e}")
            model["tags"] = []
            pass

        models.append(model)

    model_order_list = request.app.state.config.MODEL_ORDER_LIST
    if model_order_list:
        model_order_dict = {model_id: i for i, model_id in enumerate(model_order_list)}
        # Sort models by order list priority, with fallback for those not in the list
        models.sort(
            key=lambda x: (model_order_dict.get(x["id"], float("inf")), x["name"])
        )

    # Filter out models that the user does not have access to
    if is_restricted(user) and not BYPASS_MODEL_ACCESS_CONTROL:
        models = get_filtered_models(models, user)

    log.debug(
        f"/api/models returned filtered models accessible to the user: {json.dumps([model['id'] for model in models])}"
    )
    return {"data": models}


@app.get("/api/models/base")
async def get_base_models(request: Request, user=Depends(get_admin_user)):
    models = await get_all_base_models(request, user=user)
    return {"data": models}


##################################
# Embeddings
##################################


@app.post("/api/embeddings", dependencies=UNFILTERED)
async def embeddings(
    request: Request, form_data: dict, user=Depends(get_verified_user)
):
    """
    OpenAI-compatible embeddings endpoint.

    This handler:
      - Performs user/model checks and dispatches to the correct backend.
      - Supports OpenAI, Ollama, arena models, pipelines, and any compatible provider.

    Args:
        request (Request): Request context.
        form_data (dict): OpenAI-like payload (e.g., {"model": "...", "input": [...]})
        user (UserModel): Authenticated user.

    Returns:
        dict: OpenAI-compatible embeddings response.
    """
    # Make sure models are loaded in app state
    if not request.app.state.MODELS:
        await get_all_models(request, user=user)
    # Use generic dispatcher in utils.embeddings
    return await generate_embeddings(request, form_data, user)


def pop_model_item(request: Request, form_data: dict) -> dict:
    """The `model_item` a client sent, taken off the body. A direct one (the browser
    calls the provider itself) is refused while the admin's direct-connections switch
    is off; until now the switch was read only by /api/config, so it never held."""
    model_item = form_data.pop("model_item", None) or {}
    if not isinstance(model_item, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="model_item must be an object",
        )
    if (
        model_item.get("direct", False)
        and not request.app.state.config.ENABLE_DIRECT_CONNECTIONS
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Direct connections are turned off by the administrator",
        )
    return model_item


@app.post("/api/chat/completions")
async def chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    if not request.app.state.MODELS:
        await get_all_models(request, user=user)

    model_item = pop_model_item(request, form_data)
    tasks = form_data.pop("background_tasks", None)

    # Before anything is written: the error path below writes into the chat too.
    refuse_foreign_chat(form_data.get("chat_id"), user)
    insist.read(request, form_data.get("privacy"))

    metadata = {}
    try:
        if not model_item.get("direct", False):
            model_id = form_data.get("model", None)
            if model_id not in request.app.state.MODELS:
                raise Exception("Model not found")

            model = request.app.state.MODELS[model_id]
            model_info = Models.get_model_by_id(model_id)

            # Check if user has access to the model
            if not BYPASS_MODEL_ACCESS_CONTROL and is_restricted(user):
                try:
                    check_model_access(user, model)
                except Exception as e:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN, detail=str(e)
                    )
        else:
            model = model_item
            model_info = None

            request.state.direct = True
            request.state.model = model

        metadata = {
            "user_id": user.id,
            "chat_id": form_data.pop("chat_id", None),
            "message_id": form_data.pop("id", None),
            "session_id": form_data.pop("session_id", None),
            "filter_ids": form_data.pop("filter_ids", []),
            "tool_ids": form_data.get("tool_ids", None),
            "tool_servers": form_data.pop("tool_servers", None),
            "files": form_data.get("files", None),
            "features": form_data.get("features", {}),
            "variables": form_data.get("variables", {}),
            # Known values an API client wants pseudonymized too, e.g. surnames;
            # `insist.read` above took its `require` and `memory`.
            "privacy": form_data.pop("privacy", None),
            "model": model,
            "direct": model_item.get("direct", False),
            **(
                {"function_calling": "native"}
                if form_data.get("params", {}).get("function_calling") == "native"
                or (
                    model_info
                    and model_info.params.model_dump().get("function_calling")
                    == "native"
                )
                else {}
            ),
        }

        request.state.metadata = metadata
        form_data["metadata"] = metadata

        # Before any side call leaves: the model asked for, and the one that
        # writes the title and tags once the answer is out, too late to refuse.
        insist.cover(request, model)
        if insist.required(request) and any((tasks or {}).values()):
            models = get_available_models(request)
            insist.cover(request, models[resolve_task_model_id(request, model["id"], models)])

        form_data, metadata, events = await process_chat_payload(
            request, form_data, user, metadata, model
        )

    except Exception as e:
        log.debug(f"Error processing chat payload: {e}")
        detail = e.detail if isinstance(e, HTTPException) else str(e)
        if metadata.get("chat_id") and metadata.get("message_id"):
            # Update the chat message with the error
            Chats.upsert_message_to_chat_by_id_and_message_id(
                metadata["chat_id"],
                metadata["message_id"],
                {
                    "error": {"content": detail},
                },
            )

        if isinstance(e, HTTPException):
            raise  # a refusal keeps its status; the 400 below is for the rest
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )

    try:
        response = await chat_completion_handler(request, form_data, user)

        return await process_chat_response(
            request, response, form_data, user, metadata, model, events, tasks
        )
    except Exception as e:
        log.debug(f"Error in chat completion: {e}")
        if metadata.get("chat_id") and metadata.get("message_id"):
            # Update the chat message with the error
            Chats.upsert_message_to_chat_by_id_and_message_id(
                metadata["chat_id"],
                metadata["message_id"],
                {
                    "error": {"content": str(e)},
                },
            )

        if isinstance(e, insist.Refused):
            raise
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


# Alias for chat_completion (Legacy)
generate_chat_completions = chat_completion
generate_chat_completion = chat_completion


@app.post("/api/chat/completed", dependencies=UNFILTERED)
async def chat_completed(
    request: Request, form_data: dict, user=Depends(get_verified_user)
):
    model_item = pop_model_item(request, form_data)
    refuse_foreign_chat(form_data.get("chat_id"), user)
    try:
        if model_item.get("direct", False):
            request.state.direct = True
            request.state.model = model_item

        return await chat_completed_handler(request, form_data, user)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@app.post("/api/chat/actions/{action_id}", dependencies=UNFILTERED)
async def chat_action(
    request: Request, action_id: str, form_data: dict, user=Depends(get_verified_user)
):
    model_item = pop_model_item(request, form_data)
    refuse_foreign_chat(form_data.get("chat_id"), user)
    try:
        if model_item.get("direct", False):
            request.state.direct = True
            request.state.model = model_item

        return await chat_action_handler(request, action_id, form_data, user)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@app.post("/api/tasks/stop/{task_id}")
async def stop_task_endpoint(
    request: Request, task_id: str, user=Depends(get_verified_user)
):
    try:
        result = await stop_task(request.app.state.redis, task_id)
        return result
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@app.get("/api/tasks")
async def list_tasks_endpoint(request: Request, user=Depends(get_verified_user)):
    return {"tasks": await list_tasks(request.app.state.redis)}


@app.get("/api/tasks/chat/{chat_id}")
async def list_tasks_by_chat_id_endpoint(
    request: Request, chat_id: str, user=Depends(get_verified_user)
):
    chat = Chats.get_chat_by_id(chat_id)
    if chat is None or chat.user_id != user.id:
        return {"task_ids": []}

    task_ids = await list_task_ids_by_item_id(request.app.state.redis, chat_id)

    log.debug(f"Task IDs for chat {chat_id}: {task_ids}")
    return {"task_ids": task_ids}


##################################
#
# Config Endpoints
#
##################################


@app.get("/api/config")
async def get_app_config(request: Request):
    user = None
    if "token" in request.cookies:
        token = request.cookies.get("token")
        try:
            data = decode_token(token)
        except Exception as e:
            log.debug(e)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
            )
        # The session rules get_current_user and the socket apply: a dead session
        # reads as signed out here instead of earning the signed-in config.
        cutoff = app.state.config.TRY_SAGE_SESSIONS_INVALIDATED_AT
        if data is not None and "id" in data and is_live_session(data, cutoff):
            user = Users.get_user_by_id(data["id"])

    user_count = Users.get_num_users()
    onboarding = False

    if user is None:
        onboarding = user_count == 0

    return {
        **({"onboarding": True} if onboarding else {}),
        "status": True,
        "name": app.state.WEBUI_NAME,
        "version": VERSION,
        "dev_mode": DEV_MODE,
        "default_locale": str(DEFAULT_LOCALE),
        "oauth": {
            "providers": {
                name: config.get("name", name)
                for name, config in OAUTH_PROVIDERS.items()
            }
        },
        "features": {
            "auth": WEBUI_AUTH,
            "auth_trusted_header": bool(app.state.AUTH_TRUSTED_EMAIL_HEADER),
            "enable_ldap": app.state.config.ENABLE_LDAP,
            "enable_api_key": app.state.config.ENABLE_API_KEY,
            "enable_signup": app.state.config.ENABLE_SIGNUP,
            "enable_login_form": app.state.config.ENABLE_LOGIN_FORM,
            "enable_magic_link_login": ENABLE_MAGIC_LINK_LOGIN.value,
            "enable_websocket": ENABLE_WEBSOCKET_SUPPORT,
            "enable_version_update_check": ENABLE_VERSION_UPDATE_CHECK,
            # Anonymous users need this so the trial banner mounts on /auth
            # and /join routes before login. Detailed trial state (reset
            # timestamp, seat count, etc.) is gated to authenticated users
            # below — pre-auth UI fetches it from /api/v1/sage/runtime/*.
            "enable_try_sage": ENABLE_TRY_SAGE,
            **(
                {
                    "enable_direct_connections": app.state.config.ENABLE_DIRECT_CONNECTIONS,
                    "enable_spaces": app.state.config.ENABLE_SPACES,
                    "enable_notes": app.state.config.ENABLE_NOTES,
                    "enable_code_execution": app.state.config.ENABLE_CODE_EXECUTION,
                    "enable_code_interpreter": app.state.config.ENABLE_CODE_INTERPRETER,
                    "enable_image_generation": app.state.config.ENABLE_IMAGE_GENERATION,
                    "enable_autocomplete_generation": app.state.config.ENABLE_AUTOCOMPLETE_GENERATION,
                    "enable_community_sharing": app.state.config.ENABLE_COMMUNITY_SHARING,
                    "community_hub_url": app.state.config.COMMUNITY_HUB_URL,
                    "enable_message_rating": app.state.config.ENABLE_MESSAGE_RATING,
                    "enable_user_webhooks": app.state.config.ENABLE_USER_WEBHOOKS,
                    "enable_admin_export": ENABLE_ADMIN_EXPORT,
                    "enable_admin_chat_access": ENABLE_ADMIN_CHAT_ACCESS,
                    "enable_google_drive_integration": getattr(
                        app.state.config, "ENABLE_GOOGLE_DRIVE_INTEGRATION", False
                    ),
                    "enable_onedrive_integration": app.state.config.ENABLE_ONEDRIVE_INTEGRATION,
                }
                if user is not None
                else {}
            ),
        },
        **(
            {
                "default_models": app.state.config.DEFAULT_MODELS,
                "default_model_selector_filter": app.state.config.DEFAULT_MODEL_SELECTOR_FILTER,
                "default_prompt_suggestions": app.state.config.DEFAULT_PROMPT_SUGGESTIONS,
                "user_count": user_count,
                "code": {
                    "engine": app.state.config.CODE_EXECUTION_ENGINE,
                },
                "audio": {
                    "tts": {
                        "engine": app.state.config.TTS_ENGINE,
                        "voice": app.state.config.TTS_VOICE,
                        "split_on": app.state.config.TTS_SPLIT_ON,
                    },
                    "stt": {
                        "engine": app.state.config.STT_ENGINE,
                    },
                },
                "file": {
                    "max_size": app.state.config.FILE_MAX_SIZE,
                    "max_count": app.state.config.FILE_MAX_COUNT,
                    "image_compression": {
                        "width": app.state.config.FILE_IMAGE_COMPRESSION_WIDTH,
                        "height": app.state.config.FILE_IMAGE_COMPRESSION_HEIGHT,
                    },
                },
                "permissions": {**app.state.config.USER_PERMISSIONS},
                "google_drive": {
                    "client_id": GOOGLE_DRIVE_CLIENT_ID.value,
                    "api_key": GOOGLE_DRIVE_API_KEY.value,
                },
                "onedrive": {
                    "client_id": ONEDRIVE_CLIENT_ID.value,
                    "sharepoint_url": ONEDRIVE_SHAREPOINT_URL.value,
                    "sharepoint_tenant_id": ONEDRIVE_SHAREPOINT_TENANT_ID.value,
                },
                "ui": {
                    "pending_user_overlay_title": app.state.config.PENDING_USER_OVERLAY_TITLE,
                    "pending_user_overlay_content": app.state.config.PENDING_USER_OVERLAY_CONTENT,
                    "response_watermark": app.state.config.RESPONSE_WATERMARK,
                },
                # try.sage trial state. Only ever populated when the trial
                # subsystem is on. The hidden LLM connection's URL and key
                # are deliberately absent — only the public surface (reset
                # cadence, seat count, banner copy, tutorial steps) is
                # exposed to the frontend.
                "try_sage": (
                    {
                        "enabled": True,
                        "reset_at": str(app.state.config.TRY_SAGE_RESET_AT),
                        "reset_interval_hours": app.state.config.TRY_SAGE_RESET_INTERVAL_HOURS,
                        "admin_extend_hours": app.state.config.TRY_SAGE_ADMIN_EXTEND_HOURS,
                        "seat_count": app.state.config.TRY_SAGE_USER_SEAT_COUNT,
                        "banner_text": app.state.config.TRY_SAGE_BANNER_TEXT,
                        "tutorial_steps_json": app.state.config.TRY_SAGE_TUTORIAL_STEPS_JSON,
                    }
                    if ENABLE_TRY_SAGE
                    else {"enabled": False}
                ),
                # Analytics shim. The frontend loads each provider's
                # script tag only if its config is non-empty.
                "analytics": {
                    "matomo": {
                        "url": app.state.config.ANALYTICS_MATOMO_URL,
                        "site_id": app.state.config.ANALYTICS_MATOMO_SITE_ID,
                    },
                    "ga": {
                        "measurement_id": app.state.config.ANALYTICS_GA_MEASUREMENT_ID,
                    },
                    "plausible": {
                        "domain": app.state.config.ANALYTICS_PLAUSIBLE_DOMAIN,
                        "script_url": app.state.config.ANALYTICS_PLAUSIBLE_SCRIPT_URL,
                    },
                },
                "license_metadata": app.state.LICENSE_METADATA,
                **(
                    {
                        "active_entries": app.state.USER_COUNT,
                        "sage_runtime": SAGE_RUNTIME,
                    }
                    if user.role == "admin"
                    else {}
                ),
            }
            if user is not None
            else {
                **(
                    {
                        "metadata": {
                            "login_footer": app.state.LICENSE_METADATA.get(
                                "login_footer", ""
                            )
                        }
                    }
                    if app.state.LICENSE_METADATA
                    else {}
                )
            }
        ),
    }


class UrlForm(BaseModel):
    url: str


@app.get("/api/webhook")
async def get_webhook_url(user=Depends(get_admin_user)):
    return {
        "url": app.state.config.WEBHOOK_URL,
    }


@app.post("/api/webhook")
async def update_webhook_url(form_data: UrlForm, user=Depends(get_admin_user)):
    app.state.config.WEBHOOK_URL = form_data.url
    app.state.WEBHOOK_URL = app.state.config.WEBHOOK_URL
    return {"url": app.state.config.WEBHOOK_URL}


@app.get("/api/version")
async def get_app_version():
    return {
        "version": VERSION,
        # The contracts this box speaks, so a sibling can check the fit
        # (docs/contracts/README.md, decision 4).
        "contracts": {"embed": embed_contract.CONTRACT} if ENABLE_EMBED else {},
    }


@app.get("/api/version/updates")
async def get_app_latest_release_version(user=Depends(get_verified_user)):
    if not ENABLE_VERSION_UPDATE_CHECK:
        log.debug(
            "Version update check is disabled, returning current version as latest version"
        )
        return {"current": VERSION, "latest": VERSION}
    try:
        timeout = aiohttp.ClientTimeout(total=1)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            async with session.get(
                "https://api.github.com/repos/Sage-is/AI-UI/tags?per_page=1",
                ssl=AIOHTTP_CLIENT_SESSION_SSL,
            ) as response:
                response.raise_for_status()
                data = await response.json()
                if data:
                    latest_version = data[0]["name"]
                    return {"current": VERSION, "latest": latest_version.lstrip("v")}
                return {"current": VERSION, "latest": VERSION}
    except Exception as e:
        log.debug(e)
        return {"current": VERSION, "latest": VERSION}


@app.get("/api/changelog")
async def get_app_changelog():
    return {key: CHANGELOG[key] for idx, key in enumerate(CHANGELOG) if idx < 5}


@app.get("/api/usage")
async def get_current_usage(user=Depends(get_verified_user)):
    """
    Get current usage statistics for Sage.is AI.
    This is an experimental endpoint and subject to change.
    """
    try:
        return {"model_ids": get_models_in_use(), "user_ids": get_active_user_ids()}
    except Exception as e:
        log.error(f"Error getting usage statistics: {e}")
        raise HTTPException(status_code=500, detail="Internal Server Error")


############################
# OAuth Login & Callback
############################

# SessionMiddleware is used by authlib for oauth — must be unconditional
# because middleware cannot be added after app startup (Starlette limitation).
# If added only when OAUTH_PROVIDERS is non-empty at boot, the callback
# fails with a session error when providers are configured via the admin UI.
app.add_middleware(
    SessionMiddleware,
    secret_key=WEBUI_SECRET_KEY,
    session_cookie="oui-session",
    same_site=WEBUI_SESSION_COOKIE_SAME_SITE,
    https_only=WEBUI_SESSION_COOKIE_SECURE,
)


@app.get("/oauth/{provider}/login")
async def oauth_login(provider: str, request: Request):
    return await oauth_manager.handle_login(request, provider)


# OAuth login logic is as follows:
# 1. Attempt to find a user with matching subject ID, tied to the provider
# 2. If OAUTH_MERGE_ACCOUNTS_BY_EMAIL is true, find a user with the email address provided via OAuth
#    - This is considered insecure in general, as OAuth providers do not always verify email addresses
# 3. If there is no user, and ENABLE_OAUTH_SIGNUP is true, create a user
#    - Email addresses are considered unique, so we fail registration if the email address is already taken
@app.get("/oauth/{provider}/callback")
async def oauth_callback(provider: str, request: Request, response: Response):
    return await oauth_manager.handle_callback(request, provider, response)


# The caption both manifest screenshots carry, and the description the capture
# script gives the agent in them, so the install dialog and the image agree.
# Adapted from Sage.is copy: the On-Prem page's subtitle (WEB-Sage.is
# tools/generate-og-images.js) and its Enterprise line on custom agents
# (WEB-Sage.is src/_data/hardware.yaml). Short on purpose: on a phone the app
# shows two lines of an agent's description and cuts the rest, so a longer line
# loses its end in the narrow screenshot. Must match AGENT_DESCRIPTION in
# scripts/capture_pwa_screenshots.mjs.
PWA_SCREENSHOT_LABEL = (
    "Your hardware. Your data. Your AI. Work with your data and build custom agents."
)


@app.get("/manifest.json")
def get_manifest_json():
    if app.state.EXTERNAL_PWA_MANIFEST_URL:
        return requests.get(app.state.EXTERNAL_PWA_MANIFEST_URL, timeout=10).json()
    else:
        return {
            # The install identity. Without it a browser derives identity from
            # start_url, so moving the app to another path orphans every copy
            # already installed. It is a stable opaque string, not a URL that
            # has to resolve — never change it once instances are in the wild.
            "id": "/",
            "name": app.state.WEBUI_NAME,
            "short_name": app.state.WEBUI_NAME,
            "description": f"{app.state.WEBUI_NAME} is an open, extensible, user-friendly interface for AI that adapts to your workflow.",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            # Colours the OS title bar and task-switcher card of the installed
            # app. It cannot follow the light/dark toggle — the manifest is read
            # once at install — so it matches the `<meta name="theme-color">`
            # default in app.html rather than the light value the toggle sets.
            "theme_color": "#171717",
            "background_color": "#343541",
            "orientation": "any",
            # Sizes must match the files byte for byte. logo.png stood here
            # declared 512x512 and is 256x256; Chrome measures the PNG, finds
            # the mismatch and drops the icon, which is why install offered a
            # generated letter tile. These two are the real thing.
            "icons": [
                {
                    "src": "/static/icons/web-app-manifest-192x192.png",
                    "type": "image/png",
                    "sizes": "192x192",
                    "purpose": "any",
                },
                {
                    "src": "/static/icons/web-app-manifest-512x512.png",
                    "type": "image/png",
                    "sizes": "512x512",
                    "purpose": "any",
                },
                {
                    "src": "/static/icons/web-app-manifest-512x512.png",
                    "type": "image/png",
                    "sizes": "512x512",
                    "purpose": "maskable",
                },
            ],
            # What the browser shows in the install dialog instead of a bare
            # name and icon. Chrome needs one of each form factor to offer the
            # richer prompt, and it drops any entry whose declared size misses
            # the file — the same trap the icons above fell into, so these are
            # captured at exactly these dimensions by scripts/capture_pwa_screenshots.mjs.
            "screenshots": [
                {
                    "src": "/static/screenshots/wide-chat.png",
                    "type": "image/png",
                    "sizes": "1280x800",
                    "form_factor": "wide",
                    "label": PWA_SCREENSHOT_LABEL,
                },
                {
                    "src": "/static/screenshots/narrow-chat.png",
                    "type": "image/png",
                    "sizes": "412x915",
                    "form_factor": "narrow",
                    "label": PWA_SCREENSHOT_LABEL,
                },
            ],
        }


@app.get("/opensearch.xml")
async def get_opensearch_xml():
    xml_content = rf"""
    <OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/" xmlns:moz="http://www.mozilla.org/2006/browser/search/">
    <ShortName>{app.state.WEBUI_NAME}</ShortName>
    <Description>Search {app.state.WEBUI_NAME}</Description>
    <InputEncoding>UTF-8</InputEncoding>
    <Image width="16" height="16" type="image/x-icon">{app.state.config.WEBUI_URL}/static/icons/favicon.png</Image>
    <Url type="text/html" method="get" template="{app.state.config.WEBUI_URL}/?q={"{searchTerms}"}"/>
    <moz:SearchForm>{app.state.config.WEBUI_URL}</moz:SearchForm>
    </OpenSearchDescription>
    """
    return Response(content=xml_content, media_type="application/xml")


@app.get("/health")
async def healthcheck():
    return {"status": True}


@app.get("/health/db")
async def healthcheck_with_db():
    Session.execute(text("SELECT 1;")).all()
    return {"status": True}


class CachedStaticFiles(StaticFiles):
    """StaticFiles that lets the browser keep the file instead of revalidating.

    Starlette sends an ETag and Last-Modified but no Cache-Control, so every
    repeat visit spends a round-trip per asset to be told 304 Not Modified.
    These files are not content-hashed (unlike _app/immutable/), so the cache
    is bounded rather than immutable: STATIC_DIR is re-synced from the build
    output at startup, meaning a deploy is what changes them, and a week is the
    worst-case staleness. Theme CSS is NOT affected — it is served by its own
    route with an explicit no-cache header.
    """

    def __init__(self, *args, max_age: int = 604800, **kwargs):
        super().__init__(*args, **kwargs)
        self.cache_max_age = max_age

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = f"public, max-age={self.cache_max_age}"
        return response


app.mount("/static", CachedStaticFiles(directory=STATIC_DIR), name="static")

# SvelteKit-built HTML references SPA assets at root paths like /assets/loader.js.
# The boot-time sync in config.py copies these from FRONTEND_BUILD_DIR/static/assets/
# into STATIC_DIR/assets/, so serve them at /assets from STATIC_DIR. Without this
# mount the SPA root mount falls through to FRONTEND_BUILD_DIR/assets/ which does
# not exist (the build's assets live under FRONTEND_BUILD_DIR/static/assets/),
# producing 404s for loader.js, custom.css, fonts, etc.
if (STATIC_DIR / "assets").exists():
    app.mount(
        "/assets",
        CachedStaticFiles(directory=STATIC_DIR / "assets"),
        name="spa-assets",
    )

# The vendored startr.style sheet opens with upstream's `@import url('/fonts/Nunito-Sans.css')`,
# a host-absolute path, so the box serves the faces there itself: vendored beside the
# sheet, so a page load still reaches nothing off-machine (pages/shell.py, EGRESS).
if (STATIC_DIR / "vendor" / "startr.style" / "fonts").exists():
    app.mount(
        "/fonts",
        CachedStaticFiles(directory=STATIC_DIR / "vendor" / "startr.style" / "fonts"),
        name="vendored-fonts",
    )


# It should be noted that this endpoint is required to be at the root level for
# web crawlers to find it.
# At the moment the file is in /backend/build/static/robots.txt
# So we need to serve it from there.
@app.get("/robots.txt")
async def robots_txt():
    search_paths = [
        STATIC_DIR / "robots.txt",
        FRONTEND_BUILD_DIR / "static" / "robots.txt",
    ]

    for candidate in search_paths:
        if candidate.is_file():
            return FileResponse(candidate, media_type="text/plain")

    # Fallback: make it obvious in logs while still returning a valid robots payload
    log.warning(
        "robots.txt not found in any search paths",
        extra={"paths": [str(path) for path in search_paths]},
    )
    return Response("User-agent: *\nDisallow:\n", media_type="text/plain")


# Theme Sprigs™: app.html loads this on every page. Serves the active grafted
# theme's self-contained stylesheet from the DATA volume, or an empty sheet
# when no theme is grafted. Unauthenticated by design — it styles the login
# page too, and carries design tokens only (validated at graft time; see
# sprigs/theme_dispatch.py). Registered before the SPA mount so it wins.
@app.get("/themes/active.css")
async def active_theme_css():
    name = str(app.state.config.SPRIG_ACTIVE_THEME or "").strip()
    if name:
        from sage_is_ai.sprigs.theme_dispatch import theme_css_path

        css = theme_css_path(name)
        if css.is_file():
            return FileResponse(
                css, media_type="text/css", headers={"Cache-Control": "no-cache"}
            )
        log.warning("active theme '%s' has no css on the volume; serving default", name)
    return Response(
        "/* no theme grafted */\n",
        media_type="text/css",
        headers={"Cache-Control": "no-cache"},
    )


# ui-Sprigs™: the marketplace surface. Serves the active grafted fragment from
# the DATA volume, or nothing when none is grafted — the same shape as
# /themes/active.css above, and registered before the SPA mount for the same
# reason. Unauthenticated for the same reason too: it is interface, validated
# fail-closed at graft (sprigs/ui_dispatch.py), carrying no request data.
#
# Revalidated on activation as well as at graft. The bytes on the volume are
# the bytes we checked, but the SCRIPTING GRANT is a separate persisted value an
# admin can change without regrafting — so a fragment approved while a grant was
# live must not keep serving its script after the grant is gone.
@app.get("/ui/active.html")
async def active_ui_fragment():
    name = str(app.state.config.SPRIG_ACTIVE_UI or "").strip()
    if name:
        from sage_is_ai.sprigs.ui_dispatch import (
            UiValidationError,
            ui_fragment_path,
            validate_ui_bundle,
        )

        granted = str(app.state.config.SPRIG_UI_SCRIPTING_GRANT or "").strip()
        try:
            validate_ui_bundle(name, scripting_granted=granted == name)
        except UiValidationError as e:
            log.warning("ui sprig '%s' no longer passes the contract: %s", name, e)
        else:
            return FileResponse(
                ui_fragment_path(name),
                media_type="text/html",
                headers={"Cache-Control": "no-cache"},
            )
    return Response("", media_type="text/html", headers={"Cache-Control": "no-cache"})


# ── The no-build seam (Phase 0 of the frontend migration) ────────────────────
#
# Explicit routes registered BEFORE the SPA catch-all, so the compiled bundle
# never sees them and both frontends coexist for the whole migration. This is
# the same trick /themes/active.css above already relies on; naming it here
# makes it a seam rather than a coincidence.
#
# Assets are cached for a week and cache-busted by ?v=VERSION (pages/shell.py),
# because there is no build step to content-hash them — that being the point.
from sage_is_ai.pages import ASSETS_DIR as PAGES_ASSETS_DIR  # noqa: E402
from sage_is_ai.pages.router import router as pages_router  # noqa: E402
from sage_is_ai.pages.slashes import PagesSlashMiddleware  # noqa: E402

app.include_router(pages_router, prefix="/pages", tags=["pages"])
# Trailing slashes, before the SPA mount can swallow them. `SPAStaticFiles` is
# mounted at `/` with html=True, so an unmatched `/pages/...` returns the shell
# with a 200 rather than a 404 — a wrong page that no status code reveals. This
# canonicalises instead. See pages/slashes.py for why it is not a rewrite.
app.add_middleware(PagesSlashMiddleware)
app.mount(
    "/pages/_assets",
    CachedStaticFiles(directory=PAGES_ASSETS_DIR),
    name="pages-assets",
)


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    """Serve the service worker from the root, which is the only scope worth having.

    A worker controls its own directory and below, so the source in
    pages/assets/ has to be answered from `/` to see a navigation at all.
    Registration lives in app.html.

    Two headers carry weight. `Service-Worker-Allowed: /` is what lets a script
    claim a scope broader than its URL. `Cache-Control: no-cache` makes the
    browser revalidate the script on every navigation, so a redeploy — or the
    teardown below — lands on the next page load instead of whenever the
    browser's own 24-hour ceiling expires.

    With ENABLE_SERVICE_WORKER=false this 404s, which is a teardown rather than
    an omission. A controlled page revalidates this script on navigation, and
    the Update algorithm unregisters a registration whose script answers 404 —
    so an installed worker removes itself on the next page load with nothing
    asked of the visitor. Registration in app.html then fails on every later
    load, which is where the caches get swept.

    Answering with a self-destructing worker instead was tried and is worse:
    app.html registers unconditionally, so each load installed a worker that
    unregistered itself and the page stayed permanently controlled by the
    tail of that cycle. Measured, not assumed.
    """
    headers = {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"}

    if not ENABLE_SERVICE_WORKER:
        return Response(status_code=404, headers=headers)

    source = (PAGES_ASSETS_DIR / "sw.js").read_text()
    # The cache names carry the release, so an upgrade evicts what the previous
    # one stored rather than serving it beside the new build.
    return Response(
        source.replace("__VERSION__", VERSION),
        media_type="text/javascript",
        headers=headers,
    )


# ── The try.sage welcome, server-rendered ────────────────────────────────────
#
# Registered only when the trial subsystem exists at all, so a normal deploy
# keeps its `/` exactly as the SPA mount serves it and these routes cannot be
# reached, guessed, or misconfigured into existence.
#
# `/` wins against the SPA mount because explicit routes resolve first — the
# same seam every /pages/ route rides. Anonymous visitors get the welcome page
# in the first response, no bundle; a signed-in reader gets the SPA index the
# mount would have served. Identity comes from the auth cookie, which every
# sign-in path sets and signout deletes, so there is no loop between this and
# the SPA's own anonymous redirect to /auth.
if ENABLE_TRY_SAGE:
    from sage_is_ai.pages.try_sage_panel import render_try_sage  # noqa: E402

    @app.get("/welcome", response_class=HTMLResponse)
    async def try_sage_welcome(request: Request) -> HTMLResponse:
        """The welcome page at its own address — linkable, and what `/` serves
        an anonymous visitor. Kept even for signed-in readers: a facilitator
        projecting this page for a room is signed in themselves."""
        return HTMLResponse(
            render_try_sage(request), headers={"Cache-Control": "no-cache"}
        )

    @app.get("/", response_class=HTMLResponse)
    async def try_sage_root(
        request: Request, response: Response, background_tasks: BackgroundTasks
    ):
        from sage_is_ai.utils.auth import get_current_user

        try:
            get_current_user(request, response, background_tasks, auth_token=None)
        except HTTPException:
            return HTMLResponse(
                render_try_sage(request), headers={"Cache-Control": "no-cache"}
            )
        return FileResponse(
            os.path.join(FRONTEND_BUILD_DIR, "index.html"), media_type="text/html"
        )


def cache_path_for(path: str, cache_dir=CACHE_DIR):
    """The file under the cache root that `path` names, or None when it resolves outside it.

    A string-prefix test let a sibling such as `cache-evil/` through; resolving the
    path, symlinks included, and asking for the root as an ancestor does not.
    """
    root = cache_dir.resolve()
    file_path = (root / path).resolve()
    return file_path if file_path.is_relative_to(root) else None


@app.get("/cache/{path:path}")
async def serve_cache_file(
    path: str,
    user=Depends(get_verified_user),
):
    file_path = cache_path_for(path)
    if file_path is None or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(file_path)


################################
# API Documentation Routes
# Registered as explicit routes so they are not shadowed by the SPA mount.
################################


@app.get("/openapi.json", include_in_schema=False)
async def openapi_schema():
    return JSONResponse(
        get_openapi(
            title=app.title,
            version=app.version,
            routes=app.routes,
        )
    )


@app.get("/docs", include_in_schema=False)
async def swagger_docs():
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title=f"{app.title} - Swagger UI",
        swagger_js_url="/static/swagger-ui/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger-ui/swagger-ui.css",
        swagger_favicon_url="/static/swagger-ui/favicon.png",
    )


@app.get("/redoc", include_in_schema=False)
async def redoc_docs():
    return get_redoc_html(
        openapi_url="/openapi.json",
        title=f"{app.title} - ReDoc",
    )


if os.path.exists(FRONTEND_BUILD_DIR):
    mimetypes.add_type("text/javascript", ".js")
    app.mount(
        "/",
        SPAStaticFiles(directory=FRONTEND_BUILD_DIR, html=True),
        name="spa-static-files",
    )
else:
    log.warning(
        f"Frontend build directory not found at '{FRONTEND_BUILD_DIR}'. Serving API only."
    )
