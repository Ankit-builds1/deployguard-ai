"""Use the default event loop, including subprocess support on Windows."""

import asyncio
from collections.abc import Coroutine
from typing import Any


def run_async(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)
