"""Threads for slow work that a coroutine waits for.

FastAPI's shared pool (`run_in_threadpool`, plain `def` routes) serves short work.
Whatever can take minutes, or wait in a line, has threads of its own here: in the
shared pool a crowd of it would leave no thread for any other sync route.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial

# Indexing, and any other embedding of many texts. On the event loop it froze every
# page and the health check, and Docker replaced the container (2026-10-24,
# 2026-12-21). These threads mostly wait for a turn.
INDEX_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="index")
# Reading files is real work and has its own few.
READ_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="read")
# One short text, embedded while a person waits: a chat that looks up a memory must
# not queue behind a class's uploads.
EMBED_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="embed")


async def in_pool(pool, func, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(
        pool, partial(func, *args, **kwargs)
    )
