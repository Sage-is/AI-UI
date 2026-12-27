from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
import asyncio
import logging
from typing import Optional
from weakref import WeakValueDictionary

from sage_is_ai.models.memories import Memories, MemoryModel
from sage_is_ai.retrieval.vector import factory
from sage_is_ai.retrieval.vector.factory import require_vector_db
from sage_is_ai.utils.auth import get_verified_user
from sage_is_ai.utils.pools import EMBED_POOL, INDEX_POOL, in_pool
from sage_is_ai.env import SRC_LOG_LEVELS


log = logging.getLogger(__name__)
log.setLevel(SRC_LOG_LEVELS["MODELS"])

router = APIRouter()

# One line per person for changes to the index. The database is written first, on the
# event loop, so the line has the order of the edits: the newest words land last. The
# waiting is done here, not in a thread, so one person's edits never fill the pool.
_LINES: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def _in_line(user_id: str, pool, func, *args):
    line = _LINES.setdefault(user_id, asyncio.Lock())
    async with line:
        return await in_pool(pool, func, *args)


def _save(request: Request, user, memories: list[MemoryModel], updated=True) -> None:
    factory.VECTOR_DB_CLIENT.upsert(
        collection_name=f"user-memory-{user.id}",
        items=[
            {
                "id": memory.id,
                "text": memory.content,
                "vector": request.app.state.EMBEDDING_FUNCTION(
                    memory.content, user=user
                ),
                "metadata": {
                    "created_at": memory.created_at,
                    **({"updated_at": memory.updated_at} if updated else {}),
                },
            }
            for memory in memories
        ],
    )


@router.get("/ef")
async def get_embeddings(request: Request):
    return {
        "result": await in_pool(
            EMBED_POOL, request.app.state.EMBEDDING_FUNCTION, "hello world"
        )
    }


############################
# GetMemories
############################


@router.get("/", response_model=list[MemoryModel])
async def get_memories(user=Depends(get_verified_user)):
    return Memories.get_memories_by_user_id(user.id)


############################
# AddMemory
############################


class AddMemoryForm(BaseModel):
    content: str


class MemoryUpdateModel(BaseModel):
    content: Optional[str] = None


@router.post("/add", response_model=Optional[MemoryModel])
async def add_memory(
    request: Request,
    form_data: AddMemoryForm,
    user=Depends(get_verified_user),
):
    require_vector_db()
    memory = Memories.insert_new_memory(user.id, form_data.content)
    await _in_line(user.id, EMBED_POOL, _save, request, user, [memory], False)

    return memory


############################
# QueryMemory
############################


class QueryMemoryForm(BaseModel):
    content: str
    k: Optional[int] = 1


@router.post("/query")
async def query_memory(
    request: Request, form_data: QueryMemoryForm, user=Depends(get_verified_user)
):
    require_vector_db()

    def search():
        return factory.VECTOR_DB_CLIENT.search(
            collection_name=f"user-memory-{user.id}",
            vectors=[
                request.app.state.EMBEDDING_FUNCTION(form_data.content, user=user)
            ],
            limit=form_data.k,
        )

    return await in_pool(EMBED_POOL, search)


############################
# ResetMemoryFromVectorDB
############################
@router.post("/reset", response_model=bool)
async def reset_memory_from_vector_db(
    request: Request, user=Depends(get_verified_user)
):
    require_vector_db()

    def reset():
        factory.VECTOR_DB_CLIENT.delete_collection(f"user-memory-{user.id}")
        _save(request, user, Memories.get_memories_by_user_id(user.id))

    # Every memory is embedded again, so this is long work.
    await _in_line(user.id, INDEX_POOL, reset)

    return True


############################
# DeleteMemoriesByUserId
############################


@router.delete("/delete/user", response_model=bool)
async def delete_memory_by_user_id(user=Depends(get_verified_user)):
    require_vector_db()
    result = Memories.delete_memories_by_user_id(user.id)

    if result:
        try:
            await _in_line(
                user.id,
                EMBED_POOL,
                factory.VECTOR_DB_CLIENT.delete_collection,
                f"user-memory-{user.id}",
            )
        except Exception as e:
            log.error(e)
        return True

    return False


############################
# UpdateMemoryById
############################


@router.post("/{memory_id}/update", response_model=Optional[MemoryModel])
async def update_memory_by_id(
    memory_id: str,
    request: Request,
    form_data: MemoryUpdateModel,
    user=Depends(get_verified_user),
):
    require_vector_db()
    memory = Memories.update_memory_by_id_and_user_id(
        memory_id, user.id, form_data.content
    )
    if memory is None:
        raise HTTPException(status_code=404, detail="Memory not found")

    if form_data.content is not None:
        await _in_line(user.id, EMBED_POOL, _save, request, user, [memory])

    return memory


############################
# DeleteMemoryById
############################


@router.delete("/{memory_id}", response_model=bool)
async def delete_memory_by_id(memory_id: str, user=Depends(get_verified_user)):
    require_vector_db()
    result = Memories.delete_memory_by_id_and_user_id(memory_id, user.id)

    if result:
        await _in_line(
            user.id,
            EMBED_POOL,
            lambda: factory.VECTOR_DB_CLIENT.delete(
                collection_name=f"user-memory-{user.id}", ids=[memory_id]
            ),
        )
        return True

    return False
