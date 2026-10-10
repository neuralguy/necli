from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

# The optional MCP transport is resolved at module import time.  Importing necli
# without the extra remains supported; no transport is constructed here.
try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:
    ClientSession = None
    StdioServerParameters = None
    stdio_client = None

from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.core.ports.tools import DynamicToolSource
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.tools.runtime.catalog import RegisteredTool

MCP_TOOL_PREFIX = "mcp__"


def _make_tool_name(server_id: str, tool_name: str) -> str:
    return f"{MCP_TOOL_PREFIX}{server_id}__{tool_name}"


def _parse_tool_name(full: str) -> tuple[str, str] | None:
    if not full.startswith(MCP_TOOL_PREFIX):
        return None
    rest = full[len(MCP_TOOL_PREFIX) :]
    if "__" not in rest:
        return None
    sid, tname = rest.split("__", 1)

    if not sid or not tname:
        return None

    return sid, tname


@dataclass
class MCPTool:
    server_id: str
    name: str  # оригинальное имя на сервере
    full_name: str  # mcp__server__name
    description: str = ""
    input_schema: dict = field(default_factory=dict)


@dataclass
class MCPServer:
    id: str
    config: dict
    tools: list[MCPTool] = field(default_factory=list)
    status: str = "disconnected"  # disconnected | connected | error
    error: str = ""
    _exit_stack: Any = None
    # Server-task паттерн: одна долгоживущая задача владеет жизненным циклом
    # ClientSession/AsyncExitStack (вход контекста, все вызовы и aclose — в
    # ОДНОЙ задаче). Это обязательное требование anyio cancel scopes: вход и
    # выход контекста в разных задачах приводит к RuntimeError и утечке
    # подпроцесса. Все операции к сессии маршрутизируются через _cmd_queue.
    _task: Any = None  # asyncio.Task — владелец сессии
    _cmd_queue: Any = None  # asyncio.Queue — (op, args, future)
    _close_event: Any = None  # asyncio.Event — сигнал завершения


class MCPManager:
    """Own a background event loop and connected MCP servers"""

    def __init__(self):
        self.servers: dict[str, MCPServer] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop and self._loop.is_running():
                return self._loop
            ready = threading.Event()

            def _run():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                ready.set()
                try:
                    loop.run_forever()
                except Exception as e:
                    logger.warning("mcp loop crashed: {}", e)
                finally:
                    try:
                        loop.close()
                    except Exception:
                        logger.debug("mcp loop.close failed", exc_info=True)

            self._thread = threading.Thread(
                target=_run,
                name="mcp-loop",
                daemon=True,
            )
            self._thread.start()
            ready.wait(timeout=5)
            if not self._loop:
                raise RuntimeError("MCP loop failed to start")
            return self._loop

    def _submit(self, coro, timeout: float = 30.0) -> Any:
        loop = self._ensure_loop()
        fut: Future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return fut.result(timeout=timeout)
        except FutureTimeoutError:
            # Without cancelling, the queued operation may run long after its
            # caller has received a timeout and perhaps retried the same tool.
            fut.cancel()
            raise

    def connect_all(self, configs: list[dict]) -> None:
        for cfg in configs:
            if not cfg.get("enabled", True):
                continue
            sid = cfg.get("id")
            if not sid:
                continue
            try:
                self.connect(cfg)
            except Exception as e:
                logger.warning("mcp connect '{}' failed: {}", sid, e)

    def connect(self, cfg: dict) -> MCPServer:
        sid = cfg["id"]
        # Защищаем проверку+резервирование записи self.servers lock-ом от гонки
        # параллельных connect (иначе два процесса на один server_id).
        # _submit() вызывается ВНЕ критической секции: _ensure_loop тоже берёт
        # self._lock, поэтому держать его во время _submit нельзя (deadlock).
        with self._lock:
            existing = self.servers.get(sid)
            if existing is not None and existing.status == "connected":
                return existing
            stale = existing
            server = MCPServer(id=sid, config=cfg)
            self.servers[sid] = server
        # Закрываем предыдущий сервер с тем же sid (вне критической секции:
        # _submit→_ensure_loop тоже берёт self._lock → иначе deadlock), иначе
        # утечка процесса/пайпа MCP-сервера при повторном connect.
        if stale is not None and stale._exit_stack is not None:
            try:
                self._submit(self._disconnect_async(stale), timeout=10.0)
            except Exception as e:
                logger.warning("mcp aclose stale server '{}' failed: {}", sid, e)
            stale._exit_stack = None
        try:
            self._submit(self._connect_async(server), timeout=30.0)
            server.status = "connected"
            logger.info(
                "mcp connected: {} ({} tools)",
                sid,
                len(server.tools),
            )
        except Exception as e:
            server.status = "error"
            server.error = str(e)
            logger.warning("mcp connect '{}' error: {}", sid, e)
        return server

    async def _connect_async(self, server: MCPServer) -> None:
        """Запускает долгоживущую задачу-владельца сессии и ждёт готовности.

        Сам connect только стартует _server_task и дожидается, пока та войдёт
        в контексты и проинициализирует сессию. Все последующие операции (и
        aclose) выполняются ВНУТРИ _server_task — в той же задаче, что вошла в
        контекст, как того требуют anyio cancel scopes.
        """
        cfg = server.config
        transport = cfg.get("transport", "stdio")
        if transport != "stdio":
            raise NotImplementedError(f"transport '{transport}' not supported yet (only stdio)")
        if not cfg.get("command"):
            raise ValueError("server config missing 'command'")

        ready: asyncio.Future = asyncio.get_event_loop().create_future()
        server._cmd_queue = asyncio.Queue()
        server._close_event = asyncio.Event()
        server._task = asyncio.ensure_future(self._server_task(server, ready))
        # Дожидаемся результата входа в контекст (исключение пробросится сюда).
        await ready

    async def _server_task(self, server: MCPServer, ready: asyncio.Future) -> None:
        """Единственный владелец ClientSession: вход, обработка команд, aclose."""
        if ClientSession is None or StdioServerParameters is None or stdio_client is None:
            if not ready.done():
                ready.set_exception(RuntimeError("mcp package not installed. Run: uv add mcp"))
            return

        cfg = server.config
        params = StdioServerParameters(
            command=cfg.get("command"),
            args=cfg.get("args", []),
            env=cfg.get("env") or None,
        )
        stack = AsyncExitStack()
        try:
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            tools_resp = await session.list_tools()
            server._exit_stack = stack
            server.tools = [
                MCPTool(
                    server_id=server.id,
                    name=t.name,
                    full_name=_make_tool_name(server.id, t.name),
                    description=t.description or "",
                    input_schema=t.input_schema,
                )
                for t in tools_resp.tools
            ]
            if not ready.done():
                ready.set_result(None)
        except Exception as e:
            # Вход в контекст провалился — закрываем то, что успели открыть,
            # в этой же задаче, и сообщаем об ошибке инициатору.
            try:
                await stack.aclose()
            except Exception:
                logger.debug("mcp stack aclose after connect failure failed", exc_info=True)
            if not ready.done():
                ready.set_exception(e)
            return

        active_future = None
        try:
            while not server._close_event.is_set():
                get_cmd = asyncio.ensure_future(server._cmd_queue.get())
                wait_close = asyncio.ensure_future(server._close_event.wait())
                done, pending = await asyncio.wait(
                    {get_cmd, wait_close},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if get_cmd in done:
                    op, op_args, fut = get_cmd.result()
                    # The caller can time out while this owner is busy with a
                    # previous operation. Never execute abandoned queued work.
                    if fut.done():
                        continue
                    if server._close_event.is_set():
                        fut.set_exception(RuntimeError("MCP server is disconnecting"))
                        continue
                    active_future = fut
                    try:
                        if op == "call_tool":
                            tname, call_args = op_args
                            res = await self._do_call_tool(session, tname, call_args)
                            if not fut.done():
                                fut.set_result(res)
                        else:
                            if not fut.done():
                                fut.set_exception(ValueError(f"unknown op: {op}"))
                    except Exception as e:
                        if not fut.done():
                            fut.set_exception(e)
                    finally:
                        active_future = None
        finally:
            # Wake up callers waiting on commands that can no longer execute.
            # A cancelled owner task must not strand its in-flight caller either.
            if active_future is not None and not active_future.done():
                active_future.set_exception(
                    RuntimeError("MCP server disconnected during tool call")
                )
            while server._cmd_queue is not None and not server._cmd_queue.empty():
                _, _, pending_future = server._cmd_queue.get_nowait()
                if not pending_future.done():
                    pending_future.set_exception(
                        RuntimeError("MCP server disconnected before tool call")
                    )
            # aclose() ВНУТРИ той же задачи, что вошла в контекст.
            try:
                await stack.aclose()
            except Exception:
                logger.debug("mcp stack aclose failed", exc_info=True)
            server._exit_stack = None

    def disconnect(self, server_id: str) -> None:
        server = self.servers.get(server_id)
        if not server:
            return
        try:
            self._submit(self._disconnect_async(server), timeout=10.0)
        except Exception as e:
            logger.warning("mcp disconnect '{}' error: {}", server_id, e)
        server.status = "disconnected"
        server.tools = []
        server._exit_stack = None

    async def _disconnect_async(self, server: MCPServer) -> None:
        # Сигнализируем задаче-владельцу о завершении; она сама вызовет aclose()
        # в своей задаче. Здесь только ждём её корректного завершения.
        if server._close_event is not None:
            server._close_event.set()
        task = server._task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=8.0)
            except asyncio.TimeoutError:
                logger.warning("mcp server task '{}' did not exit in time", server.id)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            except Exception as e:
                logger.debug("mcp server task '{}' exited with: {}", server.id, e)
        server._task = None
        server._cmd_queue = None
        server._close_event = None

    def shutdown(self) -> None:
        for sid in list(self.servers.keys()):
            self.disconnect(sid)
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                logger.warning("mcp loop thread did not stop within timeout")
        self._thread = None
        self._loop = None

    def call_tool(self, full_name: str, args: dict, timeout: float = 120.0) -> ToolResult:
        parsed = _parse_tool_name(full_name)
        if not parsed:
            return ToolResult(
                name=full_name,
                status="error",
                output=f"invalid MCP tool name: {full_name}",
                exit_code=1,
                command=full_name,
            )
        sid, tname = parsed
        server = self.servers.get(sid)
        if not server or server.status != "connected":
            return ToolResult(
                name=full_name,
                status="error",
                output=f"MCP server '{sid}' not connected (status={server.status if server else 'missing'})",
                exit_code=1,
                command=full_name,
            )
        try:
            text, is_error = self._submit(
                self._call_tool_async(server, tname, args),
                timeout=timeout,
            )
            return ToolResult(
                name=full_name,
                status="error" if is_error else "ok",
                output=text,
                exit_code=1 if is_error else 0,
                command=f"{sid}.{tname}",
            )
        except Exception as e:
            logger.warning("mcp call '{}' failed: {}", full_name, e)
            return ToolResult(
                name=full_name,
                status="error",
                output=f"MCP call failed: {type(e).__name__}: {e}",
                exit_code=1,
                command=full_name,
            )

    async def _call_tool_async(self, server: MCPServer, tname: str, args: dict) -> tuple[str, bool]:
        # Маршрутизируем вызов в задачу-владельца сессии через очередь команд:
        # session.call_tool ДОЛЖЕН выполняться в той же задаче, что владеет
        # потоками сессии (anyio task-scope), иначе RuntimeError.
        if server._cmd_queue is None or server._task is None or server._task.done():
            raise RuntimeError(f"MCP server '{server.id}' is not running")
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        await server._cmd_queue.put(("call_tool", (tname, args or {}), fut))
        return await fut

    async def _do_call_tool(self, session: Any, tname: str, args: dict) -> tuple[str, bool]:
        """Convert SDK tool content and error status into the application result"""
        result = await session.call_tool(name=tname, arguments=args or {})
        # CallToolResult.content — список TextContent/ImageContent/EmbeddedResource
        parts = []
        for item in result.content or []:
            t = getattr(item, "type", None)
            if t == "text":
                parts.append(getattr(item, "text", ""))
            elif t == "image":
                mime = item.mime_type
                parts.append(
                    f"[image/{mime} returned, {len(getattr(item, 'data', '') or '')} b64 chars]"
                )
            elif t == "resource":
                res = getattr(item, "resource", None)
                uri = getattr(res, "uri", "?") if res else "?"
                parts.append(f"[resource: {uri}]")
            else:
                parts.append(str(item))
        text = "\n".join(parts).strip()
        if result.is_error:
            return f"[MCP tool error]\n{text}", True
        return text or "[empty result]", False

    def list_tools(self) -> list[MCPTool]:
        out: list[MCPTool] = []
        for s in self.servers.values():
            if s.status == "connected":
                out.extend(s.tools)
        return out

    def list_servers_info(self) -> list[dict]:
        return [
            {
                "id": s.id,
                "status": s.status,
                "error": s.error,
                "tool_count": len(s.tools),
                "tools": [t.name for t in s.tools],
                "command": s.config.get("command", ""),
            }
            for s in self.servers.values()
        ]


def init_mcp_from_config(*, manager: MCPManager, configs: list[dict]) -> int:
    """Connect supplied MCP configurations through the owned manager"""
    manager.connect_all(configs=configs)
    return sum(server.status == "connected" for server in manager.servers.values())


def register_mcp_tools(*, manager: MCPManager, registry: DynamicToolSource[RegisteredTool]) -> None:
    """Register manager-owned MCP tools in the supplied runtime registry"""
    source: DynamicToolSource[RegisteredTool] = registry

    for tool in manager.list_tools():
        source.register(
            tool=RegisteredTool(
                descriptor=ToolDescriptor(
                    name=tool.full_name,
                    description=tool.description
                    or f"MCP tool '{tool.name}' from server '{tool.server_id}'",
                    input_schema=tool.input_schema or {"type": "object", "properties": {}},
                    policy=ToolPolicy(
                        allowed_modes=frozenset({AgentMode.AGENT}),
                        scheduling="serial",
                        stream_phase="inline",
                        allowed_roles=frozenset({"implementer"}),
                    ),
                    category="mcp",
                ),
                handler=_make_handler(manager=manager, full_name=tool.full_name),
                permission_assessor=lambda *, call: PermissionRequest(
                    risk=RiskAssessment(level="unknown"),
                    operation=call.tool_name,
                    parameters=call.args,
                ),
                strict_schema=False,
            )
        )


def _make_handler(*, manager: MCPManager, full_name: str) -> Callable[[ToolCall], ToolResult]:
    """Bind a tool name to the supplied MCP manager"""

    def _handler(*, call: ToolCall) -> ToolResult:
        """Execute a validated call on the owned MCP connection"""
        return manager.call_tool(full_name=full_name, args=call.args)

    return _handler


def list_mcp_tools(*, manager: MCPManager) -> list[MCPTool]:
    """List tools exposed by the supplied manager"""
    return manager.list_tools()


def list_mcp_servers(*, manager: MCPManager) -> list[dict]:
    """List server status from the supplied manager"""
    return manager.list_servers_info()


def reconnect_mcp(
    *, manager: MCPManager, registry: DynamicToolSource[RegisteredTool], configs: list[dict]
) -> int:
    """Reconnect servers and refresh tools in the same owned registry"""
    for name in registry.names():
        if name.startswith(MCP_TOOL_PREFIX):
            registry.unregister(name=name)

    manager.shutdown()
    connected = init_mcp_from_config(manager=manager, configs=configs)
    register_mcp_tools(manager=manager, registry=registry)
    return connected


def shutdown_mcp(*, manager: MCPManager) -> None:
    """Close the supplied MCP manager"""
    manager.shutdown()


def get_mcp_tool_schemas(*, manager: MCPManager) -> list[dict]:
    """OpenAI-совместимые JSON-схемы для всех подключённых MCP-инструментов."""
    schemas = []
    for tool in manager.list_tools():
        desc = tool.description or f"MCP tool '{tool.name}' from server '{tool.server_id}'"
        # Префикс описания подсказывает модели источник
        desc = f"[MCP/{tool.server_id}] {desc}"
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": tool.full_name,
                    "description": desc,
                    "parameters": tool.input_schema or {"type": "object", "properties": {}},
                },
            }
        )
    return schemas
