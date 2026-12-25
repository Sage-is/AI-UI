from typing import List, Optional
from contextlib import contextmanager
from pydantic import BaseModel
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
import asyncio
import hashlib
import logging
import threading

from sage_is_ai.models.knowledge import (
    Knowledges,
    KnowledgeForm,
    KnowledgeResponse,
    KnowledgeUserResponse,
)
from sage_is_ai.models.files import Files, FileModel, FileMetadataResponse
from sage_is_ai.models.users import Users
from sage_is_ai.retrieval.utils import file_allows
from sage_is_ai.retrieval.vector import factory
from sage_is_ai.retrieval.vector.factory import require_vector_db
from sage_is_ai.routers.files import process_upload, upload_file
from sage_is_ai.routers.retrieval import (
    PROGRESS,
    process_file,
    ProcessFileForm,
    process_files_batch,
    BatchProcessFilesForm,
)

from sage_is_ai.constants import ERROR_MESSAGES
from sage_is_ai.utils.auth import get_verified_user
from sage_is_ai.utils.access_control import (
    has_access,
    has_facilitator_access,
    has_permission,
)


from sage_is_ai.env import SRC_LOG_LEVELS
from sage_is_ai.models.models import Models, ModelForm


log = logging.getLogger(__name__)
log.setLevel(SRC_LOG_LEVELS["MODELS"])

router = APIRouter()

############################
# getKnowledgeBases
############################


@router.get("/", response_model=list[KnowledgeUserResponse])
async def get_knowledge(user=Depends(get_verified_user)):
    knowledge_bases = []

    if user.role == "admin":
        knowledge_bases = Knowledges.get_knowledge_bases()
    elif user.role == "facilitator":
        # Facilitators see their own + group-accessible resources
        all_bases = Knowledges.get_knowledge_bases()
        knowledge_bases = [
            kb
            for kb in all_bases
            if kb.user_id == user.id
            or has_access(user.id, "read", kb.access_control)
            or has_facilitator_access(user.id, "read", kb.access_control)
        ]
    else:
        knowledge_bases = Knowledges.get_knowledge_bases_by_user_id(user.id, "read")

    # Get files for each knowledge base
    knowledge_with_files = []
    for knowledge_base in knowledge_bases:
        files = []
        if knowledge_base.data:
            files = Files.get_file_metadatas_by_ids(
                knowledge_base.data.get("file_ids", [])
            )

            # Check if all files exist
            if len(files) != len(knowledge_base.data.get("file_ids", [])):
                missing_files = list(
                    set(knowledge_base.data.get("file_ids", []))
                    - set([file.id for file in files])
                )
                if missing_files:
                    data = knowledge_base.data or {}
                    file_ids = data.get("file_ids", [])

                    for missing_file in missing_files:
                        file_ids.remove(missing_file)

                    data["file_ids"] = file_ids
                    Knowledges.update_knowledge_data_by_id(
                        id=knowledge_base.id, data=data
                    )

                    files = Files.get_file_metadatas_by_ids(file_ids)

        knowledge_with_files.append(
            KnowledgeUserResponse(
                **knowledge_base.model_dump(),
                files=files,
            )
        )

    return knowledge_with_files


@router.get("/list", response_model=list[KnowledgeUserResponse])
async def get_knowledge_list(user=Depends(get_verified_user)):
    knowledge_bases = []

    if user.role == "admin":
        knowledge_bases = Knowledges.get_knowledge_bases()
    elif user.role == "facilitator":
        all_bases = Knowledges.get_knowledge_bases()
        knowledge_bases = [
            kb
            for kb in all_bases
            if kb.user_id == user.id
            or has_access(user.id, "write", kb.access_control)
            or has_facilitator_access(user.id, "write", kb.access_control)
        ]
    else:
        knowledge_bases = Knowledges.get_knowledge_bases_by_user_id(user.id, "write")

    # Get files for each knowledge base
    knowledge_with_files = []
    for knowledge_base in knowledge_bases:
        files = []
        if knowledge_base.data:
            files = Files.get_file_metadatas_by_ids(
                knowledge_base.data.get("file_ids", [])
            )

            # Check if all files exist
            if len(files) != len(knowledge_base.data.get("file_ids", [])):
                missing_files = list(
                    set(knowledge_base.data.get("file_ids", []))
                    - set([file.id for file in files])
                )
                if missing_files:
                    data = knowledge_base.data or {}
                    file_ids = data.get("file_ids", [])

                    for missing_file in missing_files:
                        file_ids.remove(missing_file)

                    data["file_ids"] = file_ids
                    Knowledges.update_knowledge_data_by_id(
                        id=knowledge_base.id, data=data
                    )

                    files = Files.get_file_metadatas_by_ids(file_ids)

        knowledge_with_files.append(
            KnowledgeUserResponse(
                **knowledge_base.model_dump(),
                files=files,
            )
        )
    return knowledge_with_files


############################
# CreateNewKnowledge
############################


@router.post("/create", response_model=Optional[KnowledgeResponse])
async def create_new_knowledge(
    request: Request, form_data: KnowledgeForm, user=Depends(get_verified_user)
):
    if user.role != "admin" and not has_permission(
        user.id, "workshop.knowledge", request.app.state.config.USER_PERMISSIONS
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    # Files come through their own routes, which check them: a list sent here could
    # name anybody's.
    form_data.data = None
    knowledge = Knowledges.insert_new_knowledge(user.id, form_data)

    if knowledge:
        return knowledge
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.FILE_EXISTS,
        )


############################
# ReindexKnowledgeFiles
############################


@router.post("/reindex", response_model=bool)
async def reindex_knowledge_files(request: Request, user=Depends(get_verified_user)):
    require_vector_db()
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.UNAUTHORIZED,
        )

    knowledge_bases = Knowledges.get_knowledge_bases()

    log.info(f"Starting reindexing for {len(knowledge_bases)} knowledge bases")

    skipped_knowledge_bases = []

    for knowledge_base in knowledge_bases:
        # A knowledge base with no file list (data null, or not a dict; every
        # new one starts that way) has nothing to index: it is skipped and
        # reported, never deleted. Until 3.3.0 this branch deleted it.
        if not knowledge_base.data or not isinstance(knowledge_base.data, dict):
            log.warning(
                f"Knowledge base {knowledge_base.id} has no data or invalid data ({knowledge_base.data!r}). Skipped."
            )
            skipped_knowledge_bases.append(knowledge_base.id)
            continue

        try:
            file_ids = knowledge_base.data.get("file_ids", [])
            files = Files.get_files_by_ids(file_ids)
            try:
                if factory.VECTOR_DB_CLIENT.has_collection(
                    collection_name=knowledge_base.id
                ):
                    factory.VECTOR_DB_CLIENT.delete_collection(
                        collection_name=knowledge_base.id
                    )
            except Exception as e:
                log.error(f"Error deleting collection {knowledge_base.id}: {str(e)}")
                continue  # Skip, don't raise

            failed_files = []
            for file in files:
                try:
                    await process_file(
                        request,
                        ProcessFileForm(
                            file_id=file.id,
                            collection_name=knowledge_base.id,
                            reuse=False,  # this route is the repair
                        ),
                        user=user,
                    )
                except Exception as e:
                    log.error(
                        f"Error processing file {file.filename} (ID: {file.id}): {str(e)}"
                    )
                    failed_files.append({"file_id": file.id, "error": str(e)})
                    continue

        except Exception as e:
            log.error(f"Error processing knowledge base {knowledge_base.id}: {str(e)}")
            # Don't raise, just continue
            continue

        if failed_files:
            log.warning(
                f"Failed to process {len(failed_files)} files in knowledge base {knowledge_base.id}"
            )
            for failed in failed_files:
                log.warning(f"File ID: {failed['file_id']}, Error: {failed['error']}")

    log.info(
        f"Reindexing completed. Skipped {len(skipped_knowledge_bases)} knowledge bases with no data: {skipped_knowledge_bases}"
    )
    return True


############################
# GetKnowledgeById
############################


class KnowledgeFilesResponse(KnowledgeResponse):
    files: list[FileMetadataResponse]


@router.get("/{id}", response_model=Optional[KnowledgeFilesResponse])
async def get_knowledge_by_id(id: str, user=Depends(get_verified_user)):
    knowledge = Knowledges.get_knowledge_by_id(id=id)

    if knowledge:
        if (
            user.role == "admin"
            or knowledge.user_id == user.id
            or has_access(user.id, "read", knowledge.access_control)
        ):
            file_ids = knowledge.data.get("file_ids", []) if knowledge.data else []
            files = Files.get_file_metadatas_by_ids(file_ids)

            return KnowledgeFilesResponse(
                **knowledge.model_dump(),
                files=files,
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


############################
# UpdateKnowledgeById
############################


@router.post("/{id}/update", response_model=Optional[KnowledgeFilesResponse])
async def update_knowledge_by_id(
    id: str,
    form_data: KnowledgeForm,
    user=Depends(get_verified_user),
):
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    # Is the user the original creator, in a group with write access, or an admin
    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    # The files have routes of their own. A page's copy of the list is as old as the
    # page: saving a new name with it dropped files added since.
    form_data.data = knowledge.data
    knowledge = Knowledges.update_knowledge_by_id(id=id, form_data=form_data)
    if knowledge:
        file_ids = knowledge.data.get("file_ids", []) if knowledge.data else []
        files = Files.get_files_by_ids(file_ids)

        return KnowledgeFilesResponse(
            **knowledge.model_dump(),
            files=files,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ID_TAKEN,
        )


############################
# Files added in the background
############################

# A knowledge base's data holds two lists: `file_ids`, the files it has, and
# `pending`, those uploaded to it and not indexed yet. `pending` outlives a restart;
# _JOBS does not, so a pending file without a job was cut off. Nothing restarts by
# itself: a file that brings the box down would do it again at every boot.
# One worker only, the default: a second one would call the first one's jobs cut off.
_LISTS = threading.Lock()
_JOBS: dict[str, dict] = {}
_TASKS: set = set()


def _lists(knowledge) -> dict:
    data = knowledge.data or {}
    return {
        **data,
        "file_ids": list(data.get("file_ids") or []),
        "pending": list(data.get("pending") or []),
    }


def _edit_lists(id: str, *, add=None, wait=None, drop=None, if_pending=False):
    """Move one file between the lists, on a fresh read: others edit them too."""
    with _LISTS:
        knowledge = Knowledges.get_knowledge_by_id(id=id)
        if not knowledge:
            return None
        data = _lists(knowledge)
        file_id = add or wait or drop
        if if_pending and file_id not in data["pending"]:
            return None
        for name in ("file_ids", "pending"):
            data[name] = [f for f in data[name] if f != file_id]
        if add or wait:
            data["file_ids" if add else "pending"].append(file_id)
        return Knowledges.update_knowledge_data_by_id(id=id, data=data)


def _knowledge_for(id: str, user, access: str = "write"):
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge or (
        knowledge.user_id != user.id
        and not has_access(user.id, access, knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED if knowledge else ERROR_MESSAGES.NOT_FOUND,
        )
    return knowledge


def _refuse_twin(knowledge, sha256: str) -> None:
    """Say at once when this knowledge base has the same file, or is getting it."""
    lists = _lists(knowledge)
    for name, words in (
        ("file_ids", ERROR_MESSAGES.FILE_IN_KNOWLEDGE),
        ("pending", ERROR_MESSAGES.FILE_COMING_TO_KNOWLEDGE),
    ):
        for file in Files.get_file_metadatas_by_ids(lists[name]):
            if (file.meta or {}).get("sha256") == sha256:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=words)


# (knowledge base, sha256) of the uploads being stored now.
_ARRIVING: set[tuple[str, str]] = set()


@contextmanager
def _arriving(id: str, sha256: str):
    """Storing a file takes a while, and only then is it on a list `_refuse_twin` reads."""
    key = (id, sha256)
    if key in _ARRIVING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=ERROR_MESSAGES.FILE_COMING_TO_KNOWLEDGE,
        )
    _ARRIVING.add(key)
    try:
        yield
    finally:
        _ARRIVING.discard(key)


async def _index_job(request: Request, id: str, file_id: str, user) -> None:
    def expected():
        """Removing the file or resetting the knowledge base calls the job off."""
        knowledge = Knowledges.get_knowledge_by_id(id=id)
        return knowledge and file_id in _lists(knowledge)["pending"]

    try:
        file = Files.get_file_by_id(file_id)
        # Its own collection first, unless an earlier run finished that.
        if file and not file.meta.get("collection_name"):
            await process_upload(request, file, user)
        if expected():
            file = Files.get_file_by_id(file_id)
            if not file or not file.data:
                raise ValueError(ERROR_MESSAGES.FILE_NOT_PROCESSED)
            form = ProcessFileForm(file_id=file_id, collection_name=id)
            await process_file(request, form, user=user)
            if not _edit_lists(id, add=file_id, if_pending=True):
                await run_in_threadpool(
                    factory.VECTOR_DB_CLIENT.delete,
                    collection_name=id,
                    filter={"file_id": file_id},
                )
        _JOBS.pop(file_id, None)
    except Exception as e:
        log.exception(e)
        if expected():
            _JOBS[file_id] = {"error": str(getattr(e, "detail", None) or e)}
        else:  # removed meanwhile: nobody is waiting for it
            _JOBS.pop(file_id, None)


def _start_job(request: Request, id: str, file_id: str, user) -> None:
    _JOBS[file_id] = {}
    task = asyncio.create_task(_index_job(request, id, file_id, user))
    _TASKS.add(task)  # asyncio keeps only a weak reference
    task.add_done_callback(_TASKS.discard)


class IndexingFile(BaseModel):
    id: str
    name: str
    state: str  # "indexing", "failed", "interrupted"
    done: int = 0
    total: int = 0
    error: str = ""


@router.get("/{id}/indexing", response_model=list[IndexingFile])
async def get_indexing_files(id: str, user=Depends(get_verified_user)):
    pending = _lists(_knowledge_for(id, user, "read"))["pending"]
    out = []
    for file in Files.get_file_metadatas_by_ids(pending):
        job = _JOBS.get(file.id)
        error = (job or {}).get("error", "")
        done, total = PROGRESS.get(file.id, (0, 0))
        out.append(
            IndexingFile(
                id=file.id,
                name=(file.meta or {}).get("name") or "",
                state="interrupted" if job is None else "failed" if error else "indexing",
                done=done,
                total=total,
                error=error,
            )
        )
    return out


@router.get("/{id}/same/{sha256}", response_model=bool)
async def check_same_file(id: str, sha256: str, user=Depends(get_verified_user)):
    """409, with the words to show, when the file need not be sent at all."""
    _refuse_twin(_knowledge_for(id, user), sha256)
    return True


@router.post("/{id}/files", response_model=IndexingFile)
async def upload_file_to_knowledge(
    request: Request,
    id: str,
    file: UploadFile = File(...),
    metadata: Optional[str] = Form(None),
    user=Depends(get_verified_user),
):
    """Store a file and answer at once; it is read and indexed in the background."""
    require_vector_db()
    _knowledge_for(id, user)
    digest = await asyncio.to_thread(hashlib.file_digest, file.file, "sha256")
    sha256 = digest.hexdigest()
    file.file.seek(0)
    _refuse_twin(_knowledge_for(id, user), sha256)
    with _arriving(id, sha256):
        item = await upload_file(
            request, file, metadata=metadata, process=False, user=user
        )
        Files.update_file_metadata_by_id(item.id, {"sha256": sha256})
        _edit_lists(id, wait=item.id)
    _start_job(request, id, item.id, user)
    return IndexingFile(id=item.id, name=item.filename, state="indexing")


@router.post("/{id}/indexing/{file_id}", response_model=bool)
async def retry_indexing_file(
    request: Request, id: str, file_id: str, user=Depends(get_verified_user)
):
    require_vector_db()
    if file_id not in _lists(_knowledge_for(id, user))["pending"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.NOT_FOUND
        )
    if _JOBS.get(file_id) != {}:  # {} is a job that is running
        # As the person who uploaded it: until it is in, only they may read it, and
        # any editor may press the button.
        file = Files.get_file_by_id(file_id)
        owner = Users.get_user_by_id(file.user_id) if file else None
        _start_job(request, id, file_id, owner or user)
    return True


############################
# AddFileToKnowledge
############################


class KnowledgeFileIdForm(BaseModel):
    file_id: str


@router.post("/{id}/file/add", response_model=Optional[KnowledgeFilesResponse])
async def add_file_to_knowledge_by_id(
    request: Request,
    id: str,
    form_data: KnowledgeFileIdForm,
    user=Depends(get_verified_user),
):
    knowledge = Knowledges.get_knowledge_by_id(id=id)

    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    file = Files.get_file_by_id(form_data.file_id)
    if not file:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    if not file.data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.FILE_NOT_PROCESSED,
        )

    # Add content to the vector database
    require_vector_db()
    try:
        await process_file(
            request,
            ProcessFileForm(file_id=form_data.file_id, collection_name=id),
            user=user,
        )
    except HTTPException:
        raise  # a deliberate status, such as a missing Sprig's 503, keeps its code and words
    except Exception as e:
        log.debug(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    knowledge = _edit_lists(id, add=form_data.file_id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    return KnowledgeFilesResponse(
        **knowledge.model_dump(),
        files=Files.get_file_metadatas_by_ids(knowledge.data["file_ids"]),
    )


@router.post("/{id}/file/update", response_model=Optional[KnowledgeFilesResponse])
async def update_file_from_knowledge_by_id(
    request: Request,
    id: str,
    form_data: KnowledgeFileIdForm,
    user=Depends(get_verified_user),
):
    require_vector_db()
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    file = Files.get_file_by_id(form_data.file_id)
    if not file:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    # Remove content from the vector database
    await run_in_threadpool(
        factory.VECTOR_DB_CLIENT.delete,
        collection_name=knowledge.id,
        filter={"file_id": form_data.file_id},
    )

    # Add content to the vector database
    try:
        await process_file(
            request,
            ProcessFileForm(file_id=form_data.file_id, collection_name=id),
            user=user,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    if knowledge:
        data = knowledge.data or {}
        file_ids = data.get("file_ids", [])

        files = Files.get_file_metadatas_by_ids(file_ids)

        return KnowledgeFilesResponse(
            **knowledge.model_dump(),
            files=files,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )


############################
# RemoveFileFromKnowledge
############################


@router.post("/{id}/file/remove", response_model=Optional[KnowledgeFilesResponse])
def remove_file_from_knowledge_by_id(
    id: str,
    form_data: KnowledgeFileIdForm,
    user=Depends(get_verified_user),
):
    require_vector_db()
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    file = Files.get_file_by_id(form_data.file_id)
    if not file:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    # First, or write access to one knowledge base could delete anybody's file.
    listed = _lists(knowledge)
    if form_data.file_id not in listed["file_ids"] + listed["pending"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT("file_id"),
        )

    # Remove content from the vector database
    try:
        factory.VECTOR_DB_CLIENT.delete(
            collection_name=knowledge.id, filter={"file_id": form_data.file_id}
        )
    except Exception as e:
        log.debug("This was most likely caused by bypassing embedding processing")
        log.debug(e)
        pass

    try:
        # Remove the file's collection from vector database
        file_collection = f"file-{form_data.file_id}"
        if factory.VECTOR_DB_CLIENT.has_collection(collection_name=file_collection):
            factory.VECTOR_DB_CLIENT.delete_collection(collection_name=file_collection)
    except Exception as e:
        log.debug("This was most likely caused by bypassing embedding processing")
        log.debug(e)
        pass

    # Delete file from database
    Files.delete_file_by_id(form_data.file_id)

    knowledge = _edit_lists(id, drop=form_data.file_id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT("knowledge"),
        )
    return KnowledgeFilesResponse(
        **knowledge.model_dump(),
        files=Files.get_file_metadatas_by_ids(knowledge.data["file_ids"]),
    )


############################
# DeleteKnowledgeById
############################


@router.delete("/{id}/delete", response_model=bool)
async def delete_knowledge_by_id(id: str, user=Depends(get_verified_user)):
    require_vector_db()
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    log.info(f"Deleting knowledge base: {id} (name: {knowledge.name})")

    # Get all models
    models = Models.get_all_models()
    log.info(f"Found {len(models)} models to check for knowledge base {id}")

    # Update models that reference this knowledge base
    for model in models:
        if model.meta and hasattr(model.meta, "knowledge"):
            knowledge_list = model.meta.knowledge or []
            # Filter out the deleted knowledge base
            updated_knowledge = [k for k in knowledge_list if k.get("id") != id]

            # If the knowledge list changed, update the model
            if len(updated_knowledge) != len(knowledge_list):
                log.info(f"Updating model {model.id} to remove knowledge base {id}")
                model.meta.knowledge = updated_knowledge
                # Create a ModelForm for the update
                model_form = ModelForm(
                    id=model.id,
                    name=model.name,
                    base_model_id=model.base_model_id,
                    meta=model.meta,
                    params=model.params,
                    access_control=model.access_control,
                    is_active=model.is_active,
                )
                Models.update_model_by_id(model.id, model_form)

    # The record first: a file being indexed into it saves nothing more.
    result = Knowledges.delete_knowledge_by_id(id=id)
    # Clean up vector DB
    try:
        await run_in_threadpool(
            factory.VECTOR_DB_CLIENT.delete_collection, collection_name=id
        )
    except Exception as e:
        log.debug(e)
        pass
    return result


############################
# ResetKnowledgeById
############################


@router.post("/{id}/reset", response_model=Optional[KnowledgeResponse])
async def reset_knowledge_by_id(id: str, user=Depends(get_verified_user)):
    require_vector_db()
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    # The lists first: a job that ends meanwhile finds its file gone and removes its rows.
    knowledge = Knowledges.update_knowledge_data_by_id(id=id, data={"file_ids": []})
    try:
        await run_in_threadpool(
            factory.VECTOR_DB_CLIENT.delete_collection, collection_name=id
        )
    except Exception as e:
        log.debug(e)
        pass

    return knowledge


############################
# AddFilesToKnowledge
############################


@router.post("/{id}/files/batch/add", response_model=Optional[KnowledgeFilesResponse])
def add_files_to_knowledge_batch(
    request: Request,
    id: str,
    form_data: list[KnowledgeFileIdForm],
    user=Depends(get_verified_user),
):
    """
    Add multiple files to a knowledge base
    """
    require_vector_db()
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        knowledge.user_id != user.id
        and not has_access(user.id, "write", knowledge.access_control)
        and user.role != "admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    # Get files content
    log.info(f"files/batch/add - {len(form_data)} files")
    files: List[FileModel] = []
    for form in form_data:
        file = Files.get_file_by_id(form.file_id)
        if not file or not file_allows(user, file):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File {form.file_id} not found",
            )
        files.append(file)

    # Process files
    try:
        result = process_files_batch(
            request=request,
            form_data=BatchProcessFilesForm(files=files, collection_name=id),
            user=user,
        )
    except Exception as e:
        log.error(
            f"add_files_to_knowledge_batch: Exception occurred: {e}", exc_info=True
        )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # Add successful files to knowledge base
    for r in result.results:
        if r.status == "completed":
            _edit_lists(id, add=r.file_id)
    knowledge = Knowledges.get_knowledge_by_id(id=id)
    existing_file_ids = _lists(knowledge)["file_ids"]

    # If there were any errors, include them in the response
    if result.errors:
        error_details = [f"{err.file_id}: {err.error}" for err in result.errors]
        return KnowledgeFilesResponse(
            **knowledge.model_dump(),
            files=Files.get_file_metadatas_by_ids(existing_file_ids),
            warnings={
                "message": "Some files failed to process",
                "errors": error_details,
            },
        )

    return KnowledgeFilesResponse(
        **knowledge.model_dump(),
        files=Files.get_file_metadatas_by_ids(existing_file_ids),
    )
