from dataclasses import replace

from necli.infrastructure.tools.compress_history import TOOL as COMPRESS_HISTORY
from necli.infrastructure.tools.files.create_file import TOOL as CREATE_FILE
from necli.infrastructure.tools.files.docx_tool import TOOL as DOCX
from necli.infrastructure.tools.files.grep import TOOL as GREP
from necli.infrastructure.tools.files.patch import TOOL as PATCH_FILE
from necli.infrastructure.tools.files.pptx_tool import TOOL as PPTX
from necli.infrastructure.tools.files.read import TOOL as READ
from necli.infrastructure.tools.finish import TOOL as FINISH
from necli.infrastructure.tools.plan import TOOL as PLAN
from necli.infrastructure.tools.poll import TOOL as POLL
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.runtime.expand_result import TOOL as EXPAND_TOOL_RESULT
from necli.infrastructure.tools.search_sessions import TOOL as SEARCH_SESSIONS
from necli.infrastructure.tools.shell import TOOL as SHELL
from necli.infrastructure.tools.skill_tool import TOOL as SKILL
from necli.infrastructure.tools.subagent import TOOL as SUBAGENT
from necli.infrastructure.tools.tasks import TOOL as TASKS
from necli.infrastructure.tools.web.web_fetch import TOOL as WEB_FETCH
from necli.infrastructure.tools.web.web_search import TOOL as WEB_SEARCH
from necli.infrastructure.tools.workflow import TOOL as WORKFLOW

_BUILTINS = (
    SHELL, READ, GREP, CREATE_FILE, PATCH_FILE, WEB_SEARCH, WEB_FETCH,
    SUBAGENT, WORKFLOW, POLL, PLAN, SKILL, DOCX, PPTX,
    EXPAND_TOOL_RESULT, TASKS, FINISH, COMPRESS_HISTORY, SEARCH_SESSIONS,
)


def create_builtin_tool_registry() -> ToolRegistry:
    """Create a registry that exposes compact schemas for built-in tools"""
    registry = ToolRegistry()

    for registration in _BUILTINS:
        descriptor = replace(registration.descriptor, compact_model_schema=True)
        registry.register(tool=replace(registration, descriptor=descriptor))

    return registry
