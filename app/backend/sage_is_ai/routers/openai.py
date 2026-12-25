import asyncio
import hashlib
import json
import logging
from typing import Optional

import aiohttp
from aiocache import cached
import requests
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, APIRouter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from sage_is_ai.models.models import Models
from sage_is_ai.config import (
    CACHE_DIR,
)
from sage_is_ai.env import (
    MODELS_CACHE_TTL,
    AIOHTTP_CLIENT_SESSION_SSL,
    AIOHTTP_CLIENT_TIMEOUT,
    AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST,
    ENABLE_FORWARD_USER_INFO_HEADERS,
    BYPASS_MODEL_ACCESS_CONTROL,
)
from sage_is_ai.models.users import UserModel

from sage_is_ai.constants import ERROR_MESSAGES
from sage_is_ai.env import SRC_LOG_LEVELS


from sage_is_ai.utils.payload import (
    apply_model_params_to_body_openai,
    apply_model_system_prompt_to_body,
)
from sage_is_ai.utils.misc import (
    convert_logit_bias_input_to_json,
)

from sage_is_ai.utils.auth import get_admin_user, get_verified_user
from sage_is_ai.utils.access_control import has_access, is_restricted

from sage_is_ai.diagnostics import (
    EndpointUnreachable,
    endpoint_health,
    assert_newly_added_urls_reachable,
)

# try.sage trial mode: the hidden-connection registry is unioned into the
# inference-only resolver below. Admin-facing endpoints in this file read
# from app.state.config.OPENAI_API_BASE_URLS / KEYS / CONFIGS (the public,
# DB-persisted lists) and never touch this registry — that's the structural
# guarantee that hidden connections cannot leak through admin GETs.
from sage_is_ai.utils.try_sage_hidden_connections import (
    filter_models_to_allowlist,
    get_hidden_connections,
    resolve_hidden_connection,
)


log = logging.getLogger(__name__)
log.setLevel(SRC_LOG_LEVELS["OPENAI"])


def _resolve_inference_endpoint(request: Request, model: dict) -> tuple[str, str, dict]:
    """Resolve (url, key, api_config) for a model returned by get_all_models.

    For models served by a hidden connection (try.sage trial mode), the
    URL and key live in app.state.try_sage_hidden_connections — NOT in
    OPENAI_API_BASE_URLS, which is the admin-managed public list.
    Recognized by the ``_try_sage_hidden_id`` marker stamped onto every
    hidden-conn model dict during get_all_models_responses.

    For all other models we fall back to the original public-list
    indexing via ``urlIdx``. This is the single point where dispatch
    sites (chat/completions, embeddings, proxy) decide which connection
    to route to.
    """
    hidden_id = model.get("_try_sage_hidden_id")
    if hidden_id:
        conn = resolve_hidden_connection(request.app, hidden_id)
        if conn is None:
            # Lost the hidden connection between model-list and dispatch
            # (e.g., env reload mid-request). 404 the call rather than
            # silently routing to a wrong provider.
            raise HTTPException(
                status_code=404,
                detail="Model not found",
            )
        return conn["url"], conn["key"], conn.get("config", {}) or {}

    idx = model.get("urlIdx", 0)
    url = request.app.state.config.OPENAI_API_BASE_URLS[idx]
    key = request.app.state.config.OPENAI_API_KEYS[idx]
    api_config = request.app.state.config.OPENAI_API_CONFIGS.get(
        str(idx),
        request.app.state.config.OPENAI_API_CONFIGS.get(url, {}),  # Legacy support
    )
    return url, key, api_config


##########################################
#
# Utility functions
#
##########################################


async def send_get_request(url, key=None, user: UserModel = None):
    timeout = aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST)
    try:
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            async with session.get(
                url,
                headers={
                    **({"Authorization": f"Bearer {key}"} if key else {}),
                    **(
                        {
                            "X-Sage-User-Name": quote(user.name, safe=" "),
                            "X-Sage-User-Id": user.id,
                            "X-Sage-User-Email": user.email,
                            "X-Sage-User-Role": user.role,
                        }
                        if ENABLE_FORWARD_USER_INFO_HEADERS and user
                        else {}
                    ),
                },
                ssl=AIOHTTP_CLIENT_SESSION_SSL,
            ) as response:
                payload = await response.json()
                endpoint_health.record_success(url, capability="openai/list_models")
                return payload
    except Exception as e:
        # Multi-URL fan-out: caller iterates over configured endpoints and
        # tolerates per-URL failure (one bad endpoint must not crash the
        # whole list). Keep the return-None semantic; surface the outage
        # in the EndpointHealth registry so /admin/diagnostics shows it.
        log.error(f"Connection error: {e}")
        endpoint_health.record_failure(url, e, capability="openai/list_models")
        return None


async def cleanup_response(
    response: Optional[aiohttp.ClientResponse],
    session: Optional[aiohttp.ClientSession],
):
    if response:
        response.close()
    if session:
        await session.close()


def openai_o_series_handler(payload):
    """
    Handle "o" series specific parameters
    """
    if "max_tokens" in payload:
        # Convert "max_tokens" to "max_completion_tokens" for all o-series models
        payload["max_completion_tokens"] = payload["max_tokens"]
        del payload["max_tokens"]

    # Handle system role conversion based on model type
    if payload["messages"][0]["role"] == "system":
        model_lower = payload["model"].lower()
        # Legacy models use "user" role instead of "system"
        if model_lower.startswith("o1-mini") or model_lower.startswith("o1-preview"):
            payload["messages"][0]["role"] = "user"
        else:
            payload["messages"][0]["role"] = "developer"

    return payload


##########################################
#
# API routes
#
##########################################

router = APIRouter()


@router.get("/config")
async def get_config(request: Request, user=Depends(get_admin_user)):
    return {
        "ENABLE_OPENAI_API": request.app.state.config.ENABLE_OPENAI_API,
        "OPENAI_API_BASE_URLS": request.app.state.config.OPENAI_API_BASE_URLS,
        "OPENAI_API_KEYS": request.app.state.config.OPENAI_API_KEYS,
        "OPENAI_API_CONFIGS": request.app.state.config.OPENAI_API_CONFIGS,
    }


class OpenAIConfigForm(BaseModel):
    ENABLE_OPENAI_API: Optional[bool] = None
    OPENAI_API_BASE_URLS: list[str]
    OPENAI_API_KEYS: list[str]
    OPENAI_API_CONFIGS: dict


@router.post("/config/update")
async def update_config(
    request: Request, form_data: OpenAIConfigForm, user=Depends(get_admin_user)
):
    # Phase 2d — refuse to persist a NEWLY-ADDED unreachable URL.
    # Existing-but-now-broken URLs in the list are not blocking (the
    # operator may be editing an unrelated field). The registry sees both.
    currently_persisted = request.app.state.config.OPENAI_API_BASE_URLS or []
    try:
        assert_newly_added_urls_reachable(
            submitted=form_data.OPENAI_API_BASE_URLS,
            currently_persisted=currently_persisted,
            capability="openai/list_models",
        )
    except EndpointUnreachable as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "message": str(exc),
                "url": exc.url,
                "capability": exc.capability,
                "suggestion": "Verify the URL is correct and the server is running, then re-save.",
            },
        ) from exc

    request.app.state.config.ENABLE_OPENAI_API = form_data.ENABLE_OPENAI_API
    request.app.state.config.OPENAI_API_BASE_URLS = form_data.OPENAI_API_BASE_URLS
    request.app.state.config.OPENAI_API_KEYS = form_data.OPENAI_API_KEYS

    # Check if API KEYS length is same than API URLS length
    if len(request.app.state.config.OPENAI_API_KEYS) != len(
        request.app.state.config.OPENAI_API_BASE_URLS
    ):
        if len(request.app.state.config.OPENAI_API_KEYS) > len(
            request.app.state.config.OPENAI_API_BASE_URLS
        ):
            request.app.state.config.OPENAI_API_KEYS = (
                request.app.state.config.OPENAI_API_KEYS[
                    : len(request.app.state.config.OPENAI_API_BASE_URLS)
                ]
            )
        else:
            request.app.state.config.OPENAI_API_KEYS += [""] * (
                len(request.app.state.config.OPENAI_API_BASE_URLS)
                - len(request.app.state.config.OPENAI_API_KEYS)
            )

    request.app.state.config.OPENAI_API_CONFIGS = form_data.OPENAI_API_CONFIGS

    # Remove the API configs that are not in the API URLS
    keys = list(map(str, range(len(request.app.state.config.OPENAI_API_BASE_URLS))))
    request.app.state.config.OPENAI_API_CONFIGS = {
        key: value
        for key, value in request.app.state.config.OPENAI_API_CONFIGS.items()
        if key in keys
    }

    # The connection list just changed, so the cached provider models are wrong.
    # Imported here, not at module scope: utils.models imports this router, so a
    # top-level import would close the cycle.
    from sage_is_ai.utils.models import invalidate_base_models_cache

    invalidate_base_models_cache(request)

    return {
        "ENABLE_OPENAI_API": request.app.state.config.ENABLE_OPENAI_API,
        "OPENAI_API_BASE_URLS": request.app.state.config.OPENAI_API_BASE_URLS,
        "OPENAI_API_KEYS": request.app.state.config.OPENAI_API_KEYS,
        "OPENAI_API_CONFIGS": request.app.state.config.OPENAI_API_CONFIGS,
    }


@router.post("/audio/speech")
async def speech(request: Request, user=Depends(get_verified_user)):
    return await run_in_threadpool(_speech, request, await request.body(), user)


def _speech(request: Request, body: bytes, user) -> FileResponse:
    idx = None
    try:
        idx = request.app.state.config.OPENAI_API_BASE_URLS.index(
            "https://api.openai.com/v1"
        )

        name = hashlib.sha256(body).hexdigest()

        SPEECH_CACHE_DIR = CACHE_DIR / "audio" / "speech"
        SPEECH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        file_path = SPEECH_CACHE_DIR.joinpath(f"{name}.mp3")
        file_body_path = SPEECH_CACHE_DIR.joinpath(f"{name}.json")

        # Check if the file already exists in the cache
        if file_path.is_file():
            return FileResponse(file_path)

        url = request.app.state.config.OPENAI_API_BASE_URLS[idx]

        r = None
        try:
            r = requests.post(
                url=f"{url}/audio/speech",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {request.app.state.config.OPENAI_API_KEYS[idx]}",
                    **(
                        {
                            "HTTP-Referer": "https://sage.is/",
                            "X-Title": "Sage.is AI",
                        }
                        if "openrouter.ai" in url
                        else {}
                    ),
                    **(
                        {
                            "X-Sage-User-Name": quote(user.name, safe=" "),
                            "X-Sage-User-Id": user.id,
                            "X-Sage-User-Email": user.email,
                            "X-Sage-User-Role": user.role,
                        }
                        if ENABLE_FORWARD_USER_INFO_HEADERS
                        else {}
                    ),
                },
                stream=True,
                timeout=60,
            )

            r.raise_for_status()

            # Save the streaming content to a file
            with open(file_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=8192):
                    f.write(chunk)

            with open(file_body_path, "w") as f:
                json.dump(json.loads(body.decode("utf-8")), f)

            # Return the saved file
            return FileResponse(file_path)

        except Exception as e:
            log.exception(e)

            detail = None
            if r is not None:
                try:
                    res = r.json()
                    if "error" in res:
                        detail = f"External: {res['error']}"
                except Exception:
                    detail = f"External: {e}"

            raise HTTPException(
                status_code=r.status_code if r else 500,
                detail=detail if detail else "Sage.is AI: Server Connection Error",
            )

    except ValueError:
        raise HTTPException(status_code=401, detail=ERROR_MESSAGES.OPENAI_NOT_FOUND)


async def get_all_models_responses(request: Request, user: UserModel) -> list:
    if not request.app.state.config.ENABLE_OPENAI_API:
        return []

    # Check if API KEYS length is same than API URLS length
    num_urls = len(request.app.state.config.OPENAI_API_BASE_URLS)
    num_keys = len(request.app.state.config.OPENAI_API_KEYS)

    if num_keys != num_urls:
        # if there are more keys than urls, remove the extra keys
        if num_keys > num_urls:
            new_keys = request.app.state.config.OPENAI_API_KEYS[:num_urls]
            request.app.state.config.OPENAI_API_KEYS = new_keys
        # if there are more urls than keys, add empty keys
        else:
            request.app.state.config.OPENAI_API_KEYS += [""] * (num_urls - num_keys)

    request_tasks = []
    for idx, url in enumerate(request.app.state.config.OPENAI_API_BASE_URLS):
        if (str(idx) not in request.app.state.config.OPENAI_API_CONFIGS) and (
            url not in request.app.state.config.OPENAI_API_CONFIGS  # Legacy support
        ):
            request_tasks.append(
                send_get_request(
                    f"{url}/models",
                    request.app.state.config.OPENAI_API_KEYS[idx],
                    user=user,
                )
            )
        else:
            api_config = request.app.state.config.OPENAI_API_CONFIGS.get(
                str(idx),
                request.app.state.config.OPENAI_API_CONFIGS.get(
                    url, {}
                ),  # Legacy support
            )

            enable = api_config.get("enable", True)
            model_ids = api_config.get("model_ids", [])

            if enable:
                if len(model_ids) == 0:
                    request_tasks.append(
                        send_get_request(
                            f"{url}/models",
                            request.app.state.config.OPENAI_API_KEYS[idx],
                            user=user,
                        )
                    )
                else:
                    model_list = {
                        "object": "list",
                        "data": [
                            {
                                "id": model_id,
                                "name": model_id,
                                "owned_by": "openai",
                                "openai": {"id": model_id},
                                "urlIdx": idx,
                            }
                            for model_id in model_ids
                        ],
                    }

                    request_tasks.append(
                        asyncio.ensure_future(asyncio.sleep(0, model_list))
                    )
            else:
                request_tasks.append(asyncio.ensure_future(asyncio.sleep(0, None)))

    responses = await asyncio.gather(*request_tasks)

    for idx, response in enumerate(responses):
        if response:
            url = request.app.state.config.OPENAI_API_BASE_URLS[idx]
            api_config = request.app.state.config.OPENAI_API_CONFIGS.get(
                str(idx),
                request.app.state.config.OPENAI_API_CONFIGS.get(
                    url, {}
                ),  # Legacy support
            )

            connection_type = api_config.get("connection_type", "external")
            prefix_id = api_config.get("prefix_id", None)
            tags = api_config.get("tags", [])

            for model in (
                response if isinstance(response, list) else response.get("data", [])
            ):
                if prefix_id:
                    model["id"] = f"{prefix_id}.{model['id']}"

                if tags:
                    model["tags"] = tags

                if connection_type:
                    model["connection_type"] = connection_type

    log.debug(f"get_all_models:responses() {responses}")
    return responses


async def _get_hidden_connection_models(
    request: Request, user: UserModel
) -> list[dict]:
    """Fetch model lists from try.sage hidden connections and return flat
    model dicts ready to merge into ``get_all_models``.

    Each returned model carries:
      - ``_try_sage_hidden_id`` — the hidden connection's stable ID, used
        by the dispatch resolver to recover URL/key.
      - ``urlIdx = -1`` — sentinel that this model is NOT indexable into
        OPENAI_API_BASE_URLS. Any code that still tries will IndexError
        loudly rather than silently routing to the wrong provider.

    The model list is then filtered to ``TRY_SAGE_LLM_MODELS`` (allowlist
    enforced at the union point so a non-trial model ID cannot be called
    even if the upstream provider technically serves it).
    """
    hidden_connections = get_hidden_connections(request.app)
    if not hidden_connections:
        return []

    # One model-list fetch per hidden connection. In practice there is
    # exactly one, but we keep this loop generic so future trial flavors
    # (e.g., one connection per region) work without refactor.
    fetch_tasks = [
        send_get_request(
            f"{conn['url']}/models",
            conn.get("key"),
            user=user,
        )
        for conn in hidden_connections
    ]
    responses = await asyncio.gather(*fetch_tasks)

    merged: list[dict] = []
    for conn, response in zip(hidden_connections, responses):
        if not response:
            log.warning(
                "try.sage hidden connection %s returned no models (auth or network issue).",
                conn.get("id"),
            )
            continue
        raw_models = (
            response if isinstance(response, list) else response.get("data") or []
        )
        if not isinstance(raw_models, list):
            continue

        for model in raw_models:
            if not isinstance(model, dict):
                continue
            model_id = model.get("id") or model.get("name")
            if not model_id:
                continue
            merged.append(
                {
                    **model,
                    "id": model_id,
                    "name": model.get("name", model_id),
                    "owned_by": "openai",
                    "connection_type": "external",
                    # Sentinel — see docstring. Dispatch sites resolve via
                    # _try_sage_hidden_id, never index OPENAI_API_BASE_URLS.
                    "urlIdx": -1,
                    "_try_sage_hidden_id": conn["id"],
                }
            )

        # Apply the model allowlist on a per-connection basis so models
        # not in TRY_SAGE_LLM_MODELS are removed even though the upstream
        # provider returned them. Models from OTHER hidden connections
        # (or non-hidden) pass through filter_models_to_allowlist.
        merged = filter_models_to_allowlist(merged, conn["id"])

    return merged


async def get_filtered_models(models, user):
    # Filter models based on user access control
    filtered_models = []
    for model in models.get("data", []):
        model_info = Models.get_model_by_id(model["id"])
        if model_info:
            if user.id == model_info.user_id or has_access(
                user.id, type="read", access_control=model_info.access_control
            ):
                filtered_models.append(model)
    return filtered_models


@cached(ttl=MODELS_CACHE_TTL)
async def get_all_models(request: Request, user: UserModel) -> dict[str, list]:
    log.info("get_all_models()")

    # Note: when ENABLE_OPENAI_API is False we still want hidden try.sage
    # connections to surface (the trial deployment may run with the public
    # OpenAI surface disabled, relying entirely on the hidden connection).
    # We short-circuit only when there are also no hidden connections.
    if not request.app.state.config.ENABLE_OPENAI_API:
        hidden_only = await _get_hidden_connection_models(request, user=user)
        request.app.state.OPENAI_MODELS = {model["id"]: model for model in hidden_only}
        return {"data": hidden_only}

    responses = await get_all_models_responses(request, user=user)

    def extract_data(response):
        if response and "data" in response:
            return response["data"]
        if isinstance(response, list):
            return response
        return None

    def merge_models_lists(model_lists):
        log.debug(f"merge_models_lists {model_lists}")
        merged_list = []

        for idx, models in enumerate(model_lists):
            if models is not None and "error" not in models:
                merged_list.extend(
                    [
                        {
                            **model,
                            "name": model.get("name", model["id"]),
                            "owned_by": "openai",
                            "connection_type": model.get("connection_type", "external"),
                            "urlIdx": idx,
                        }
                        for model in models
                        if (model.get("id") or model.get("name"))
                        and (
                            "api.openai.com"
                            not in request.app.state.config.OPENAI_API_BASE_URLS[idx]
                            or not any(
                                name in model["id"]
                                for name in [
                                    "babbage",
                                    "dall-e",
                                    "davinci",
                                    "embedding",
                                    "tts",
                                    "whisper",
                                ]
                            )
                        )
                    ]
                )

        return merged_list

    models = {"data": merge_models_lists(map(extract_data, responses))}

    # try.sage trial mode: union the hidden connection's models into the
    # public list. They carry _try_sage_hidden_id so dispatch sites route
    # them back through the hidden registry (not OPENAI_API_BASE_URLS).
    # Already filtered to TRY_SAGE_LLM_MODELS inside the helper.
    hidden_models = await _get_hidden_connection_models(request, user=user)
    if hidden_models:
        models["data"].extend(hidden_models)

    log.debug(f"models: {models}")

    request.app.state.OPENAI_MODELS = {model["id"]: model for model in models["data"]}
    return models


@router.get("/models")
@router.get("/models/{url_idx}")
async def get_models(
    request: Request, url_idx: Optional[int] = None, user=Depends(get_verified_user)
):
    models = {
        "data": [],
    }

    if url_idx is None:
        models = await get_all_models(request, user=user)
    else:
        url = request.app.state.config.OPENAI_API_BASE_URLS[url_idx]
        key = request.app.state.config.OPENAI_API_KEYS[url_idx]

        api_config = request.app.state.config.OPENAI_API_CONFIGS.get(
            str(url_idx),
            request.app.state.config.OPENAI_API_CONFIGS.get(url, {}),  # Legacy support
        )

        r = None
        async with aiohttp.ClientSession(
            trust_env=True,
            timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST),
        ) as session:
            try:
                headers = {
                    "Content-Type": "application/json",
                    **(
                        {
                            "X-Sage-User-Name": quote(user.name, safe=" "),
                            "X-Sage-User-Id": user.id,
                            "X-Sage-User-Email": user.email,
                            "X-Sage-User-Role": user.role,
                        }
                        if ENABLE_FORWARD_USER_INFO_HEADERS
                        else {}
                    ),
                }

                if api_config.get("azure", False):
                    models = {
                        "data": api_config.get("model_ids", []) or [],
                        "object": "list",
                    }
                else:
                    headers["Authorization"] = f"Bearer {key}"

                    async with session.get(
                        f"{url}/models",
                        headers=headers,
                        ssl=AIOHTTP_CLIENT_SESSION_SSL,
                    ) as r:
                        if r.status != 200:
                            # Extract response error details if available
                            error_detail = f"HTTP Error: {r.status}"
                            res = await r.json()
                            if "error" in res:
                                error_detail = f"External Error: {res['error']}"
                            raise Exception(error_detail)

                        response_data = await r.json()

                        # Check if we're calling OpenAI Compatible API based on the URL
                        if "api.openai.com" in url:
                            # Filter models according to the specified conditions
                            response_data["data"] = [
                                model
                                for model in response_data.get("data", [])
                                if not any(
                                    name in model["id"]
                                    for name in [
                                        "babbage",
                                        "dall-e",
                                        "davinci",
                                        "embedding",
                                        "tts",
                                        "whisper",
                                    ]
                                )
                            ]

                        models = response_data
                        endpoint_health.record_success(
                            url, capability="openai/list_models"
                        )
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                # Network-class failure: surface via the boundary handler
                # so the operator gets a structured 503 with a fix-pointer
                # to /admin/diagnostics naming the unreachable URL.
                log.exception(f"Client error: {str(e)}")
                endpoint_health.record_failure(url, e, capability="openai/list_models")
                raise EndpointUnreachable(
                    url, underlying=e, capability="openai/list_models"
                ) from e
            except Exception as e:
                log.exception(f"Unexpected error: {e}")
                error_detail = f"Unexpected error: {str(e)}"
                raise HTTPException(status_code=500, detail=error_detail)

    if is_restricted(user) and not BYPASS_MODEL_ACCESS_CONTROL:
        models["data"] = await get_filtered_models(models, user)

    return models


class ConnectionVerificationForm(BaseModel):
    url: str
    key: str

    config: Optional[dict] = None


@router.post("/verify")
async def verify_connection(
    form_data: ConnectionVerificationForm, user=Depends(get_admin_user)
):
    url = form_data.url
    key = form_data.key

    api_config = form_data.config or {}

    async with aiohttp.ClientSession(
        trust_env=True,
        timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT_MODEL_LIST),
    ) as session:
        try:
            headers = {
                "Content-Type": "application/json",
                **(
                    {
                        "X-Sage-User-Name": quote(user.name, safe=" "),
                        "X-Sage-User-Id": user.id,
                        "X-Sage-User-Email": user.email,
                        "X-Sage-User-Role": user.role,
                    }
                    if ENABLE_FORWARD_USER_INFO_HEADERS
                    else {}
                ),
            }

            if api_config.get("azure", False):
                headers["api-key"] = key
                api_version = api_config.get("api_version", "") or "2023-03-15-preview"

                async with session.get(
                    url=f"{url}/openai/models?api-version={api_version}",
                    headers=headers,
                    ssl=AIOHTTP_CLIENT_SESSION_SSL,
                ) as r:
                    if r.status != 200:
                        # Extract response error details if available
                        error_detail = f"HTTP Error: {r.status}"
                        res = await r.json()
                        if "error" in res:
                            error_detail = f"External Error: {res['error']}"
                        raise Exception(error_detail)

                    response_data = await r.json()
                    endpoint_health.record_success(
                        url, capability="openai/verify_connection"
                    )
                    return response_data
            else:
                headers["Authorization"] = f"Bearer {key}"

                async with session.get(
                    f"{url}/models",
                    headers=headers,
                    ssl=AIOHTTP_CLIENT_SESSION_SSL,
                ) as r:
                    if r.status != 200:
                        # Extract response error details if available
                        error_detail = f"HTTP Error: {r.status}"
                        res = await r.json()
                        if "error" in res:
                            error_detail = f"External Error: {res['error']}"
                        raise Exception(error_detail)

                    response_data = await r.json()
                    endpoint_health.record_success(
                        url, capability="openai/verify_connection"
                    )
                    return response_data

        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            # Network-class failure: surface via the boundary handler.
            # Admin sees a 503 with the bad URL named, instead of a
            # generic 500 they have to dig through container logs for.
            log.exception(f"Client error: {str(e)}")
            endpoint_health.record_failure(
                url, e, capability="openai/verify_connection"
            )
            raise EndpointUnreachable(
                url, underlying=e, capability="openai/verify_connection"
            ) from e
        except Exception as e:
            log.exception(f"Unexpected error: {e}")
            error_detail = f"Unexpected error: {str(e)}"
            raise HTTPException(status_code=500, detail=error_detail)


def get_azure_allowed_params(api_version: str) -> set[str]:
    allowed_params = {
        "messages",
        "temperature",
        "role",
        "content",
        "contentPart",
        "contentPartImage",
        "enhancements",
        "dataSources",
        "n",
        "stream",
        "stop",
        "max_tokens",
        "presence_penalty",
        "frequency_penalty",
        "logit_bias",
        "user",
        "function_call",
        "functions",
        "tools",
        "tool_choice",
        "top_p",
        "log_probs",
        "top_logprobs",
        "response_format",
        "seed",
        "max_completion_tokens",
    }

    try:
        if api_version >= "2024-09-01-preview":
            allowed_params.add("stream_options")
    except ValueError:
        log.debug(
            f"Invalid API version {api_version} for Azure OpenAI. Defaulting to allowed parameters."
        )

    return allowed_params


def convert_to_azure_payload(url, payload: dict, api_version: str):
    model = payload.get("model", "")

    # Filter allowed parameters based on Azure OpenAI Compatible API
    allowed_params = get_azure_allowed_params(api_version)

    # Special handling for o-series models
    if model.startswith("o") and model.endswith("-mini"):
        # Convert max_tokens to max_completion_tokens for o-series models
        if "max_tokens" in payload:
            payload["max_completion_tokens"] = payload["max_tokens"]
            del payload["max_tokens"]

        # Remove temperature if not 1 for o-series models
        if "temperature" in payload and payload["temperature"] != 1:
            log.debug(
                f"Removing temperature parameter for o-series model {model} as only default value (1) is supported"
            )
            del payload["temperature"]

    # Filter out unsupported parameters
    payload = {k: v for k, v in payload.items() if k in allowed_params}

    url = f"{url}/openai/deployments/{model}"
    return url, payload


@router.post("/chat/completions")
async def chat_completions(
    request: Request, form_data: dict, user=Depends(get_verified_user)
):
    """The HTTP route. `bypass_filter` is an argument for server-internal callers
    of generate_chat_completion and is never read from the request."""
    return await generate_chat_completion(request, form_data, user)


async def generate_chat_completion(
    request: Request,
    form_data: dict,
    user,
    bypass_filter: bool = False,
):
    if BYPASS_MODEL_ACCESS_CONTROL:
        bypass_filter = True

    payload = {**form_data}
    metadata = payload.pop("metadata", None)

    model_id = form_data.get("model")
    model_info = Models.get_model_by_id(model_id)

    # Check model info and override the payload
    if model_info:
        if model_info.base_model_id:
            payload["model"] = model_info.base_model_id
            model_id = model_info.base_model_id

        params = model_info.params.model_dump()

        if params:
            system = params.pop("system", None)

            payload = apply_model_params_to_body_openai(params, payload)
            payload = apply_model_system_prompt_to_body(system, payload, metadata, user)
            # The system prompt arrives after the privacy filter ran on the
            # messages, with the user's name and location filled in: it goes
            # through the same request mapper before anything leaves.
            if getattr(request.state, "privacy_active", False):
                from sage_is_ai.privacy import hooks as privacy_hooks

                payload = privacy_hooks.outbound_system(request, payload)

        # Check if user has access to the model
        if not bypass_filter and is_restricted(user):
            if not (
                user.id == model_info.user_id
                or has_access(
                    user.id, type="read", access_control=model_info.access_control
                )
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Model not found",
                )
    elif not bypass_filter:
        if user.role != "admin":
            raise HTTPException(
                status_code=403,
                detail="Model not found",
            )

    await get_all_models(request, user=user)
    model = request.app.state.OPENAI_MODELS.get(model_id)
    if not model:
        raise HTTPException(
            status_code=404,
            detail="Model not found",
        )

    # Resolve URL / key / api_config in one place — handles both
    # admin-managed connections (via OPENAI_API_BASE_URLS[idx]) and
    # try.sage hidden connections (via the in-memory registry). Hidden
    # connections never appear in the public lists, so direct indexing
    # would IndexError; the resolver routes them through the registry.
    url, key, api_config = _resolve_inference_endpoint(request, model)

    prefix_id = api_config.get("prefix_id", None)
    if prefix_id:
        payload["model"] = payload["model"].replace(f"{prefix_id}.", "")

    # Add user info to the payload if the model is a pipeline
    if "pipeline" in model and model.get("pipeline"):
        from sage_is_ai.privacy import insist

        insist.stop(request, "a pipeline is told who is asking")
        payload["user"] = {
            "name": user.name,
            "id": user.id,
            "email": user.email,
            "role": user.role,
        }

    # Check if model is from "o" series
    is_o_series = payload["model"].lower().startswith(("o1", "o3", "o4"))
    if is_o_series:
        payload = openai_o_series_handler(payload)
    elif "api.openai.com" not in url:
        # Remove "max_completion_tokens" from the payload for backward compatibility
        if "max_completion_tokens" in payload:
            payload["max_tokens"] = payload["max_completion_tokens"]
            del payload["max_completion_tokens"]

    if "max_tokens" in payload and "max_completion_tokens" in payload:
        del payload["max_tokens"]

    # Convert the modified body back to JSON
    if "logit_bias" in payload:
        payload["logit_bias"] = json.loads(
            convert_logit_bias_input_to_json(payload["logit_bias"])
        )

    headers = {
        "Content-Type": "application/json",
        **(
            {
                "HTTP-Referer": "https://sage.is/",
                "X-Title": "Sage.is AI",
            }
            if "openrouter.ai" in url
            else {}
        ),
        **(
            {
                "X-Sage-User-Name": quote(user.name, safe=" "),
                "X-Sage-User-Id": user.id,
                "X-Sage-User-Email": user.email,
                "X-Sage-User-Role": user.role,
                **(
                    {"X-Sage-Chat-Id": metadata.get("chat_id")}
                    if metadata and metadata.get("chat_id")
                    else {}
                ),
            }
            if ENABLE_FORWARD_USER_INFO_HEADERS
            else {}
        ),
    }

    if api_config.get("azure", False):
        api_version = api_config.get("api_version", "2023-03-15-preview")
        request_url, payload = convert_to_azure_payload(url, payload, api_version)
        headers["api-key"] = key
        headers["api-version"] = api_version
        request_url = f"{request_url}/chat/completions?api-version={api_version}"
    else:
        request_url = f"{url}/chat/completions"
        headers["Authorization"] = f"Bearer {key}"

    payload = json.dumps(payload)

    r = None
    session = None
    streaming = False
    response = None

    try:
        session = aiohttp.ClientSession(
            trust_env=True, timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT)
        )

        r = await session.request(
            method="POST",
            url=request_url,
            data=payload,
            headers=headers,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        )

        # Check if response is SSE
        if "text/event-stream" in r.headers.get("Content-Type", ""):
            streaming = True
            return StreamingResponse(
                r.content,
                status_code=r.status,
                headers=dict(r.headers),
                background=BackgroundTask(
                    cleanup_response, response=r, session=session
                ),
            )
        else:
            try:
                response = await r.json()
            except Exception as e:
                log.error(e)
                response = await r.text()

            r.raise_for_status()
            return response
    except Exception as e:
        log.exception(e)

        detail = None
        if isinstance(response, dict):
            if "error" in response:
                detail = f"{response['error']['message'] if 'message' in response['error'] else response['error']}"
        elif isinstance(response, str):
            detail = response

        raise HTTPException(
            status_code=r.status if r else 500,
            detail=detail if detail else "Sage.is AI: Server Connection Error",
        )
    finally:
        if not streaming:
            await cleanup_response(r, session)


async def embeddings(request: Request, form_data: dict, user):
    """
    Calls the embeddings endpoint for OpenAI-compatible providers.

    Args:
        request (Request): The FastAPI request context.
        form_data (dict): OpenAI-compatible embeddings payload.
        user (UserModel): The authenticated user.

    Returns:
        dict: OpenAI-compatible embeddings response.
    """
    # Prepare payload/body
    body = json.dumps(form_data)
    # Find correct backend url/key based on model — handles both
    # admin-managed and try.sage hidden connections through the resolver.
    await get_all_models(request, user=user)
    model_id = form_data.get("model")
    models = request.app.state.OPENAI_MODELS
    model = models.get(model_id) if model_id else None
    if model is None:
        # Fall back to the first public connection — preserves the
        # original "idx = 0" behavior when an unrecognized model_id is
        # passed (some upstream callers rely on this).
        url = request.app.state.config.OPENAI_API_BASE_URLS[0]
        key = request.app.state.config.OPENAI_API_KEYS[0]
    else:
        url, key, _ = _resolve_inference_endpoint(request, model)
    r = None
    session = None
    streaming = False
    try:
        session = aiohttp.ClientSession(trust_env=True)
        r = await session.request(
            method="POST",
            url=f"{url}/embeddings",
            data=body,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                **(
                    {
                        "X-Sage-User-Name": quote(user.name, safe=" "),
                        "X-Sage-User-Id": user.id,
                        "X-Sage-User-Email": user.email,
                        "X-Sage-User-Role": user.role,
                    }
                    if ENABLE_FORWARD_USER_INFO_HEADERS and user
                    else {}
                ),
            },
        )
        r.raise_for_status()
        if "text/event-stream" in r.headers.get("Content-Type", ""):
            streaming = True
            return StreamingResponse(
                r.content,
                status_code=r.status,
                headers=dict(r.headers),
                background=BackgroundTask(
                    cleanup_response, response=r, session=session
                ),
            )
        else:
            response_data = await r.json()
            return response_data
    except Exception as e:
        log.exception(e)
        detail = None
        if r is not None:
            try:
                res = await r.json()
                if "error" in res:
                    detail = f"External: {res['error']['message'] if 'message' in res['error'] else res['error']}"
            except Exception:
                detail = f"External: {e}"
        raise HTTPException(
            status_code=r.status if r else 500,
            detail=detail if detail else "Sage.is AI: Server Connection Error",
        )
    finally:
        if not streaming:
            await cleanup_response(r, session)


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy(path: str, request: Request, user=Depends(get_verified_user)):
    """
    Deprecated: proxy all requests to OpenAI Compatible API

    It forwards any path to connection 0 with that connection's key, past the
    privacy filter and model access control. The SPA's own API modules
    (app/src/lib/apis/openai/index.ts) call only routes this router declares,
    and docs/api-server.md documents no raw /openai path, so there is no
    path to allow a non-admin: each such request answers 404 and is logged.
    """
    if is_restricted(user):
        log.warning(
            f"raw /openai/{path} ({request.method}) refused: user {user.id} has role {user.role}"
        )
        raise HTTPException(status_code=404, detail="Not Found")

    body = await request.body()

    idx = 0
    url = request.app.state.config.OPENAI_API_BASE_URLS[idx]
    key = request.app.state.config.OPENAI_API_KEYS[idx]
    api_config = request.app.state.config.OPENAI_API_CONFIGS.get(
        str(idx),
        request.app.state.config.OPENAI_API_CONFIGS.get(
            request.app.state.config.OPENAI_API_BASE_URLS[idx], {}
        ),  # Legacy support
    )

    r = None
    session = None
    streaming = False

    try:
        headers = {
            "Content-Type": "application/json",
            **(
                {
                    "X-Sage-User-Name": quote(user.name, safe=" "),
                    "X-Sage-User-Id": user.id,
                    "X-Sage-User-Email": user.email,
                    "X-Sage-User-Role": user.role,
                }
                if ENABLE_FORWARD_USER_INFO_HEADERS
                else {}
            ),
        }

        if api_config.get("azure", False):
            api_version = api_config.get("api_version", "2023-03-15-preview")
            headers["api-key"] = key
            headers["api-version"] = api_version

            payload = json.loads(body)
            url, payload = convert_to_azure_payload(url, payload, api_version)
            body = json.dumps(payload).encode()

            request_url = f"{url}/{path}?api-version={api_version}"
        else:
            headers["Authorization"] = f"Bearer {key}"
            request_url = f"{url}/{path}"

        session = aiohttp.ClientSession(trust_env=True)
        r = await session.request(
            method=request.method,
            url=request_url,
            data=body,
            headers=headers,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        )
        r.raise_for_status()

        # Check if response is SSE
        if "text/event-stream" in r.headers.get("Content-Type", ""):
            streaming = True
            return StreamingResponse(
                r.content,
                status_code=r.status,
                headers=dict(r.headers),
                background=BackgroundTask(
                    cleanup_response, response=r, session=session
                ),
            )
        else:
            response_data = await r.json()
            return response_data

    except Exception as e:
        log.exception(e)

        detail = None
        if r is not None:
            try:
                res = await r.json()
                log.error(res)
                if "error" in res:
                    detail = f"External: {res['error']['message'] if 'message' in res['error'] else res['error']}"
            except Exception:
                detail = f"External: {e}"
        raise HTTPException(
            status_code=r.status if r else 500,
            detail=detail if detail else "Sage.is AI: Server Connection Error",
        )
    finally:
        if not streaming:
            await cleanup_response(r, session)
