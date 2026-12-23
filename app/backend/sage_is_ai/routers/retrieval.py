import json
import logging
import os
import shutil
import asyncio
import subprocess
import threading


import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from typing import List, Optional

from fastapi import (
    Depends,
    HTTPException,
    Request,
    status,
    APIRouter,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
import tiktoken


# Text splitters ride the rag-loaders Sprig™ (langchain + langchain-community
# leave the base rootstock; langchain_core stays — it is the interface layer
# Document/BaseLoader/BaseRetriever that the rest of the codebase subclasses).
try:
    from langchain.text_splitter import (
        RecursiveCharacterTextSplitter,
        TokenTextSplitter,
    )
    from langchain_text_splitters import MarkdownHeaderTextSplitter
except ModuleNotFoundError:
    RecursiveCharacterTextSplitter = TokenTextSplitter = None
    MarkdownHeaderTextSplitter = None
from langchain_core.documents import Document


def _require_text_splitters():
    """Re-attempt the splitter imports at call time so a freshly grafted
    rag-loaders Sprig™ works without a restart (overlay dir is on sys.path
    from boot). invalidate_caches() is load-bearing: sprig tars are packed
    with a fixed --mtime, so extraction leaves the overlay dir's mtime
    unchanged and FileFinder would otherwise serve its stale boot-time
    listing forever."""
    global RecursiveCharacterTextSplitter, TokenTextSplitter
    global MarkdownHeaderTextSplitter
    if RecursiveCharacterTextSplitter is None:
        import importlib

        importlib.invalidate_caches()
        try:
            from langchain.text_splitter import (
                RecursiveCharacterTextSplitter as _rc,
                TokenTextSplitter as _tk,
            )
            from langchain_text_splitters import MarkdownHeaderTextSplitter as _md
        except ModuleNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Document reading is not set up yet: an admin grafts the "
                    "rag-loaders Sprig™ in Admin → Sprigs."
                ),
            )
        RecursiveCharacterTextSplitter, TokenTextSplitter = _rc, _tk
        MarkdownHeaderTextSplitter = _md


from sage_is_ai.models.files import FileModel, Files
from sage_is_ai.models.knowledge import Knowledges
from sage_is_ai.storage.provider import Storage


from sage_is_ai.retrieval.vector import factory

# Document loaders
from sage_is_ai.retrieval.loaders.main import Loader
from sage_is_ai.retrieval.processors.ai_parser import (
    ai_parse_content,
    DEFAULT_AI_PARSE_PROMPT,
)
from sage_is_ai.retrieval.loaders.youtube import YoutubeLoader

from sage_is_ai.retrieval.web.utils import get_web_loader

from sage_is_ai.retrieval.utils import (
    can_read_collection,
    can_write_collection,
    file_allows,
    get_embedding_function,
    get_reranking_function,
    get_model_path,
    query_collection,
    query_collection_with_hybrid_search,
    query_doc,
    query_doc_with_hybrid_search,
)
from sage_is_ai.utils.misc import (
    calculate_sha256_string,
)
from sage_is_ai.utils.auth import get_admin_user, get_verified_user

from sage_is_ai.diagnostics import EndpointUnreachable

from sage_is_ai.config import (
    ENV,
    VECTOR_DB,
    RAG_EMBEDDING_MODEL_TRUST_REMOTE_CODE,
    RAG_RERANKING_MODEL_TRUST_REMOTE_CODE,
    UPLOAD_DIR,
    RAG_EMBEDDING_CONTENT_PREFIX,
    RAG_EMBEDDING_QUERY_PREFIX,
)
from sage_is_ai.env import (
    SRC_LOG_LEVELS,
    DEVICE_TYPE,
    DOCKER,
    SENTENCE_TRANSFORMERS_BACKEND,
    SENTENCE_TRANSFORMERS_MODEL_KWARGS,
    SENTENCE_TRANSFORMERS_CROSS_ENCODER_BACKEND,
    SENTENCE_TRANSFORMERS_CROSS_ENCODER_MODEL_KWARGS,
)

from sage_is_ai.constants import ERROR_MESSAGES

log = logging.getLogger(__name__)
log.setLevel(SRC_LOG_LEVELS["RAG"])

##########################################
#
# Utility functions
#
##########################################


def get_ef(
    engine: str,
    embedding_model: str,
    auto_update: bool = False,
):
    ef = None
    if engine == "chroma":
        # ChromaDB ships a bundled ONNX-runtime embedding function
        # (all-MiniLM-L6-v2). Picking this engine avoids the heavy
        # torch + sentence-transformers stack that the AI Engine
        # wizard otherwise installs at runtime, and is the default
        # for try.sage trial mode where the seeded KBs need to
        # ingest on first boot without an ~1GB image bloat. The
        # ONNX weights download lazily into the data volume on first
        # call (~80MB), so subsequent boots are fast.
        try:
            from chromadb.utils.embedding_functions import (
                DefaultEmbeddingFunction,
            )

            ef = DefaultEmbeddingFunction()
        except Exception as e:
            log.error(f"Error loading chromadb DefaultEmbeddingFunction: {e}")
    elif embedding_model and engine == "":
        from sentence_transformers import SentenceTransformer

        try:
            ef = SentenceTransformer(
                get_model_path(embedding_model, auto_update),
                device=DEVICE_TYPE,
                trust_remote_code=RAG_EMBEDDING_MODEL_TRUST_REMOTE_CODE,
                backend=SENTENCE_TRANSFORMERS_BACKEND,
                model_kwargs=SENTENCE_TRANSFORMERS_MODEL_KWARGS,
            )
        except Exception as e:
            log.error(f"Error loading SentenceTransformer: {e}")

    return ef


def get_rf(
    engine: str = "",
    reranking_model: Optional[str] = None,
    external_reranker_url: str = "",
    external_reranker_api_key: str = "",
    auto_update: bool = False,
):
    rf = None
    if reranking_model:
        if any(model in reranking_model for model in ["jinaai/jina-colbert-v2"]):
            try:
                from sage_is_ai.retrieval.models.colbert import ColBERT

                rf = ColBERT(
                    get_model_path(reranking_model, auto_update),
                    env="docker" if DOCKER else None,
                )

            except Exception as e:
                log.error(f"ColBERT: {e}")
                raise Exception(ERROR_MESSAGES.DEFAULT(e))
        else:
            if engine == "external":
                try:
                    from sage_is_ai.retrieval.models.external import ExternalReranker

                    rf = ExternalReranker(
                        url=external_reranker_url,
                        api_key=external_reranker_api_key,
                        model=reranking_model,
                    )
                except Exception as e:
                    log.error(f"ExternalReranking: {e}")
                    raise Exception(ERROR_MESSAGES.DEFAULT(e))
            else:
                import sentence_transformers

                try:
                    rf = sentence_transformers.CrossEncoder(
                        get_model_path(reranking_model, auto_update),
                        device=DEVICE_TYPE,
                        trust_remote_code=RAG_RERANKING_MODEL_TRUST_REMOTE_CODE,
                        backend=SENTENCE_TRANSFORMERS_CROSS_ENCODER_BACKEND,
                        model_kwargs=SENTENCE_TRANSFORMERS_CROSS_ENCODER_MODEL_KWARGS,
                    )
                except Exception as e:
                    log.error(f"CrossEncoder: {e}")
                    raise Exception(ERROR_MESSAGES.DEFAULT("CrossEncoder error"))

    return rf


##########################################
#
# API routes
#
##########################################


router = APIRouter()


class CollectionNameForm(BaseModel):
    collection_name: Optional[str] = None


class ProcessUrlForm(CollectionNameForm):
    url: str


class SearchForm(BaseModel):
    queries: List[str]


@router.get("/")
async def get_status(request: Request):
    return {
        "status": True,
        "chunk_size": request.app.state.config.CHUNK_SIZE,
        "chunk_overlap": request.app.state.config.CHUNK_OVERLAP,
        "template": request.app.state.config.RAG_TEMPLATE,
        "embedding_engine": request.app.state.config.RAG_EMBEDDING_ENGINE,
        "embedding_model": request.app.state.config.RAG_EMBEDDING_MODEL,
        "reranking_model": request.app.state.config.RAG_RERANKING_MODEL,
        "embedding_batch_size": request.app.state.config.RAG_EMBEDDING_BATCH_SIZE,
    }


@router.get("/embedding")
async def get_embedding_config(request: Request, user=Depends(get_admin_user)):
    return {
        "status": True,
        "embedding_engine": request.app.state.config.RAG_EMBEDDING_ENGINE,
        "embedding_model": request.app.state.config.RAG_EMBEDDING_MODEL,
        "embedding_batch_size": request.app.state.config.RAG_EMBEDDING_BATCH_SIZE,
        "openai_config": {
            "url": request.app.state.config.RAG_OPENAI_API_BASE_URL,
            "key": request.app.state.config.RAG_OPENAI_API_KEY,
        },
        "ollama_config": {
            "url": request.app.state.config.RAG_OLLAMA_BASE_URL,
            "key": request.app.state.config.RAG_OLLAMA_API_KEY,
        },
        "azure_openai_config": {
            "url": request.app.state.config.RAG_AZURE_OPENAI_BASE_URL,
            "key": request.app.state.config.RAG_AZURE_OPENAI_API_KEY,
            "version": request.app.state.config.RAG_AZURE_OPENAI_API_VERSION,
        },
    }


class OpenAIConfigForm(BaseModel):
    url: str
    key: str


class OllamaConfigForm(BaseModel):
    url: str
    key: str


class AzureOpenAIConfigForm(BaseModel):
    url: str
    key: str
    version: str


class EmbeddingModelUpdateForm(BaseModel):
    openai_config: Optional[OpenAIConfigForm] = None
    ollama_config: Optional[OllamaConfigForm] = None
    azure_openai_config: Optional[AzureOpenAIConfigForm] = None
    embedding_engine: str
    embedding_model: str
    embedding_batch_size: Optional[int] = 1


@router.post("/embedding/update")
async def update_embedding_config(
    request: Request, form_data: EmbeddingModelUpdateForm, user=Depends(get_admin_user)
):
    log.info(
        f"Updating embedding model: {request.app.state.config.RAG_EMBEDDING_MODEL} to {form_data.embedding_model}"
    )
    try:
        request.app.state.config.RAG_EMBEDDING_ENGINE = form_data.embedding_engine
        request.app.state.config.RAG_EMBEDDING_MODEL = form_data.embedding_model

        if request.app.state.config.RAG_EMBEDDING_ENGINE in [
            "ollama",
            "openai",
            "azure_openai",
        ]:
            if form_data.openai_config is not None:
                request.app.state.config.RAG_OPENAI_API_BASE_URL = (
                    form_data.openai_config.url
                )
                request.app.state.config.RAG_OPENAI_API_KEY = (
                    form_data.openai_config.key
                )

            if form_data.ollama_config is not None:
                request.app.state.config.RAG_OLLAMA_BASE_URL = (
                    form_data.ollama_config.url
                )
                request.app.state.config.RAG_OLLAMA_API_KEY = (
                    form_data.ollama_config.key
                )

            if form_data.azure_openai_config is not None:
                request.app.state.config.RAG_AZURE_OPENAI_BASE_URL = (
                    form_data.azure_openai_config.url
                )
                request.app.state.config.RAG_AZURE_OPENAI_API_KEY = (
                    form_data.azure_openai_config.key
                )
                request.app.state.config.RAG_AZURE_OPENAI_API_VERSION = (
                    form_data.azure_openai_config.version
                )

            request.app.state.config.RAG_EMBEDDING_BATCH_SIZE = (
                form_data.embedding_batch_size
            )

        request.app.state.ef = get_ef(
            request.app.state.config.RAG_EMBEDDING_ENGINE,
            request.app.state.config.RAG_EMBEDDING_MODEL,
        )

        request.app.state.EMBEDDING_FUNCTION = get_embedding_function(
            request.app.state.config.RAG_EMBEDDING_ENGINE,
            request.app.state.config.RAG_EMBEDDING_MODEL,
            request.app.state.ef,
            (
                request.app.state.config.RAG_OPENAI_API_BASE_URL
                if request.app.state.config.RAG_EMBEDDING_ENGINE == "openai"
                else (
                    request.app.state.config.RAG_OLLAMA_BASE_URL
                    if request.app.state.config.RAG_EMBEDDING_ENGINE == "ollama"
                    else request.app.state.config.RAG_AZURE_OPENAI_BASE_URL
                )
            ),
            (
                request.app.state.config.RAG_OPENAI_API_KEY
                if request.app.state.config.RAG_EMBEDDING_ENGINE == "openai"
                else (
                    request.app.state.config.RAG_OLLAMA_API_KEY
                    if request.app.state.config.RAG_EMBEDDING_ENGINE == "ollama"
                    else request.app.state.config.RAG_AZURE_OPENAI_API_KEY
                )
            ),
            request.app.state.config.RAG_EMBEDDING_BATCH_SIZE,
            azure_api_version=(
                request.app.state.config.RAG_AZURE_OPENAI_API_VERSION
                if request.app.state.config.RAG_EMBEDDING_ENGINE == "azure_openai"
                else None
            ),
        )

        return {
            "status": True,
            "embedding_engine": request.app.state.config.RAG_EMBEDDING_ENGINE,
            "embedding_model": request.app.state.config.RAG_EMBEDDING_MODEL,
            "embedding_batch_size": request.app.state.config.RAG_EMBEDDING_BATCH_SIZE,
            "openai_config": {
                "url": request.app.state.config.RAG_OPENAI_API_BASE_URL,
                "key": request.app.state.config.RAG_OPENAI_API_KEY,
            },
            "ollama_config": {
                "url": request.app.state.config.RAG_OLLAMA_BASE_URL,
                "key": request.app.state.config.RAG_OLLAMA_API_KEY,
            },
            "azure_openai_config": {
                "url": request.app.state.config.RAG_AZURE_OPENAI_BASE_URL,
                "key": request.app.state.config.RAG_AZURE_OPENAI_API_KEY,
                "version": request.app.state.config.RAG_AZURE_OPENAI_API_VERSION,
            },
        }
    except Exception as e:
        log.exception(f"Problem updating embedding model: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DEFAULT(e),
        )


##########################################
#
# Model download management
#
##########################################


def _embedding_ready(app) -> bool:
    return app.state.ef is not None or app.state.config.RAG_EMBEDDING_ENGINE in [
        "openai",
        "ollama",
        "azure_openai",
        "chroma",
    ]


def _vector_db_ready() -> bool:
    from sage_is_ai.retrieval.vector.factory import VECTOR_DB_CLIENT

    return VECTOR_DB_CLIENT is not None


def _text_splitters_ready() -> bool:
    try:
        _require_text_splitters()
    except HTTPException:
        return False
    return True


@router.get("/models/status")
async def get_models_status(request: Request, user=Depends(get_admin_user)):
    return {
        "status": True,
        "models": request.app.state.MODEL_DOWNLOAD_STATUS,
        "embedding_model": request.app.state.config.RAG_EMBEDDING_MODEL,
        "embedding_engine": request.app.state.config.RAG_EMBEDDING_ENGINE,
        "embedding_ready": _embedding_ready(request.app),
        "vector_db_ready": _vector_db_ready(),
    }


@router.get("/readiness")
async def get_document_readiness(request: Request, user=Depends(get_verified_user)):
    """Whether this box can read a document now, for any signed-in user.

    The composer and the knowledge page ask before an upload starts, so a missing
    Sprig is said at once; an upload used to answer 200 with nothing extracted and
    say why only after the wait (card "An upload starts before anyone checks that
    the box can read it", 2026-11-03). It names what is missing, never settings.
    With retrieval bypassed, only the loaders are needed.
    """
    checks = {"document loaders": _text_splitters_ready()}
    if not request.app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL:
        checks["embedding model"] = _embedding_ready(request.app)
        checks["vector store"] = _vector_db_ready()
    missing = [name for name, ok in checks.items() if not ok]
    return {"ready": not missing, "missing": missing}


class ModelDownloadForm(BaseModel):
    components: list[str] = ["embedding", "whisper"]


@router.post("/models/download")
async def trigger_model_download(
    request: Request, form_data: ModelDownloadForm, user=Depends(get_admin_user)
):
    dl_status = request.app.state.MODEL_DOWNLOAD_STATUS
    app_state = request.app.state

    # Check if a download is already running
    if any(dl_status.get(c) == "downloading" for c in form_data.components):
        return {"status": True, "message": "Download already in progress"}

    # Mark requested components as downloading
    for component in form_data.components:
        if dl_status.get(component) != "ready":
            dl_status[component] = "downloading"
    dl_status["error"] = None

    async def _download():
        try:
            # Step 1: chromadb if VECTOR_DB is "chroma" — Sprig™-first (the
            # vector-chroma artifact: volume-cached tar → registry), pinned-pip
            # fallback. ONE shared implementation with the try.sage boot path
            # (sprigs/vector_bootstrap.py); it owns the cleanup, sys.path, and
            # factory re-init this block used to hand-roll. Runs FIRST: it
            # needs no torch, and the onnx embedding cultivars ride the
            # onnxruntime this overlay delivers.
            if VECTOR_DB == "chroma":
                from sage_is_ai.sprigs.vector_bootstrap import ensure_chromadb

                if await ensure_chromadb(request.app):
                    print("[AI Engine] chromadb ready", flush=True)
                else:
                    print("[AI Engine] chromadb bootstrap FAILED", flush=True)

            # Step 2: document loaders — the ingestion half of RAG, grafted
            # BEFORE embedding so the wizard's readiness signal stays truthful.
            # The status endpoint flips to "ready" inside the embedding step
            # below; if loaders grafted AFTER that, whoever uploads the instant
            # "ready" appears (a user, or the release smoke) 503s on a
            # still-missing overlay — the exact race this ordering closes.
            # Loaders are a fast delivery-only overlay (no child); embedding is
            # the slow weights pull, so front-loading loaders costs nothing. The
            # wizard's "document search works now" promise needs all THREE:
            # vector store, loaders, embedding. Best-effort: a failure leaves
            # the clean per-upload 503 + graft pointer, never fails the wizard.
            if "embedding" in form_data.components:
                try:
                    import langchain  # noqa: F401 — baked or already delivered
                except ImportError:
                    supervisor = getattr(request.app.state, "sprig_supervisor", None)
                    if supervisor is not None:
                        try:
                            await supervisor.graft("rag-loaders", "rag")
                            print(
                                "[AI Engine] Document loaders delivered by Sprig™",
                                flush=True,
                            )
                        except Exception as e:  # noqa: BLE001 — best-effort
                            log.warning(
                                "rag-loaders Sprig™ unavailable (%s); uploads "
                                "will point at Admin → Sprigs until grafted.",
                                e,
                            )

            # Step 3: embedding — Sprig™-first (sprigs/embedding_bootstrap.py):
            # a catalog cultivar matching RAG_EMBEDDING_MODEL grafts pre-seeded,
            # sha256-pinned weights served by a supervised loopback child — no
            # HuggingFace pull, no torch, no event-loop-starving in-process
            # model load. The legacy AI-Engine install below stays as the
            # fallback for models with no cultivar. This flips the status to
            # "ready"; loaders (Step 2) are already in place by now.
            embedding_pending = (
                "embedding" in form_data.components
                and dl_status["embedding"] == "downloading"
            )
            if embedding_pending:
                from sage_is_ai.sprigs.embedding_bootstrap import ensure_embedding

                if await ensure_embedding(request.app):
                    # point_embedding_at flipped the status to ready.
                    embedding_pending = False
                    print("[AI Engine] Embedding served by Sprig™", flush=True)

            # Step 4: STT — Sprig™-first. whisper-base-ggml is a static
            # whisper-server + ggml weights; point_stt_at wires the existing
            # STT_ENGINE="openai" client at its loopback and flips the status.
            # The faster-whisper HF download below stays as the fallback.
            whisper_pending = (
                "whisper" in form_data.components
                and dl_status["whisper"] == "downloading"
            )
            if whisper_pending:
                supervisor = getattr(request.app.state, "sprig_supervisor", None)
                if supervisor is not None:
                    try:
                        handle = await supervisor.graft("whisper-base-ggml", "stt")
                        if handle.process is not None:
                            from sage_is_ai.sprigs.stt_dispatch import point_stt_at

                            point_stt_at(request.app, handle)
                            whisper_pending = False
                            print("[AI Engine] STT served by Sprig™", flush=True)
                    except Exception as e:  # noqa: BLE001 — arch/registry refusal
                        log.info(
                            "whisper Sprig™ unavailable (%s); falling back to "
                            "the legacy faster-whisper download.",
                            e,
                        )

            # Step 5: legacy ML packages — only the fallback paths below need
            # torch/sentence-transformers/faster-whisper. A Sprig™-served
            # embedding skips the whole multi-GB install.
            if embedding_pending or whisper_pending:
                ml_target = os.path.join(
                    os.environ.get("DATA_DIR", "/app/backend/data"), "ml_packages"
                )
                try:
                    import torch  # noqa: F401
                    import sentence_transformers  # noqa: F401
                except ImportError:
                    print(
                        "[AI Engine] Installing ML packages from locked manifest...",
                        flush=True,
                    )
                    # __file__ = sage_is_ai/routers/retrieval.py → 3 levels up to backend/
                    ml_lock = os.path.join(
                        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                        "requirements-ml.lock",
                    )
                    os.makedirs(ml_target, exist_ok=True)

                    # Single uv pip install pass against a hashed lockfile. The
                    # resolver caught any incompatible closure (torch/transformers/
                    # numpy) at lockfile-compile time on the dev host, so this
                    # install can only succeed or fail deterministically.
                    # CUDA is intentionally not supported in 2.3.1; the 2.4 bundle
                    # ships a per-arch × per-accel matrix.
                    await run_in_threadpool(
                        subprocess.run,
                        [
                            "uv",
                            "pip",
                            "install",
                            "-r",
                            ml_lock,
                            "--target",
                            ml_target,
                            "--break-system-packages",
                        ],
                        check=True,
                    )

                    # APPEND to sys.path so imports work without shadowing
                    # system packages (bcrypt, uvicorn, click, anyio, pydantic).
                    # Remove-then-append: the chroma pip fallback (step 1) may
                    # have INSERTED this dir at position 0 — left there, the
                    # 30+ old-pinned lock packages would shadow site-packages
                    # for the life of the process.
                    import sys

                    if ml_target in sys.path:
                        sys.path.remove(ml_target)
                    sys.path.append(ml_target)
                    print("[AI Engine] ML packages installed", flush=True)

            # Embedding model (legacy fallback — no cultivar matched)
            if embedding_pending:
                print(
                    f"[AI Engine] Downloading embedding model: {app_state.config.RAG_EMBEDDING_MODEL}",
                    flush=True,
                )
                ef = await run_in_threadpool(
                    get_ef,
                    app_state.config.RAG_EMBEDDING_ENGINE,
                    app_state.config.RAG_EMBEDDING_MODEL,
                    True,  # auto_update=True — triggers download
                )
                if ef is not None:
                    app_state.ef = ef
                    app_state.EMBEDDING_FUNCTION = get_embedding_function(
                        app_state.config.RAG_EMBEDDING_ENGINE,
                        app_state.config.RAG_EMBEDDING_MODEL,
                        embedding_function=ef,
                        url=(
                            app_state.config.RAG_OPENAI_API_BASE_URL
                            if app_state.config.RAG_EMBEDDING_ENGINE == "openai"
                            else (
                                app_state.config.RAG_OLLAMA_BASE_URL
                                if app_state.config.RAG_EMBEDDING_ENGINE == "ollama"
                                else app_state.config.RAG_AZURE_OPENAI_BASE_URL
                            )
                        ),
                        key=(
                            app_state.config.RAG_OPENAI_API_KEY
                            if app_state.config.RAG_EMBEDDING_ENGINE == "openai"
                            else (
                                app_state.config.RAG_OLLAMA_API_KEY
                                if app_state.config.RAG_EMBEDDING_ENGINE == "ollama"
                                else app_state.config.RAG_AZURE_OPENAI_API_KEY
                            )
                        ),
                        embedding_batch_size=app_state.config.RAG_EMBEDDING_BATCH_SIZE,
                        azure_api_version=(
                            app_state.config.RAG_AZURE_OPENAI_API_VERSION
                            if app_state.config.RAG_EMBEDDING_ENGINE == "azure_openai"
                            else None
                        ),
                    )
                    dl_status["embedding"] = "ready"
                    print("[AI Engine] Embedding model ready", flush=True)
                else:
                    dl_status["embedding"] = "error"
                    dl_status["error"] = "Failed to load embedding model"

            # Whisper model
            if whisper_pending:
                print("[AI Engine] Downloading Whisper model...", flush=True)
                await run_in_threadpool(
                    _download_whisper,
                )
                dl_status["whisper"] = "ready"
                print("[AI Engine] Whisper model ready", flush=True)

        except Exception as e:
            log.exception(f"Model download failed: {e}")
            for component in form_data.components:
                if dl_status.get(component) == "downloading":
                    dl_status[component] = "error"
            dl_status["error"] = str(e)

    asyncio.create_task(_download())

    return {"status": True, "message": "Download started"}


def _download_whisper():
    """Download whisper model to cache."""
    from faster_whisper import WhisperModel

    whisper_model = os.environ.get("WHISPER_MODEL", "base")
    whisper_dir = os.environ.get(
        "WHISPER_MODEL_DIR", "/app/backend/data/cache/whisper/models"
    )
    WhisperModel(
        whisper_model, device="cpu", compute_type="int8", download_root=whisper_dir
    )


@router.get("/config")
async def get_rag_config(request: Request, user=Depends(get_admin_user)):
    return {
        "status": True,
        # RAG settings
        "RAG_TEMPLATE": request.app.state.config.RAG_TEMPLATE,
        "TOP_K": request.app.state.config.TOP_K,
        "BYPASS_EMBEDDING_AND_RETRIEVAL": request.app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL,
        "RAG_FULL_CONTEXT": request.app.state.config.RAG_FULL_CONTEXT,
        # Hybrid search settings
        "ENABLE_RAG_HYBRID_SEARCH": request.app.state.config.ENABLE_RAG_HYBRID_SEARCH,
        "TOP_K_RERANKER": request.app.state.config.TOP_K_RERANKER,
        "RELEVANCE_THRESHOLD": request.app.state.config.RELEVANCE_THRESHOLD,
        "HYBRID_BM25_WEIGHT": request.app.state.config.HYBRID_BM25_WEIGHT,
        # Content extraction settings
        "CONTENT_EXTRACTION_ENGINE": request.app.state.config.CONTENT_EXTRACTION_ENGINE,
        "PDF_EXTRACT_IMAGES": request.app.state.config.PDF_EXTRACT_IMAGES,
        "DATALAB_MARKER_API_KEY": request.app.state.config.DATALAB_MARKER_API_KEY,
        "DATALAB_MARKER_LANGS": request.app.state.config.DATALAB_MARKER_LANGS,
        "DATALAB_MARKER_SKIP_CACHE": request.app.state.config.DATALAB_MARKER_SKIP_CACHE,
        "DATALAB_MARKER_FORCE_OCR": request.app.state.config.DATALAB_MARKER_FORCE_OCR,
        "DATALAB_MARKER_PAGINATE": request.app.state.config.DATALAB_MARKER_PAGINATE,
        "DATALAB_MARKER_STRIP_EXISTING_OCR": request.app.state.config.DATALAB_MARKER_STRIP_EXISTING_OCR,
        "DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION": request.app.state.config.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION,
        "DATALAB_MARKER_USE_LLM": request.app.state.config.DATALAB_MARKER_USE_LLM,
        "DATALAB_MARKER_OUTPUT_FORMAT": request.app.state.config.DATALAB_MARKER_OUTPUT_FORMAT,
        "EXTERNAL_DOCUMENT_LOADER_URL": request.app.state.config.EXTERNAL_DOCUMENT_LOADER_URL,
        "EXTERNAL_DOCUMENT_LOADER_API_KEY": request.app.state.config.EXTERNAL_DOCUMENT_LOADER_API_KEY,
        "TIKA_SERVER_URL": request.app.state.config.TIKA_SERVER_URL,
        "DOCLING_SERVER_URL": request.app.state.config.DOCLING_SERVER_URL,
        "DOCLING_OCR_ENGINE": request.app.state.config.DOCLING_OCR_ENGINE,
        "DOCLING_OCR_LANG": request.app.state.config.DOCLING_OCR_LANG,
        "DOCLING_DO_PICTURE_DESCRIPTION": request.app.state.config.DOCLING_DO_PICTURE_DESCRIPTION,
        "DOCLING_PICTURE_DESCRIPTION_MODE": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_MODE,
        "DOCLING_PICTURE_DESCRIPTION_LOCAL": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_LOCAL,
        "DOCLING_PICTURE_DESCRIPTION_API": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_API,
        "DOCUMENT_INTELLIGENCE_ENDPOINT": request.app.state.config.DOCUMENT_INTELLIGENCE_ENDPOINT,
        "DOCUMENT_INTELLIGENCE_KEY": request.app.state.config.DOCUMENT_INTELLIGENCE_KEY,
        "MISTRAL_OCR_API_KEY": request.app.state.config.MISTRAL_OCR_API_KEY,
        # AI Document Parsing
        "AI_PARSE_ENABLED": request.app.state.config.AI_PARSE_ENABLED,
        "AI_PARSE_DEFAULT_MODEL": request.app.state.config.AI_PARSE_DEFAULT_MODEL,
        "AI_PARSE_DEFAULT_PROMPT": request.app.state.config.AI_PARSE_DEFAULT_PROMPT,
        "AI_PARSE_CHUNK_BEFORE_LLM": request.app.state.config.AI_PARSE_CHUNK_BEFORE_LLM,
        "AI_PARSE_MAX_CHUNK_SIZE": request.app.state.config.AI_PARSE_MAX_CHUNK_SIZE,
        # Reranking settings
        "RAG_RERANKING_MODEL": request.app.state.config.RAG_RERANKING_MODEL,
        "RAG_RERANKING_ENGINE": request.app.state.config.RAG_RERANKING_ENGINE,
        "RAG_EXTERNAL_RERANKER_URL": request.app.state.config.RAG_EXTERNAL_RERANKER_URL,
        "RAG_EXTERNAL_RERANKER_API_KEY": request.app.state.config.RAG_EXTERNAL_RERANKER_API_KEY,
        # Chunking settings
        "TEXT_SPLITTER": request.app.state.config.TEXT_SPLITTER,
        "CHUNK_SIZE": request.app.state.config.CHUNK_SIZE,
        "CHUNK_OVERLAP": request.app.state.config.CHUNK_OVERLAP,
        # File upload settings
        "FILE_MAX_SIZE": request.app.state.config.FILE_MAX_SIZE,
        "FILE_MAX_COUNT": request.app.state.config.FILE_MAX_COUNT,
        "FILE_IMAGE_COMPRESSION_WIDTH": request.app.state.config.FILE_IMAGE_COMPRESSION_WIDTH,
        "FILE_IMAGE_COMPRESSION_HEIGHT": request.app.state.config.FILE_IMAGE_COMPRESSION_HEIGHT,
        "ALLOWED_FILE_EXTENSIONS": request.app.state.config.ALLOWED_FILE_EXTENSIONS,
        # Integration settings
        "ENABLE_GOOGLE_DRIVE_INTEGRATION": request.app.state.config.ENABLE_GOOGLE_DRIVE_INTEGRATION,
        "ENABLE_ONEDRIVE_INTEGRATION": request.app.state.config.ENABLE_ONEDRIVE_INTEGRATION,
    }


class ConfigForm(BaseModel):
    # RAG settings
    RAG_TEMPLATE: Optional[str] = None
    TOP_K: Optional[int] = None
    BYPASS_EMBEDDING_AND_RETRIEVAL: Optional[bool] = None
    RAG_FULL_CONTEXT: Optional[bool] = None

    # Hybrid search settings
    ENABLE_RAG_HYBRID_SEARCH: Optional[bool] = None
    TOP_K_RERANKER: Optional[int] = None
    RELEVANCE_THRESHOLD: Optional[float] = None
    HYBRID_BM25_WEIGHT: Optional[float] = None

    # Content extraction settings
    CONTENT_EXTRACTION_ENGINE: Optional[str] = None
    PDF_EXTRACT_IMAGES: Optional[bool] = None
    DATALAB_MARKER_API_KEY: Optional[str] = None
    DATALAB_MARKER_LANGS: Optional[str] = None
    DATALAB_MARKER_SKIP_CACHE: Optional[bool] = None
    DATALAB_MARKER_FORCE_OCR: Optional[bool] = None
    DATALAB_MARKER_PAGINATE: Optional[bool] = None
    DATALAB_MARKER_STRIP_EXISTING_OCR: Optional[bool] = None
    DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION: Optional[bool] = None
    DATALAB_MARKER_USE_LLM: Optional[bool] = None
    DATALAB_MARKER_OUTPUT_FORMAT: Optional[str] = None
    EXTERNAL_DOCUMENT_LOADER_URL: Optional[str] = None
    EXTERNAL_DOCUMENT_LOADER_API_KEY: Optional[str] = None

    TIKA_SERVER_URL: Optional[str] = None
    DOCLING_SERVER_URL: Optional[str] = None
    DOCLING_OCR_ENGINE: Optional[str] = None
    DOCLING_OCR_LANG: Optional[str] = None
    DOCLING_DO_PICTURE_DESCRIPTION: Optional[bool] = None
    DOCLING_PICTURE_DESCRIPTION_MODE: Optional[str] = None
    DOCLING_PICTURE_DESCRIPTION_LOCAL: Optional[dict] = None
    DOCLING_PICTURE_DESCRIPTION_API: Optional[dict] = None
    DOCUMENT_INTELLIGENCE_ENDPOINT: Optional[str] = None
    DOCUMENT_INTELLIGENCE_KEY: Optional[str] = None
    MISTRAL_OCR_API_KEY: Optional[str] = None

    # AI Document Parsing
    AI_PARSE_ENABLED: Optional[bool] = None
    AI_PARSE_DEFAULT_MODEL: Optional[str] = None
    AI_PARSE_DEFAULT_PROMPT: Optional[str] = None
    AI_PARSE_CHUNK_BEFORE_LLM: Optional[bool] = None
    AI_PARSE_MAX_CHUNK_SIZE: Optional[int] = None

    # Reranking settings
    RAG_RERANKING_MODEL: Optional[str] = None
    RAG_RERANKING_ENGINE: Optional[str] = None
    RAG_EXTERNAL_RERANKER_URL: Optional[str] = None
    RAG_EXTERNAL_RERANKER_API_KEY: Optional[str] = None

    # Chunking settings
    TEXT_SPLITTER: Optional[str] = None
    CHUNK_SIZE: Optional[int] = None
    CHUNK_OVERLAP: Optional[int] = None

    # File upload settings
    FILE_MAX_SIZE: Optional[int] = None
    FILE_MAX_COUNT: Optional[int] = None
    FILE_IMAGE_COMPRESSION_WIDTH: Optional[int] = None
    FILE_IMAGE_COMPRESSION_HEIGHT: Optional[int] = None
    ALLOWED_FILE_EXTENSIONS: Optional[List[str]] = None

    # Integration settings
    ENABLE_GOOGLE_DRIVE_INTEGRATION: Optional[bool] = None
    ENABLE_ONEDRIVE_INTEGRATION: Optional[bool] = None

    # Web search settings


@router.post("/config/update")
async def update_rag_config(
    request: Request, form_data: ConfigForm, user=Depends(get_admin_user)
):
    # RAG settings
    request.app.state.config.RAG_TEMPLATE = (
        form_data.RAG_TEMPLATE
        if form_data.RAG_TEMPLATE is not None
        else request.app.state.config.RAG_TEMPLATE
    )
    request.app.state.config.TOP_K = (
        form_data.TOP_K
        if form_data.TOP_K is not None
        else request.app.state.config.TOP_K
    )
    request.app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL = (
        form_data.BYPASS_EMBEDDING_AND_RETRIEVAL
        if form_data.BYPASS_EMBEDDING_AND_RETRIEVAL is not None
        else request.app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL
    )
    request.app.state.config.RAG_FULL_CONTEXT = (
        form_data.RAG_FULL_CONTEXT
        if form_data.RAG_FULL_CONTEXT is not None
        else request.app.state.config.RAG_FULL_CONTEXT
    )

    # Hybrid search settings
    request.app.state.config.ENABLE_RAG_HYBRID_SEARCH = (
        form_data.ENABLE_RAG_HYBRID_SEARCH
        if form_data.ENABLE_RAG_HYBRID_SEARCH is not None
        else request.app.state.config.ENABLE_RAG_HYBRID_SEARCH
    )
    # Free up memory if hybrid search is disabled
    if not request.app.state.config.ENABLE_RAG_HYBRID_SEARCH:
        request.app.state.rf = None

    request.app.state.config.TOP_K_RERANKER = (
        form_data.TOP_K_RERANKER
        if form_data.TOP_K_RERANKER is not None
        else request.app.state.config.TOP_K_RERANKER
    )
    request.app.state.config.RELEVANCE_THRESHOLD = (
        form_data.RELEVANCE_THRESHOLD
        if form_data.RELEVANCE_THRESHOLD is not None
        else request.app.state.config.RELEVANCE_THRESHOLD
    )
    request.app.state.config.HYBRID_BM25_WEIGHT = (
        form_data.HYBRID_BM25_WEIGHT
        if form_data.HYBRID_BM25_WEIGHT is not None
        else request.app.state.config.HYBRID_BM25_WEIGHT
    )

    # Content extraction settings
    request.app.state.config.CONTENT_EXTRACTION_ENGINE = (
        form_data.CONTENT_EXTRACTION_ENGINE
        if form_data.CONTENT_EXTRACTION_ENGINE is not None
        else request.app.state.config.CONTENT_EXTRACTION_ENGINE
    )
    request.app.state.config.PDF_EXTRACT_IMAGES = (
        form_data.PDF_EXTRACT_IMAGES
        if form_data.PDF_EXTRACT_IMAGES is not None
        else request.app.state.config.PDF_EXTRACT_IMAGES
    )
    request.app.state.config.DATALAB_MARKER_API_KEY = (
        form_data.DATALAB_MARKER_API_KEY
        if form_data.DATALAB_MARKER_API_KEY is not None
        else request.app.state.config.DATALAB_MARKER_API_KEY
    )
    request.app.state.config.DATALAB_MARKER_LANGS = (
        form_data.DATALAB_MARKER_LANGS
        if form_data.DATALAB_MARKER_LANGS is not None
        else request.app.state.config.DATALAB_MARKER_LANGS
    )
    request.app.state.config.DATALAB_MARKER_SKIP_CACHE = (
        form_data.DATALAB_MARKER_SKIP_CACHE
        if form_data.DATALAB_MARKER_SKIP_CACHE is not None
        else request.app.state.config.DATALAB_MARKER_SKIP_CACHE
    )
    request.app.state.config.DATALAB_MARKER_FORCE_OCR = (
        form_data.DATALAB_MARKER_FORCE_OCR
        if form_data.DATALAB_MARKER_FORCE_OCR is not None
        else request.app.state.config.DATALAB_MARKER_FORCE_OCR
    )
    request.app.state.config.DATALAB_MARKER_PAGINATE = (
        form_data.DATALAB_MARKER_PAGINATE
        if form_data.DATALAB_MARKER_PAGINATE is not None
        else request.app.state.config.DATALAB_MARKER_PAGINATE
    )
    request.app.state.config.DATALAB_MARKER_STRIP_EXISTING_OCR = (
        form_data.DATALAB_MARKER_STRIP_EXISTING_OCR
        if form_data.DATALAB_MARKER_STRIP_EXISTING_OCR is not None
        else request.app.state.config.DATALAB_MARKER_STRIP_EXISTING_OCR
    )
    request.app.state.config.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION = (
        form_data.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION
        if form_data.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION is not None
        else request.app.state.config.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION
    )
    request.app.state.config.DATALAB_MARKER_OUTPUT_FORMAT = (
        form_data.DATALAB_MARKER_OUTPUT_FORMAT
        if form_data.DATALAB_MARKER_OUTPUT_FORMAT is not None
        else request.app.state.config.DATALAB_MARKER_OUTPUT_FORMAT
    )
    request.app.state.config.DATALAB_MARKER_USE_LLM = (
        form_data.DATALAB_MARKER_USE_LLM
        if form_data.DATALAB_MARKER_USE_LLM is not None
        else request.app.state.config.DATALAB_MARKER_USE_LLM
    )
    request.app.state.config.EXTERNAL_DOCUMENT_LOADER_URL = (
        form_data.EXTERNAL_DOCUMENT_LOADER_URL
        if form_data.EXTERNAL_DOCUMENT_LOADER_URL is not None
        else request.app.state.config.EXTERNAL_DOCUMENT_LOADER_URL
    )
    request.app.state.config.EXTERNAL_DOCUMENT_LOADER_API_KEY = (
        form_data.EXTERNAL_DOCUMENT_LOADER_API_KEY
        if form_data.EXTERNAL_DOCUMENT_LOADER_API_KEY is not None
        else request.app.state.config.EXTERNAL_DOCUMENT_LOADER_API_KEY
    )
    request.app.state.config.TIKA_SERVER_URL = (
        form_data.TIKA_SERVER_URL
        if form_data.TIKA_SERVER_URL is not None
        else request.app.state.config.TIKA_SERVER_URL
    )
    request.app.state.config.DOCLING_SERVER_URL = (
        form_data.DOCLING_SERVER_URL
        if form_data.DOCLING_SERVER_URL is not None
        else request.app.state.config.DOCLING_SERVER_URL
    )
    request.app.state.config.DOCLING_OCR_ENGINE = (
        form_data.DOCLING_OCR_ENGINE
        if form_data.DOCLING_OCR_ENGINE is not None
        else request.app.state.config.DOCLING_OCR_ENGINE
    )
    request.app.state.config.DOCLING_OCR_LANG = (
        form_data.DOCLING_OCR_LANG
        if form_data.DOCLING_OCR_LANG is not None
        else request.app.state.config.DOCLING_OCR_LANG
    )

    request.app.state.config.DOCLING_DO_PICTURE_DESCRIPTION = (
        form_data.DOCLING_DO_PICTURE_DESCRIPTION
        if form_data.DOCLING_DO_PICTURE_DESCRIPTION is not None
        else request.app.state.config.DOCLING_DO_PICTURE_DESCRIPTION
    )

    request.app.state.config.DOCLING_PICTURE_DESCRIPTION_MODE = (
        form_data.DOCLING_PICTURE_DESCRIPTION_MODE
        if form_data.DOCLING_PICTURE_DESCRIPTION_MODE is not None
        else request.app.state.config.DOCLING_PICTURE_DESCRIPTION_MODE
    )
    request.app.state.config.DOCLING_PICTURE_DESCRIPTION_LOCAL = (
        form_data.DOCLING_PICTURE_DESCRIPTION_LOCAL
        if form_data.DOCLING_PICTURE_DESCRIPTION_LOCAL is not None
        else request.app.state.config.DOCLING_PICTURE_DESCRIPTION_LOCAL
    )
    request.app.state.config.DOCLING_PICTURE_DESCRIPTION_API = (
        form_data.DOCLING_PICTURE_DESCRIPTION_API
        if form_data.DOCLING_PICTURE_DESCRIPTION_API is not None
        else request.app.state.config.DOCLING_PICTURE_DESCRIPTION_API
    )

    request.app.state.config.DOCUMENT_INTELLIGENCE_ENDPOINT = (
        form_data.DOCUMENT_INTELLIGENCE_ENDPOINT
        if form_data.DOCUMENT_INTELLIGENCE_ENDPOINT is not None
        else request.app.state.config.DOCUMENT_INTELLIGENCE_ENDPOINT
    )
    request.app.state.config.DOCUMENT_INTELLIGENCE_KEY = (
        form_data.DOCUMENT_INTELLIGENCE_KEY
        if form_data.DOCUMENT_INTELLIGENCE_KEY is not None
        else request.app.state.config.DOCUMENT_INTELLIGENCE_KEY
    )
    request.app.state.config.MISTRAL_OCR_API_KEY = (
        form_data.MISTRAL_OCR_API_KEY
        if form_data.MISTRAL_OCR_API_KEY is not None
        else request.app.state.config.MISTRAL_OCR_API_KEY
    )

    # AI Document Parsing
    request.app.state.config.AI_PARSE_ENABLED = (
        form_data.AI_PARSE_ENABLED
        if form_data.AI_PARSE_ENABLED is not None
        else request.app.state.config.AI_PARSE_ENABLED
    )
    request.app.state.config.AI_PARSE_DEFAULT_MODEL = (
        form_data.AI_PARSE_DEFAULT_MODEL
        if form_data.AI_PARSE_DEFAULT_MODEL is not None
        else request.app.state.config.AI_PARSE_DEFAULT_MODEL
    )
    request.app.state.config.AI_PARSE_DEFAULT_PROMPT = (
        form_data.AI_PARSE_DEFAULT_PROMPT
        if form_data.AI_PARSE_DEFAULT_PROMPT is not None
        else request.app.state.config.AI_PARSE_DEFAULT_PROMPT
    )
    request.app.state.config.AI_PARSE_CHUNK_BEFORE_LLM = (
        form_data.AI_PARSE_CHUNK_BEFORE_LLM
        if form_data.AI_PARSE_CHUNK_BEFORE_LLM is not None
        else request.app.state.config.AI_PARSE_CHUNK_BEFORE_LLM
    )
    request.app.state.config.AI_PARSE_MAX_CHUNK_SIZE = (
        form_data.AI_PARSE_MAX_CHUNK_SIZE
        if form_data.AI_PARSE_MAX_CHUNK_SIZE is not None
        else request.app.state.config.AI_PARSE_MAX_CHUNK_SIZE
    )

    # Reranking settings
    request.app.state.config.RAG_RERANKING_ENGINE = (
        form_data.RAG_RERANKING_ENGINE
        if form_data.RAG_RERANKING_ENGINE is not None
        else request.app.state.config.RAG_RERANKING_ENGINE
    )

    request.app.state.config.RAG_EXTERNAL_RERANKER_URL = (
        form_data.RAG_EXTERNAL_RERANKER_URL
        if form_data.RAG_EXTERNAL_RERANKER_URL is not None
        else request.app.state.config.RAG_EXTERNAL_RERANKER_URL
    )

    request.app.state.config.RAG_EXTERNAL_RERANKER_API_KEY = (
        form_data.RAG_EXTERNAL_RERANKER_API_KEY
        if form_data.RAG_EXTERNAL_RERANKER_API_KEY is not None
        else request.app.state.config.RAG_EXTERNAL_RERANKER_API_KEY
    )

    log.info(
        f"Updating reranking model: {request.app.state.config.RAG_RERANKING_MODEL} to {form_data.RAG_RERANKING_MODEL}"
    )
    try:
        request.app.state.config.RAG_RERANKING_MODEL = (
            form_data.RAG_RERANKING_MODEL
            if form_data.RAG_RERANKING_MODEL is not None
            else request.app.state.config.RAG_RERANKING_MODEL
        )

        try:
            request.app.state.rf = get_rf(
                request.app.state.config.RAG_RERANKING_ENGINE,
                request.app.state.config.RAG_RERANKING_MODEL,
                request.app.state.config.RAG_EXTERNAL_RERANKER_URL,
                request.app.state.config.RAG_EXTERNAL_RERANKER_API_KEY,
                True,
            )

            request.app.state.RERANKING_FUNCTION = get_reranking_function(
                request.app.state.config.RAG_RERANKING_ENGINE,
                request.app.state.config.RAG_RERANKING_MODEL,
                request.app.state.rf,
            )
        except Exception as e:
            log.error(f"Error loading reranking model: {e}")
            request.app.state.config.ENABLE_RAG_HYBRID_SEARCH = False
    except Exception as e:
        log.exception(f"Problem updating reranking model: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DEFAULT(e),
        )

    # Chunking settings
    request.app.state.config.TEXT_SPLITTER = (
        form_data.TEXT_SPLITTER
        if form_data.TEXT_SPLITTER is not None
        else request.app.state.config.TEXT_SPLITTER
    )
    request.app.state.config.CHUNK_SIZE = (
        form_data.CHUNK_SIZE
        if form_data.CHUNK_SIZE is not None
        else request.app.state.config.CHUNK_SIZE
    )
    request.app.state.config.CHUNK_OVERLAP = (
        form_data.CHUNK_OVERLAP
        if form_data.CHUNK_OVERLAP is not None
        else request.app.state.config.CHUNK_OVERLAP
    )

    # File upload settings
    request.app.state.config.FILE_MAX_SIZE = form_data.FILE_MAX_SIZE
    request.app.state.config.FILE_MAX_COUNT = form_data.FILE_MAX_COUNT
    request.app.state.config.FILE_IMAGE_COMPRESSION_WIDTH = (
        form_data.FILE_IMAGE_COMPRESSION_WIDTH
    )
    request.app.state.config.FILE_IMAGE_COMPRESSION_HEIGHT = (
        form_data.FILE_IMAGE_COMPRESSION_HEIGHT
    )
    request.app.state.config.ALLOWED_FILE_EXTENSIONS = (
        form_data.ALLOWED_FILE_EXTENSIONS
        if form_data.ALLOWED_FILE_EXTENSIONS is not None
        else request.app.state.config.ALLOWED_FILE_EXTENSIONS
    )

    # Integration settings
    request.app.state.config.ENABLE_GOOGLE_DRIVE_INTEGRATION = (
        form_data.ENABLE_GOOGLE_DRIVE_INTEGRATION
        if form_data.ENABLE_GOOGLE_DRIVE_INTEGRATION is not None
        else request.app.state.config.ENABLE_GOOGLE_DRIVE_INTEGRATION
    )
    request.app.state.config.ENABLE_ONEDRIVE_INTEGRATION = (
        form_data.ENABLE_ONEDRIVE_INTEGRATION
        if form_data.ENABLE_ONEDRIVE_INTEGRATION is not None
        else request.app.state.config.ENABLE_ONEDRIVE_INTEGRATION
    )

    return {
        "status": True,
        # RAG settings
        "RAG_TEMPLATE": request.app.state.config.RAG_TEMPLATE,
        "TOP_K": request.app.state.config.TOP_K,
        "BYPASS_EMBEDDING_AND_RETRIEVAL": request.app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL,
        "RAG_FULL_CONTEXT": request.app.state.config.RAG_FULL_CONTEXT,
        # Hybrid search settings
        "ENABLE_RAG_HYBRID_SEARCH": request.app.state.config.ENABLE_RAG_HYBRID_SEARCH,
        "TOP_K_RERANKER": request.app.state.config.TOP_K_RERANKER,
        "RELEVANCE_THRESHOLD": request.app.state.config.RELEVANCE_THRESHOLD,
        "HYBRID_BM25_WEIGHT": request.app.state.config.HYBRID_BM25_WEIGHT,
        # Content extraction settings
        "CONTENT_EXTRACTION_ENGINE": request.app.state.config.CONTENT_EXTRACTION_ENGINE,
        "PDF_EXTRACT_IMAGES": request.app.state.config.PDF_EXTRACT_IMAGES,
        "DATALAB_MARKER_API_KEY": request.app.state.config.DATALAB_MARKER_API_KEY,
        "DATALAB_MARKER_LANGS": request.app.state.config.DATALAB_MARKER_LANGS,
        "DATALAB_MARKER_SKIP_CACHE": request.app.state.config.DATALAB_MARKER_SKIP_CACHE,
        "DATALAB_MARKER_FORCE_OCR": request.app.state.config.DATALAB_MARKER_FORCE_OCR,
        "DATALAB_MARKER_PAGINATE": request.app.state.config.DATALAB_MARKER_PAGINATE,
        "DATALAB_MARKER_STRIP_EXISTING_OCR": request.app.state.config.DATALAB_MARKER_STRIP_EXISTING_OCR,
        "DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION": request.app.state.config.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION,
        "DATALAB_MARKER_USE_LLM": request.app.state.config.DATALAB_MARKER_USE_LLM,
        "DATALAB_MARKER_OUTPUT_FORMAT": request.app.state.config.DATALAB_MARKER_OUTPUT_FORMAT,
        "EXTERNAL_DOCUMENT_LOADER_URL": request.app.state.config.EXTERNAL_DOCUMENT_LOADER_URL,
        "EXTERNAL_DOCUMENT_LOADER_API_KEY": request.app.state.config.EXTERNAL_DOCUMENT_LOADER_API_KEY,
        "TIKA_SERVER_URL": request.app.state.config.TIKA_SERVER_URL,
        "DOCLING_SERVER_URL": request.app.state.config.DOCLING_SERVER_URL,
        "DOCLING_OCR_ENGINE": request.app.state.config.DOCLING_OCR_ENGINE,
        "DOCLING_OCR_LANG": request.app.state.config.DOCLING_OCR_LANG,
        "DOCLING_DO_PICTURE_DESCRIPTION": request.app.state.config.DOCLING_DO_PICTURE_DESCRIPTION,
        "DOCLING_PICTURE_DESCRIPTION_MODE": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_MODE,
        "DOCLING_PICTURE_DESCRIPTION_LOCAL": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_LOCAL,
        "DOCLING_PICTURE_DESCRIPTION_API": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_API,
        "DOCUMENT_INTELLIGENCE_ENDPOINT": request.app.state.config.DOCUMENT_INTELLIGENCE_ENDPOINT,
        "DOCUMENT_INTELLIGENCE_KEY": request.app.state.config.DOCUMENT_INTELLIGENCE_KEY,
        "MISTRAL_OCR_API_KEY": request.app.state.config.MISTRAL_OCR_API_KEY,
        # AI Document Parsing
        "AI_PARSE_ENABLED": request.app.state.config.AI_PARSE_ENABLED,
        "AI_PARSE_DEFAULT_MODEL": request.app.state.config.AI_PARSE_DEFAULT_MODEL,
        "AI_PARSE_DEFAULT_PROMPT": request.app.state.config.AI_PARSE_DEFAULT_PROMPT,
        "AI_PARSE_CHUNK_BEFORE_LLM": request.app.state.config.AI_PARSE_CHUNK_BEFORE_LLM,
        "AI_PARSE_MAX_CHUNK_SIZE": request.app.state.config.AI_PARSE_MAX_CHUNK_SIZE,
        # Reranking settings
        "RAG_RERANKING_MODEL": request.app.state.config.RAG_RERANKING_MODEL,
        "RAG_RERANKING_ENGINE": request.app.state.config.RAG_RERANKING_ENGINE,
        "RAG_EXTERNAL_RERANKER_URL": request.app.state.config.RAG_EXTERNAL_RERANKER_URL,
        "RAG_EXTERNAL_RERANKER_API_KEY": request.app.state.config.RAG_EXTERNAL_RERANKER_API_KEY,
        # Chunking settings
        "TEXT_SPLITTER": request.app.state.config.TEXT_SPLITTER,
        "CHUNK_SIZE": request.app.state.config.CHUNK_SIZE,
        "CHUNK_OVERLAP": request.app.state.config.CHUNK_OVERLAP,
        # File upload settings
        "FILE_MAX_SIZE": request.app.state.config.FILE_MAX_SIZE,
        "FILE_MAX_COUNT": request.app.state.config.FILE_MAX_COUNT,
        "FILE_IMAGE_COMPRESSION_WIDTH": request.app.state.config.FILE_IMAGE_COMPRESSION_WIDTH,
        "FILE_IMAGE_COMPRESSION_HEIGHT": request.app.state.config.FILE_IMAGE_COMPRESSION_HEIGHT,
        "ALLOWED_FILE_EXTENSIONS": request.app.state.config.ALLOWED_FILE_EXTENSIONS,
        # Integration settings
        "ENABLE_GOOGLE_DRIVE_INTEGRATION": request.app.state.config.ENABLE_GOOGLE_DRIVE_INTEGRATION,
        "ENABLE_ONEDRIVE_INTEGRATION": request.app.state.config.ENABLE_ONEDRIVE_INTEGRATION,
    }


####################################
#
# Document process and retrieval
#
####################################


# Indexing runs in its own few threads. On the event loop it froze every page and
# the health check, and Docker replaced the container (2026-10-24, 2026-12-21). In
# the shared pool, a class's waiting uploads would starve every other sync route.
# Its threads mostly wait for a turn; reading files is real work and has its own few.
_INDEX_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="index")
_READ_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="read")
# Chunks embedded and saved per turn, so a restart loses one turn at most.
_SAVE_EVERY = 8


class _Turns:
    """One file embeds at a time, the one with the least left first: a small upload
    slips between a long file's turns, and long ones finish one after another
    instead of all together at the end. Side by side is no faster (measured)."""

    def __init__(self):
        self._changed = threading.Condition()
        self._left: dict = {}
        self._busy = False
        self._count = 0

    def join(self, left: int) -> int:
        with self._changed:
            self._count += 1
            self._left[self._count] = left
            return self._count

    @contextmanager
    def turn(self, ticket: int, left: int):
        def mine():
            first = min(self._left, key=lambda t: (self._left[t], t))
            return not self._busy and first == ticket

        with self._changed:
            self._left[ticket] = left
            self._changed.wait_for(mine)
            self._busy = True
        try:
            yield
        finally:
            with self._changed:
                self._busy = False
                self._changed.notify_all()

    def leave(self, ticket: int) -> None:
        with self._changed:
            self._left.pop(ticket, None)
            self._changed.notify_all()


_TURNS = _Turns()
# file id -> (chunks saved, chunks in all), while the file is being saved.
PROGRESS: dict = {}
# (collection, hash) of the files being indexed now: a retry must not run beside the first.
_INDEXING: dict = {}


async def _in_pool(pool, func, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(
        pool, partial(func, *args, **kwargs)
    )


def _still_wanted(file_id: str, digest: str, collection_name: str) -> bool:
    """Whether the file still holds this text and its collection still exists. People
    edit and delete while a long file is indexed; its next save must not undo that."""
    file = Files.get_file_by_id(file_id)
    return bool(file and file.hash == digest) and (
        collection_name.startswith("file-")
        or Knowledges.get_knowledge_by_id(collection_name) is not None
    )


def _is_whole(rows: list[dict]) -> bool:
    """Whether these chunks' metadata add up to a finished file. Rows without a
    count were saved in one go, before chunks were saved turn by turn."""
    return any("chunks" not in row for row in rows) or (
        bool(rows) and len(rows) >= rows[0]["chunks"]
    )


def save_docs_to_vector_db(
    request: Request, docs, collection_name, metadata: Optional[dict] = None, **options
) -> bool:
    key, mine = (collection_name, (metadata or {}).get("hash")), object()
    if key[1] and _INDEXING.setdefault(key, mine) is not mine:
        raise ValueError(ERROR_MESSAGES.ALREADY_INDEXING)
    try:
        return _save_docs(request, docs, collection_name, metadata, **options)
    finally:
        if _INDEXING.get(key) is mine:
            del _INDEXING[key]
            PROGRESS.pop(metadata.get("file_id"), None)


def _save_docs(
    request: Request,
    docs,
    collection_name,
    metadata: Optional[dict] = None,
    overwrite: bool = False,
    split: bool = True,
    add: bool = False,
    user=None,
    wanted=lambda: True,
    reuse: bool = True,
) -> bool:
    def _get_docs_info(docs: list[Document]) -> str:
        docs_info = set()

        # Trying to select relevant metadata identifying the document.
        for doc in docs:
            metadata = getattr(doc, "metadata", {})
            doc_name = metadata.get("name", "")
            if not doc_name:
                doc_name = metadata.get("title", "")
            if not doc_name:
                doc_name = metadata.get("source", "")
            if doc_name:
                docs_info.add(doc_name)

        return ", ".join(docs_info)

    log.info(
        f"save_docs_to_vector_db: document {_get_docs_info(docs)} {collection_name}"
    )

    # Check if entries with the same hash (metadata.hash) already exist. A file cut
    # off halfway left some of its chunks: this run finishes it.
    digest = (metadata or {}).get("hash")
    partial_ids = []
    if digest:
        result = factory.VECTOR_DB_CLIENT.query(
            collection_name=collection_name,
            filter={"hash": metadata["hash"]},
        )

        if result is not None:
            existing_doc_ids = result.ids[0]
            if existing_doc_ids and _is_whole(result.metadatas[0]):
                log.info(f"Document with hash {metadata['hash']} already exists")
                raise ValueError(ERROR_MESSAGES.DUPLICATE_CONTENT)
            partial_ids = existing_doc_ids or []

    if split:
        _require_text_splitters()
        if request.app.state.config.TEXT_SPLITTER in ["", "character"]:
            text_splitter = RecursiveCharacterTextSplitter(
                chunk_size=request.app.state.config.CHUNK_SIZE,
                chunk_overlap=request.app.state.config.CHUNK_OVERLAP,
                add_start_index=True,
            )
            docs = text_splitter.split_documents(docs)
        elif request.app.state.config.TEXT_SPLITTER == "token":
            log.info(
                f"Using token text splitter: {request.app.state.config.TIKTOKEN_ENCODING_NAME}"
            )

            tiktoken.get_encoding(str(request.app.state.config.TIKTOKEN_ENCODING_NAME))
            text_splitter = TokenTextSplitter(
                encoding_name=str(request.app.state.config.TIKTOKEN_ENCODING_NAME),
                chunk_size=request.app.state.config.CHUNK_SIZE,
                chunk_overlap=request.app.state.config.CHUNK_OVERLAP,
                add_start_index=True,
            )
            docs = text_splitter.split_documents(docs)
        elif request.app.state.config.TEXT_SPLITTER == "markdown_header":
            log.info("Using markdown header text splitter")

            # Define headers to split on - covering most common markdown header levels
            headers_to_split_on = [
                ("#", "Header 1"),
                ("##", "Header 2"),
                ("###", "Header 3"),
                ("####", "Header 4"),
                ("#####", "Header 5"),
                ("######", "Header 6"),
            ]

            markdown_splitter = MarkdownHeaderTextSplitter(
                headers_to_split_on=headers_to_split_on,
                strip_headers=False,  # Keep headers in content for context
            )

            md_split_docs = []
            for doc in docs:
                md_header_splits = markdown_splitter.split_text(doc.page_content)
                text_splitter = RecursiveCharacterTextSplitter(
                    chunk_size=request.app.state.config.CHUNK_SIZE,
                    chunk_overlap=request.app.state.config.CHUNK_OVERLAP,
                    add_start_index=True,
                )
                md_header_splits = text_splitter.split_documents(md_header_splits)

                # Convert back to Document objects, preserving original metadata
                for split_chunk in md_header_splits:
                    headings_list = []
                    # Extract header values in order based on headers_to_split_on
                    for _, header_meta_key_name in headers_to_split_on:
                        if header_meta_key_name in split_chunk.metadata:
                            headings_list.append(
                                split_chunk.metadata[header_meta_key_name]
                            )

                    md_split_docs.append(
                        Document(
                            page_content=split_chunk.page_content,
                            metadata={**doc.metadata, "headings": headings_list},
                        )
                    )

            docs = md_split_docs
        else:
            raise ValueError(ERROR_MESSAGES.DEFAULT("Invalid text splitter"))

    if len(docs) == 0:
        raise ValueError(ERROR_MESSAGES.EMPTY_CONTENT)

    texts = [doc.page_content for doc in docs]
    metadatas = [
        {
            **doc.metadata,
            **(metadata if metadata else {}),
            **({"chunks": len(docs)} if digest else {}),
            "embedding_config": json.dumps(
                {
                    "engine": request.app.state.config.RAG_EMBEDDING_ENGINE,
                    "model": request.app.state.config.RAG_EMBEDDING_MODEL,
                }
            ),
        }
        for doc in docs
    ]

    # ChromaDB does not like datetime formats
    # for meta-data so convert them to string.
    for metadata in metadatas:
        for key, value in metadata.items():
            if (
                isinstance(value, datetime)
                or isinstance(value, list)
                or isinstance(value, dict)
            ):
                metadata[key] = str(value)

    ticket = None
    try:
        # Vectors already held for these files, here or from the upload itself, are
        # used again: embedding is the slow part, and each chunk needs it once.
        file_ids = {m["file_id"] for m in metadatas if m.get("file_id")}
        known = {}
        sources = [(f"file-{i}", {"file_id": i}) for i in file_ids]
        if partial_ids:
            sources.append((collection_name, {"hash": digest}))
        for name, where in sources if reuse else []:
            for text, row, vector in factory.VECTOR_DB_CLIENT.vectors(name, where):
                known[(text, row.get("embedding_config"))] = vector

        if factory.VECTOR_DB_CLIENT.has_collection(collection_name=collection_name):
            log.info(f"collection {collection_name} already exists")

            # A file's own collection holds one text: another one, or half of one, is
            # replaced. `known` already holds what can be used again.
            if overwrite or (digest and not add):
                factory.VECTOR_DB_CLIENT.delete_collection(
                    collection_name=collection_name
                )
                log.info(f"deleting existing collection {collection_name}")
            elif add is False:
                log.info(
                    f"collection {collection_name} already exists, overwrite is False and add is False"
                )
                return True

        log.info(f"adding to collection {collection_name}")
        embedding_function = get_embedding_function(
            request.app.state.config.RAG_EMBEDDING_ENGINE,
            request.app.state.config.RAG_EMBEDDING_MODEL,
            request.app.state.ef,
            (
                request.app.state.config.RAG_OPENAI_API_BASE_URL
                if request.app.state.config.RAG_EMBEDDING_ENGINE == "openai"
                else (
                    request.app.state.config.RAG_OLLAMA_BASE_URL
                    if request.app.state.config.RAG_EMBEDDING_ENGINE == "ollama"
                    else request.app.state.config.RAG_AZURE_OPENAI_BASE_URL
                )
            ),
            (
                request.app.state.config.RAG_OPENAI_API_KEY
                if request.app.state.config.RAG_EMBEDDING_ENGINE == "openai"
                else (
                    request.app.state.config.RAG_OLLAMA_API_KEY
                    if request.app.state.config.RAG_EMBEDDING_ENGINE == "ollama"
                    else request.app.state.config.RAG_AZURE_OPENAI_API_KEY
                )
            ),
            request.app.state.config.RAG_EMBEDDING_BATCH_SIZE,
            azure_api_version=(
                request.app.state.config.RAG_AZURE_OPENAI_API_VERSION
                if request.app.state.config.RAG_EMBEDDING_ENGINE == "azure_openai"
                else None
            ),
        )

        # A hashed file's ids follow from its content, so a second run lands on the
        # same rows.
        ids = [
            str(
                uuid.uuid5(uuid.NAMESPACE_OID, f"{collection_name}/{digest}/{i}/{text}")
                if digest
                else uuid.uuid4()
            )
            for i, text in enumerate(texts)
        ]
        # Cut under older chunk settings. By hash: Qdrant's client cannot delete by id.
        if add and set(partial_ids) - set(ids):
            factory.VECTOR_DB_CLIENT.delete(
                collection_name=collection_name, filter={"hash": digest}
            )

        vectors = [
            known.get((text, metadatas[i]["embedding_config"]))
            for i, text in enumerate(texts)
        ]
        # An engine set to bigger batches keeps them.
        step = max(_SAVE_EVERY, request.app.state.config.RAG_EMBEDDING_BATCH_SIZE)
        # The same text uploaded by someone else is embedded already, or is right now
        # and finishes first: its saved vectors serve. Only the vectors are used, for
        # text this caller brought along, so nobody sees another person's file.
        twins = (
            [i for i in Files.get_ids_by_hash(digest) if i not in file_ids]
            if digest and reuse
            else []
        )

        def borrow(missing):
            for twin in twins:
                for text, row, vector in factory.VECTOR_DB_CLIENT.vectors(
                    f"file-{twin}", {"file_id": twin}
                ):
                    known[(text, row.get("embedding_config"))] = vector
                for i in missing:
                    vectors[i] = known.get((texts[i], metadatas[i]["embedding_config"]))
                missing = [i for i in missing if vectors[i] is None]
                if not missing:
                    break
            return missing

        def rows(numbers):
            return [
                {
                    "id": ids[i],
                    "text": texts[i],
                    "vector": vectors[i],
                    "metadata": metadatas[i],
                }
                for i in numbers
            ]

        items = []
        ticket = _TURNS.join(vectors.count(None)) if None in vectors else None
        saving = metadatas[0].get("file_id") if digest else None
        if saving:
            PROGRESS[saving] = (0, len(texts))
        for start in range(0, len(texts), step):
            turn = range(start, min(start + step, len(texts)))
            missing = [i for i in turn if vectors[i] is None]
            if missing:
                with _TURNS.turn(ticket, vectors.count(None)):
                    if twins:
                        borrow([i for i, v in enumerate(vectors) if v is None])
                        missing = [i for i in turn if vectors[i] is None]
                    if missing:
                        made = embedding_function(
                            [texts[i].replace("\n", " ") for i in missing],
                            prefix=RAG_EMBEDDING_CONTENT_PREFIX,
                            user=user,
                        )
                        for i, vector in zip(missing, made):
                            vectors[i] = vector
            items += rows(turn)
            if digest:
                if not wanted():
                    raise ValueError(ERROR_MESSAGES.CHANGED_WHILE_INDEXING)
                factory.VECTOR_DB_CLIENT.upsert(
                    collection_name=collection_name, items=items
                )
                items = []
            if saving:
                PROGRESS[saving] = (turn[-1] + 1, len(texts))
        # Saving the same edit twice, or a reindex, clears rows under a running save.
        # Put back what went missing before calling the file finished.
        if digest:
            held = factory.VECTOR_DB_CLIENT.query(
                collection_name=collection_name, filter={"hash": digest}
            )
            here = set(held.ids[0]) if held and held.ids else set()
            lost = [i for i in range(len(texts)) if ids[i] not in here]
            if lost and not wanted():
                raise ValueError(ERROR_MESSAGES.CHANGED_WHILE_INDEXING)
            for start in range(0, len(lost), step):
                factory.VECTOR_DB_CLIENT.upsert(
                    collection_name=collection_name,
                    items=rows(lost[start : start + step]),
                )
        # Without a hash nothing could tell a half-saved text from a whole one.
        if items:
            factory.VECTOR_DB_CLIENT.insert(
                collection_name=collection_name, items=items
            )

        return True
    except Exception as e:
        log.exception(e)
        # A failed add leaves nothing searchable in a knowledge base that does not
        # list the file. The upload's own vectors stay, so a retry is still quick.
        if digest and add:
            try:
                factory.VECTOR_DB_CLIENT.delete(
                    collection_name=collection_name, filter={"hash": digest}
                )
            except Exception as gone:  # some stores refuse an unknown collection
                log.debug(gone)
        raise e
    finally:
        if ticket:
            _TURNS.leave(ticket)


class ProcessFileForm(BaseModel):
    file_id: str
    content: Optional[str] = None
    collection_name: Optional[str] = None
    ingestion_mode: Optional[str] = None  # "plain", "ai_parsed"
    ai_model: Optional[str] = None  # Override admin default model
    ai_prompt: Optional[str] = None  # Override admin default prompt
    reuse: bool = True  # False embeds everything again, for a repair


@router.post("/process/file")
async def process_file(
    request: Request,
    form_data: ProcessFileForm,
    user=Depends(get_verified_user),
):
    # The write twin of F0's read check, before the `try` turns any refusal into
    # a 400: a collection the caller may write, and, when it is not the file's
    # own, a file the caller may read, or anyone could copy a stranger's file
    # into their own knowledge base.
    file = Files.get_file_by_id(form_data.file_id)
    collection_name = form_data.collection_name or (f"file-{file.id}" if file else "")
    if not (
        file
        and can_write_collection(user, collection_name)
        and (collection_name == f"file-{file.id}" or file_allows(user, file))
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    try:
        if form_data.content:
            # Update the content in the file
            # Usage: /files/{file_id}/data/content/update, /files/ (audio file upload pipeline)

            try:
                # /files/{file_id}/data/content/update
                factory.VECTOR_DB_CLIENT.delete_collection(
                    collection_name=f"file-{file.id}"
                )
            except:  # noqa: E722
                # Audio file upload pipeline
                pass

            docs = [
                Document(
                    page_content=form_data.content.replace("<br/>", "\n"),
                    metadata={
                        **file.meta,
                        "name": file.filename,
                        "created_by": file.user_id,
                        "file_id": file.id,
                        "source": file.filename,
                    },
                )
            ]

            text_content = form_data.content
        elif form_data.collection_name:
            # Check if the file has already been processed and save the content
            # Usage: /knowledge/{id}/file/add, /knowledge/{id}/file/update

            result = await _in_pool(
                _READ_POOL,
                factory.VECTOR_DB_CLIENT.query,
                collection_name=f"file-{file.id}",
                filter={"file_id": file.id},
            )

            # Read again: an edit may have landed during that wait, and writing the
            # old text back would undo it.
            file = Files.get_file_by_id(file.id)
            if not file:
                raise ValueError(ERROR_MESSAGES.CHANGED_WHILE_INDEXING)

            if (
                result is not None
                and _is_whole(result.metadatas[0])
                and result.metadatas[0][0].get("hash") == file.hash
            ):
                docs = [
                    Document(
                        page_content=result.documents[0][idx],
                        metadata=result.metadatas[0][idx],
                    )
                    for idx, id in enumerate(result.ids[0])
                ]
            else:
                docs = [
                    Document(
                        page_content=file.data.get("content", ""),
                        metadata={
                            **file.meta,
                            "name": file.filename,
                            "created_by": file.user_id,
                            "file_id": file.id,
                            "source": file.filename,
                        },
                    )
                ]

            text_content = file.data.get("content", "")
        else:
            # Process the file and save the content
            # Usage: /files/
            file_path = file.path
            if file_path:
                file_path = Storage.get_file(file_path)
                loader = Loader(
                    engine=request.app.state.config.CONTENT_EXTRACTION_ENGINE,
                    DATALAB_MARKER_API_KEY=request.app.state.config.DATALAB_MARKER_API_KEY,
                    DATALAB_MARKER_LANGS=request.app.state.config.DATALAB_MARKER_LANGS,
                    DATALAB_MARKER_SKIP_CACHE=request.app.state.config.DATALAB_MARKER_SKIP_CACHE,
                    DATALAB_MARKER_FORCE_OCR=request.app.state.config.DATALAB_MARKER_FORCE_OCR,
                    DATALAB_MARKER_PAGINATE=request.app.state.config.DATALAB_MARKER_PAGINATE,
                    DATALAB_MARKER_STRIP_EXISTING_OCR=request.app.state.config.DATALAB_MARKER_STRIP_EXISTING_OCR,
                    DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION=request.app.state.config.DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION,
                    DATALAB_MARKER_USE_LLM=request.app.state.config.DATALAB_MARKER_USE_LLM,
                    DATALAB_MARKER_OUTPUT_FORMAT=request.app.state.config.DATALAB_MARKER_OUTPUT_FORMAT,
                    EXTERNAL_DOCUMENT_LOADER_URL=request.app.state.config.EXTERNAL_DOCUMENT_LOADER_URL,
                    EXTERNAL_DOCUMENT_LOADER_API_KEY=request.app.state.config.EXTERNAL_DOCUMENT_LOADER_API_KEY,
                    TIKA_SERVER_URL=request.app.state.config.TIKA_SERVER_URL,
                    DOCLING_SERVER_URL=request.app.state.config.DOCLING_SERVER_URL,
                    DOCLING_PARAMS={
                        "ocr_engine": request.app.state.config.DOCLING_OCR_ENGINE,
                        "ocr_lang": request.app.state.config.DOCLING_OCR_LANG,
                        "do_picture_description": request.app.state.config.DOCLING_DO_PICTURE_DESCRIPTION,
                        "picture_description_mode": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_MODE,
                        "picture_description_local": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_LOCAL,
                        "picture_description_api": request.app.state.config.DOCLING_PICTURE_DESCRIPTION_API,
                    },
                    PDF_EXTRACT_IMAGES=request.app.state.config.PDF_EXTRACT_IMAGES,
                    DOCUMENT_INTELLIGENCE_ENDPOINT=request.app.state.config.DOCUMENT_INTELLIGENCE_ENDPOINT,
                    DOCUMENT_INTELLIGENCE_KEY=request.app.state.config.DOCUMENT_INTELLIGENCE_KEY,
                    MISTRAL_OCR_API_KEY=request.app.state.config.MISTRAL_OCR_API_KEY,
                )
                docs = await _in_pool(
                    _READ_POOL,
                    loader.load,
                    file.filename,
                    file.meta.get("content_type"),
                    file_path,
                )

                docs = [
                    Document(
                        page_content=doc.page_content,
                        metadata={
                            **doc.metadata,
                            "name": file.filename,
                            "created_by": file.user_id,
                            "file_id": file.id,
                            "source": file.filename,
                        },
                    )
                    for doc in docs
                ]
            else:
                docs = [
                    Document(
                        page_content=file.data.get("content", ""),
                        metadata={
                            **file.meta,
                            "name": file.filename,
                            "created_by": file.user_id,
                            "file_id": file.id,
                            "source": file.filename,
                        },
                    )
                ]
            text_content = " ".join([doc.page_content for doc in docs])

        # AI Document Parsing — LLM post-processing
        if (
            form_data.ingestion_mode == "ai_parsed"
            and request.app.state.config.AI_PARSE_ENABLED
        ):
            model_id = (
                form_data.ai_model or request.app.state.config.AI_PARSE_DEFAULT_MODEL
            )
            prompt = (
                form_data.ai_prompt
                or request.app.state.config.AI_PARSE_DEFAULT_PROMPT
                or DEFAULT_AI_PARSE_PROMPT
            )
            if model_id:
                text_content = await ai_parse_content(
                    app=request.app,
                    raw_text=text_content,
                    model_id=model_id,
                    prompt=prompt,
                    user=user,
                    chunk_before_llm=request.app.state.config.AI_PARSE_CHUNK_BEFORE_LLM,
                    max_chunk_size=request.app.state.config.AI_PARSE_MAX_CHUNK_SIZE,
                )
                # Rebuild docs with AI-parsed content
                docs = [
                    Document(
                        page_content=text_content,
                        metadata={
                            **file.meta,
                            "name": file.filename,
                            "created_by": file.user_id,
                            "file_id": file.id,
                            "source": file.filename,
                            "ai_parsed": True,
                        },
                    )
                ]

        log.debug(f"text_content: {text_content}")
        Files.update_file_data_by_id(
            file.id,
            {"content": text_content},
        )

        hash = calculate_sha256_string(text_content)
        Files.update_file_hash_by_id(file.id, hash)

        if not request.app.state.config.BYPASS_EMBEDDING_AND_RETRIEVAL:
            try:
                result = await _in_pool(
                    _INDEX_POOL,
                    save_docs_to_vector_db,
                    request,
                    docs=docs,
                    collection_name=collection_name,
                    metadata={
                        "file_id": file.id,
                        "name": file.filename,
                        "hash": hash,
                    },
                    add=(True if form_data.collection_name else False),
                    user=user,
                    wanted=lambda: _still_wanted(file.id, hash, collection_name),
                    reuse=form_data.reuse,
                )

                if result:
                    Files.update_file_metadata_by_id(
                        file.id,
                        {
                            "collection_name": collection_name,
                        },
                    )

                    return {
                        "status": True,
                        "collection_name": collection_name,
                        "filename": file.filename,
                        "content": text_content,
                    }
            except Exception as e:
                raise e
        else:
            return {
                "status": True,
                "collection_name": None,
                "filename": file.filename,
                "content": text_content,
            }

    except EndpointUnreachable:
        # Let the FastAPI exception handler in main.py convert this to a
        # structured 503 naming the bad URL and pointing at /admin/diagnostics.
        # The previous blanket `except Exception` here was the surface that
        # turned an embedding-endpoint outage into a misleading
        # `400: 'NoneType' object is not iterable` for the operator.
        raise
    except HTTPException:
        raise  # a deliberate status, such as a missing Sprig's 503, keeps its code and words
    except Exception as e:
        log.exception(e)
        if "No pandoc was found" in str(e):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.PANDOC_NOT_INSTALLED,
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            )


class ProcessTextForm(BaseModel):
    name: str
    content: str
    collection_name: Optional[str] = None


@router.post("/process/text")
def process_text(
    request: Request,
    form_data: ProcessTextForm,
    user=Depends(get_verified_user),
):
    collection_name = form_data.collection_name
    if collection_name is None:
        collection_name = calculate_sha256_string(form_data.content)

    docs = [
        Document(
            page_content=form_data.content,
            metadata={"name": form_data.name, "created_by": user.id},
        )
    ]
    text_content = form_data.content
    log.debug(f"text_content: {text_content}")

    result = save_docs_to_vector_db(request, docs, collection_name, user=user)
    if result:
        return {
            "status": True,
            "collection_name": collection_name,
            "content": text_content,
        }
    else:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DEFAULT(),
        )


@router.post("/process/youtube")
def process_youtube_video(
    request: Request, form_data: ProcessUrlForm, user=Depends(get_verified_user)
):
    try:
        collection_name = form_data.collection_name
        if not collection_name:
            collection_name = calculate_sha256_string(form_data.url)[:63]

        loader = YoutubeLoader(
            form_data.url,
            language=request.app.state.config.YOUTUBE_LOADER_LANGUAGE,
            proxy_url=request.app.state.config.YOUTUBE_LOADER_PROXY_URL,
        )

        docs = loader.load()
        content = " ".join([doc.page_content for doc in docs])
        log.debug(f"text_content: {content}")

        save_docs_to_vector_db(
            request, docs, collection_name, overwrite=True, user=user
        )

        return {
            "status": True,
            "collection_name": collection_name,
            "filename": form_data.url,
            "file": {
                "data": {
                    "content": content,
                },
                "meta": {
                    "name": form_data.url,
                },
            },
        }
    except HTTPException:
        raise  # a deliberate status, such as a missing Sprig's 503, keeps its code and words
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e),
        )


@router.post("/process/web")
def process_web(
    request: Request, form_data: ProcessUrlForm, user=Depends(get_verified_user)
):
    try:
        collection_name = form_data.collection_name
        if not collection_name:
            collection_name = calculate_sha256_string(form_data.url)[:63]

        loader = get_web_loader(
            form_data.url,
            verify_ssl=request.app.state.config.ENABLE_WEB_LOADER_SSL_VERIFICATION,
            requests_per_second=request.app.state.config.WEB_SEARCH_CONCURRENT_REQUESTS,
        )
        docs = loader.load()
        content = " ".join([doc.page_content for doc in docs])

        log.debug(f"text_content: {content}")

        if not request.app.state.config.BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL:
            save_docs_to_vector_db(
                request, docs, collection_name, overwrite=True, user=user
            )
        else:
            collection_name = None

        return {
            "status": True,
            "collection_name": collection_name,
            "filename": form_data.url,
            "file": {
                "data": {
                    "content": content,
                },
                "meta": {
                    "name": form_data.url,
                    "source": form_data.url,
                },
            },
        }
    except HTTPException:
        raise  # a deliberate status, such as a missing Sprig's 503, keeps its code and words
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e),
        )


class QueryDocForm(BaseModel):
    collection_name: str
    query: str
    k: Optional[int] = None
    k_reranker: Optional[int] = None
    r: Optional[float] = None
    hybrid: Optional[bool] = None


@router.post("/query/doc")
def query_doc_handler(
    request: Request,
    form_data: QueryDocForm,
    user=Depends(get_verified_user),
):
    if not can_read_collection(user, form_data.collection_name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    factory.require_vector_db()
    try:
        if request.app.state.config.ENABLE_RAG_HYBRID_SEARCH:
            collection_results = {}
            collection_results[form_data.collection_name] = (
                factory.VECTOR_DB_CLIENT.get(collection_name=form_data.collection_name)
            )
            return query_doc_with_hybrid_search(
                collection_name=form_data.collection_name,
                collection_result=collection_results[form_data.collection_name],
                query=form_data.query,
                embedding_function=lambda query, prefix: (
                    request.app.state.EMBEDDING_FUNCTION(
                        query, prefix=prefix, user=user
                    )
                ),
                k=form_data.k if form_data.k else request.app.state.config.TOP_K,
                reranking_function=(
                    (
                        lambda sentences: request.app.state.RERANKING_FUNCTION(
                            sentences, user=user
                        )
                    )
                    if request.app.state.RERANKING_FUNCTION
                    else None
                ),
                k_reranker=form_data.k_reranker
                or request.app.state.config.TOP_K_RERANKER,
                r=(
                    form_data.r
                    if form_data.r
                    else request.app.state.config.RELEVANCE_THRESHOLD
                ),
                hybrid_bm25_weight=(
                    form_data.hybrid_bm25_weight
                    if form_data.hybrid_bm25_weight
                    else request.app.state.config.HYBRID_BM25_WEIGHT
                ),
                user=user,
            )
        else:
            return query_doc(
                collection_name=form_data.collection_name,
                query_embedding=request.app.state.EMBEDDING_FUNCTION(
                    form_data.query, prefix=RAG_EMBEDDING_QUERY_PREFIX, user=user
                ),
                k=form_data.k if form_data.k else request.app.state.config.TOP_K,
                user=user,
            )
    except HTTPException:
        raise  # a deliberate status, such as a missing Sprig's 503, keeps its code and words
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e),
        )


class QueryCollectionsForm(BaseModel):
    collection_names: list[str]
    query: str
    k: Optional[int] = None
    k_reranker: Optional[int] = None
    r: Optional[float] = None
    hybrid: Optional[bool] = None
    hybrid_bm25_weight: Optional[float] = None


@router.post("/query/collection")
def query_collection_handler(
    request: Request,
    form_data: QueryCollectionsForm,
    user=Depends(get_verified_user),
):
    if not all(can_read_collection(user, name) for name in form_data.collection_names):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    # query_collection swallows a missing client and answers 200 with no hits,
    # which reads as "nothing matched" instead of "search is off".
    factory.require_vector_db()
    try:
        if request.app.state.config.ENABLE_RAG_HYBRID_SEARCH:
            return query_collection_with_hybrid_search(
                collection_names=form_data.collection_names,
                queries=[form_data.query],
                embedding_function=lambda query, prefix: (
                    request.app.state.EMBEDDING_FUNCTION(
                        query, prefix=prefix, user=user
                    )
                ),
                k=form_data.k if form_data.k else request.app.state.config.TOP_K,
                reranking_function=(
                    (
                        lambda sentences: request.app.state.RERANKING_FUNCTION(
                            sentences, user=user
                        )
                    )
                    if request.app.state.RERANKING_FUNCTION
                    else None
                ),
                k_reranker=form_data.k_reranker
                or request.app.state.config.TOP_K_RERANKER,
                r=(
                    form_data.r
                    if form_data.r
                    else request.app.state.config.RELEVANCE_THRESHOLD
                ),
                hybrid_bm25_weight=(
                    form_data.hybrid_bm25_weight
                    if form_data.hybrid_bm25_weight
                    else request.app.state.config.HYBRID_BM25_WEIGHT
                ),
            )
        else:
            return query_collection(
                collection_names=form_data.collection_names,
                queries=[form_data.query],
                embedding_function=lambda query, prefix: (
                    request.app.state.EMBEDDING_FUNCTION(
                        query, prefix=prefix, user=user
                    )
                ),
                k=form_data.k if form_data.k else request.app.state.config.TOP_K,
            )

    except HTTPException:
        raise  # a deliberate status, such as a missing Sprig's 503, keeps its code and words
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e),
        )


####################################
#
# Vector DB operations
#
####################################


class DeleteForm(BaseModel):
    collection_name: str
    file_id: str


@router.post("/delete")
def delete_entries_from_collection(form_data: DeleteForm, user=Depends(get_admin_user)):
    try:
        if factory.VECTOR_DB_CLIENT.has_collection(
            collection_name=form_data.collection_name
        ):
            file = Files.get_file_by_id(form_data.file_id)
            hash = file.hash

            factory.VECTOR_DB_CLIENT.delete(
                collection_name=form_data.collection_name,
                metadata={"hash": hash},
            )
            return {"status": True}
        else:
            return {"status": False}
    except Exception as e:
        log.exception(e)
        return {"status": False}


@router.post("/reset/db")
def reset_vector_db(user=Depends(get_admin_user)):
    factory.VECTOR_DB_CLIENT.reset()
    Knowledges.delete_all_knowledge()


@router.post("/reset/uploads")
def reset_upload_dir(user=Depends(get_admin_user)) -> bool:
    folder = f"{UPLOAD_DIR}"
    try:
        # Check if the directory exists
        if os.path.exists(folder):
            # Iterate over all the files and directories in the specified directory
            for filename in os.listdir(folder):
                file_path = os.path.join(folder, filename)
                try:
                    if os.path.isfile(file_path) or os.path.islink(file_path):
                        os.unlink(file_path)  # Remove the file or link
                    elif os.path.isdir(file_path):
                        shutil.rmtree(file_path)  # Remove the directory
                except Exception as e:
                    log.exception(f"Failed to delete {file_path}. Reason: {e}")
        else:
            log.warning(f"The directory {folder} does not exist")
    except Exception as e:
        log.exception(f"Failed to process the directory {folder}. Reason: {e}")
    return True


if ENV == "dev":

    @router.get("/ef/{text}")
    async def get_embeddings(request: Request, text: Optional[str] = "Hello World!"):
        return {
            "result": request.app.state.EMBEDDING_FUNCTION(
                text, prefix=RAG_EMBEDDING_QUERY_PREFIX
            )
        }


class BatchProcessFilesForm(BaseModel):
    files: List[FileModel]
    collection_name: str


class BatchProcessFilesResult(BaseModel):
    file_id: str
    status: str
    error: Optional[str] = None


class BatchProcessFilesResponse(BaseModel):
    results: List[BatchProcessFilesResult]
    errors: List[BatchProcessFilesResult]


@router.post("/process/files/batch")
def process_files_batch(
    request: Request,
    form_data: BatchProcessFilesForm,
    user=Depends(get_verified_user),
) -> BatchProcessFilesResponse:
    """
    Process a batch of files and save them to the vector database.
    """
    results: List[BatchProcessFilesResult] = []
    errors: List[BatchProcessFilesResult] = []
    collection_name = form_data.collection_name

    # The same rule as process_file. The files are read from the database, never
    # from the request: a caller could name anybody's file and rewrite its text.
    files = [Files.get_file_by_id(file.id) for file in form_data.files]
    if not (
        can_write_collection(user, collection_name)
        and all(file and file_allows(user, file) for file in files)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    # Prepare all documents first
    all_docs: List[Document] = []
    for file in files:
        try:
            text_content = (file.data or {}).get("content", "")

            docs: List[Document] = [
                Document(
                    page_content=text_content.replace("<br/>", "\n"),
                    metadata={
                        **file.meta,
                        "name": file.filename,
                        "created_by": file.user_id,
                        "file_id": file.id,
                        "source": file.filename,
                    },
                )
            ]

            hash = calculate_sha256_string(text_content)
            Files.update_file_hash_by_id(file.id, hash)

            all_docs.extend(docs)
            results.append(BatchProcessFilesResult(file_id=file.id, status="prepared"))

        except Exception as e:
            log.error(f"process_files_batch: Error processing file {file.id}: {str(e)}")
            errors.append(
                BatchProcessFilesResult(file_id=file.id, status="failed", error=str(e))
            )

    # Save all documents in one batch
    if all_docs:
        try:
            save_docs_to_vector_db(
                request=request,
                docs=all_docs,
                collection_name=collection_name,
                add=True,
                user=user,
            )

            # Update all files with collection name
            for result in results:
                Files.update_file_metadata_by_id(
                    result.file_id, {"collection_name": collection_name}
                )
                result.status = "completed"

        except Exception as e:
            log.error(
                f"process_files_batch: Error saving documents to vector DB: {str(e)}"
            )
            for result in results:
                result.status = "failed"
                errors.append(
                    BatchProcessFilesResult(file_id=result.file_id, error=str(e))
                )

    return BatchProcessFilesResponse(results=results, errors=errors)
