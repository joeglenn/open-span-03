"""App-owned thread pools for blocking and CPU-bound work (Concurrency rule).

The backend is asyncio: network and database I/O stay on the event loop. Work that
blocks or burns CPU runs in one of three bounded, named pools created in the app
lifespan and shut down with it:

- `image` (threads `openspan03-image_N`): JPEG decode to grey, the change gate,
  resize and encode. OpenCV and numpy release the GIL, so streams use several cores.
- `io` (threads `openspan03-io_N`): frame-ring writes, pins and fsync, key files,
  Fernet encryption of stream URIs.
- `upload` (threads `openspan03-upload_N`): video uploads, their writes and final fsync,
  and ffprobe. Kept apart from `io` so that slow probes or a 2 GiB fsync never hold up
  the frame writes of running streams.

Nothing here holds a global lock: independent streams submit to the pools at the
same time and run in parallel up to the pool sizes.
"""

from __future__ import annotations

import asyncio
import functools
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

IMAGE_THREAD_PREFIX = "openspan03-image"
IO_THREAD_PREFIX = "openspan03-io"
MAX_IMAGE_THREADS = 8
UPLOAD_THREAD_PREFIX = "openspan03-upload"
DEFAULT_IO_THREADS = 4
DEFAULT_UPLOAD_THREADS = 2  # one per concurrent upload (uploads.MAX_CONCURRENT_UPLOADS)


def _upload_pool(threads: int = DEFAULT_UPLOAD_THREADS) -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=threads, thread_name_prefix=UPLOAD_THREAD_PREFIX)


def default_image_threads() -> int:
    """One per core, at least 2, at most MAX_IMAGE_THREADS."""
    return max(2, min(MAX_IMAGE_THREADS, os.cpu_count() or 2))


@dataclass(slots=True)
class Executors:
    image: ThreadPoolExecutor
    io: ThreadPoolExecutor
    upload: ThreadPoolExecutor = field(default_factory=_upload_pool)  # threads start on first use
    _closed: bool = False

    @classmethod
    def create(
        cls,
        *,
        image_threads: int | None = None,
        io_threads: int = DEFAULT_IO_THREADS,
        upload_threads: int = DEFAULT_UPLOAD_THREADS,
    ) -> Executors:
        image_n = image_threads if image_threads is not None else default_image_threads()
        if image_n < 1 or io_threads < 1 or upload_threads < 1:
            raise ValueError("pools need at least one thread")
        return cls(
            image=ThreadPoolExecutor(max_workers=image_n, thread_name_prefix=IMAGE_THREAD_PREFIX),
            io=ThreadPoolExecutor(max_workers=io_threads, thread_name_prefix=IO_THREAD_PREFIX),
            upload=_upload_pool(upload_threads),
        )

    @property
    def closed(self) -> bool:
        return self._closed

    async def run_image[**P, T](self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run CPU-bound image work in the image pool."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.image, functools.partial(fn, *args, **kwargs))

    async def run_io[**P, T](self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run blocking file or crypto work in the I/O pool."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.io, functools.partial(fn, *args, **kwargs))

    async def run_upload[**P, T](self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run upload file work or ffprobe in the upload pool."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.upload, functools.partial(fn, *args, **kwargs))

    def shutdown(self, *, wait: bool = True) -> None:
        """Stop the pools; queued work is cancelled, running work finishes (wait=True)."""
        self._closed = True
        for pool in (self.image, self.io, self.upload):
            pool.shutdown(wait=wait, cancel_futures=True)
