from necli.infrastructure.tools.files.create_file import TOOL as CREATE_FILE
from necli.infrastructure.tools.files.docx_tool import TOOL as DOCX
from necli.infrastructure.tools.files.grep import TOOL as GREP
from necli.infrastructure.tools.files.patch import TOOL as PATCH_FILE
from necli.infrastructure.tools.files.pptx_tool import TOOL as PPTX
from necli.infrastructure.tools.files.read import TOOL as READ
from necli.infrastructure.tools.lsp_client import TOOL as LSP_REFERENCES
from necli.infrastructure.tools.memory_tool import TOOL as MEMORY
from necli.infrastructure.tools.plan import TOOL as PLAN
from necli.infrastructure.tools.poll import TOOL as POLL
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.runtime.expand_result import TOOL as EXPAND_TOOL_RESULT
from necli.infrastructure.tools.shell import TOOL as SHELL
from necli.infrastructure.tools.skill_tool import TOOL as SKILL
from necli.infrastructure.tools.subagent import TOOL as SUBAGENT
from necli.infrastructure.tools.web.image_search import TOOL as IMAGE_SEARCH
from necli.infrastructure.tools.web.web_fetch import TOOL as WEB_FETCH
from necli.infrastructure.tools.web.web_search import TOOL as WEB_SEARCH

_BUILTINS = (
    SHELL,
    READ,
    GREP,
    CREATE_FILE,
    PATCH_FILE,
    WEB_SEARCH,
    WEB_FETCH,
    IMAGE_SEARCH,
    SUBAGENT,
    POLL,
    PLAN,
    SKILL,
    MEMORY,
    DOCX,
    PPTX,
    LSP_REFERENCES,
    EXPAND_TOOL_RESULT,
)


def create_builtin_tool_registry() -> ToolRegistry:
    """Create an owned registry containing the canonical builtin registrations."""
    registry = ToolRegistry()
    for registration in _BUILTINS:
        registry.register(tool=registration)
    return registry
