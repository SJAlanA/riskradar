"""``call_tool(name, **kwargs)``: the only way agents run a risk_tools calculation.

By default calls go to the risk_tools MCP server over stdio: one persistent session per process,
started lazily, driven by an async MCP client on a background event-loop thread, a lock around calls
and a clean shutdown at exit. ``RISK_TOOLS_INPROCESS=1`` calls ``formulas.py`` directly (tests, CI).

Both paths validate arguments with the same strict check first and return identical dicts. Every
successful call is appended to ``CALL_LOG``. Unknown tools and bad arguments raise ``ToolError``.
"""

import asyncio
import atexit
import concurrent.futures
import inspect
import json
import os
import sys
import threading
import time
import types
import typing
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from src.tools.formulas import TOOLS

ROOT = Path(__file__).resolve().parents[2]
CALL_TIMEOUT_S = 30
CALL_LOG: list[dict] = []


class ToolError(Exception):
    """Unknown tool, bad arguments, or the tool itself rejected the inputs."""


def _matches(value: object, hint: object) -> bool:
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        return any(_matches(value, arm) for arm in typing.get_args(hint))
    if hint is bool:
        return isinstance(value, bool)
    if hint in (int, float):
        return isinstance(value, int | float) and not isinstance(value, bool)
    if hint is str:
        return isinstance(value, str)
    if typing.get_origin(hint) is list:
        (item,) = typing.get_args(hint)
        return isinstance(value, list) and all(_matches(v, item) for v in value)
    raise TypeError(f"unsupported tool annotation {hint!r}")


def _validate(name: str, kwargs: dict) -> None:
    if name not in TOOLS:
        raise ToolError(f"unknown tool {name!r}; available: {sorted(TOOLS)}")
    fn = TOOLS[name]
    try:
        inspect.signature(fn).bind(**kwargs)
    except TypeError as exc:
        raise ToolError(f"{name}: {exc}") from exc
    hints = typing.get_type_hints(fn)
    for arg, value in kwargs.items():
        if not _matches(value, hints[arg]):
            raise ToolError(f"{name}: argument {arg}={value!r} is not {hints[arg]}")


class _StdioSession:
    """One MCP client session to ``python -m src.tools.risk_server``, owned by a background loop thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="risk-tools-mcp", daemon=True)
        self._thread.start()
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None
        self._session: ClientSession | None = None
        self._error: BaseException | None = None
        self._owner = asyncio.run_coroutine_threadsafe(self._own(), self._loop)
        if not self._ready.wait(CALL_TIMEOUT_S) or self._error:
            self.close()
            raise ToolError(f"risk_tools server failed to start: {self._error}")

    async def _own(self) -> None:
        """Open the session and hold it until ``close`` (anyio scopes must exit in the task that entered them)."""
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "src.tools.risk_server"],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        self._stop = asyncio.Event()
        try:
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                self._session = session
                self._ready.set()
                await self._stop.wait()
        except Exception as exc:  # noqa: BLE001 - any start-up failure (OSError, McpError, groups) goes to __init__
            self._error = exc
            self._ready.set()

    def call(self, name: str, kwargs: dict) -> dict:
        future = asyncio.run_coroutine_threadsafe(self._session.call_tool(name, kwargs), self._loop)
        result = future.result(CALL_TIMEOUT_S)
        text = "".join(getattr(block, "text", "") for block in result.content)
        if result.isError:
            raise ToolError(f"{name}: {text}")
        return result.structuredContent if result.structuredContent is not None else json.loads(text)

    def close(self) -> None:
        if self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
            concurrent.futures.wait([self._owner], CALL_TIMEOUT_S)  # _own never raises; it records errors
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(CALL_TIMEOUT_S)


_lock = threading.Lock()
_session: _StdioSession | None = None


def _mcp_call(name: str, kwargs: dict) -> dict:
    global _session
    with _lock:
        if _session is None:
            _session = _StdioSession()
            atexit.register(shutdown)
        return _session.call(name, kwargs)


def _inprocess_call(name: str, kwargs: dict) -> dict:
    try:
        return TOOLS[name](**kwargs)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{name}: {exc}") from exc


def shutdown() -> None:
    """Close the MCP session (registered with ``atexit``; safe to call twice)."""
    global _session
    with _lock:
        if _session is not None:
            _session.close()
            _session = None


def call_tool(name: str, **kwargs) -> dict:
    """Run risk_tools ``name`` and return ``{"value", "formula", "inputs", "tool", "method_note"}``."""
    _validate(name, kwargs)
    inprocess = os.environ.get("RISK_TOOLS_INPROCESS") == "1"
    started = time.perf_counter()
    result = _inprocess_call(name, kwargs) if inprocess else _mcp_call(name, kwargs)
    CALL_LOG.append(
        {
            "tool": name,
            "inputs": dict(kwargs),
            "value": result["value"],
            "mode": "inprocess" if inprocess else "mcp",
            "ms": (time.perf_counter() - started) * 1000,
        }
    )
    return result
