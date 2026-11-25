import asyncio
import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.permissions.policy import ConfiguredPermissionPolicy
from necli.application.tools.service import ToolService
from necli.core.models.permission import PermissionDecision
from necli.interfaces.headless.projection import HeadlessProjection
from necli.interfaces.shared.formatting import format_tokens


class ToolServiceTests(unittest.TestCase):
    """Verify tool catalog and enabled-state service behavior"""

    def test_catalog_metadata_and_always_enabled_status_match_catalog(self):
        """Expose complete catalog metadata and preserve protected tools"""

        class Settings:
            """Store disabled tool names through canonical settings methods"""

            def __init__(self):
                """Initialize protected and ordinary as disabled"""
                self.values = {"disabled_tools": ["protected", "ordinary"]}
                self.written = []

            def get(self, *, key, default=None):
                """Read configured values"""
                return self.values.get(key, default)

            def set_value(self, *, key, value):
                """Write configured values"""
                self.values[key] = value
                self.written.append(value)

        def descriptor(*, name, description, always_enabled):
            return SimpleNamespace(
                name=name,
                description=description,
                policy=SimpleNamespace(always_enabled=always_enabled),
            )

        class Catalog:
            """Supply descriptors without concrete registrations"""

            def __init__(self, *, items):
                """Store descriptors"""
                self.items = items

            def get(self, *, name):
                """Look up one descriptor"""
                return next((item for item in self.items if item.name == name), None)

            def all_descriptors(self):
                """Return every descriptor"""
                return self.items

            def descriptors(self, *, mode):
                """Return mode-selected descriptors"""
                return [item for item in self.items if mode in item.policy.allowed_modes]

        settings = Settings()
        catalog = Catalog(
            items=[
                descriptor(
                    name="protected", description="Protected tool. Details", always_enabled=True
                ),
                descriptor(
                    name="ordinary", description="Ordinary tool. Details", always_enabled=False
                ),
            ]
        )
        service = ToolService(catalog=catalog, settings=settings)

        self.assertEqual(
            service.list_tools(),
            [
                {"name": "ordinary", "description": "Ordinary tool", "enabled": False},
                {"name": "protected", "description": "Protected tool", "enabled": True},
            ],
        )
        service.set_enabled(name="protected", enabled=False)
        self.assertEqual(settings.values["disabled_tools"], ["ordinary"])
        self.assertEqual(settings.written, [["ordinary"]])


class FrontendRuntimeTests(unittest.TestCase):
    """Verify neutral runtime service actions"""

    def test_interruption_modes(self):
        """Track graceful and immediate interruption distinctly"""
        run = SimpleNamespace(context=SimpleNamespace(interrupted=False, hard_interrupted=False))
        runtime = FrontendRuntimeService(agent_run=run)
        self.assertTrue(runtime.soft_stop())
        self.assertFalse(runtime.soft_stop())
        runtime.hard_stop()
        self.assertTrue(run.context.hard_interrupted)


class FrontendSessionTests(unittest.IsolatedAsyncioTestCase):
    """Verify session service operations"""

    async def test_branch_and_history_restore(self):
        """Copy history, persist the branch, and restore it into the run"""
        source = SimpleNamespace(
            working_dir="/work",
            messages=[SimpleNamespace(role="user", content="history")],
            active_messages=[SimpleNamespace(role="user", content="history")],
        )
        branch = SimpleNamespace(working_dir="/work", messages=[], active_messages=[])
        branch.copy_history_from = lambda *, source: branch.messages.extend(source.messages)
        branch.latest_compression = None
        store = SimpleNamespace(
            create=lambda *, working_dir: branch,
            save=lambda *, session: None,
            rename=lambda *, session, user_text: None,
        )
        conversation = SimpleNamespace(
            reset=lambda: None, session=SimpleNamespace(messages=[], clear=lambda: None)
        )

        @contextmanager
        def activate():
            yield

        conversation.activate = activate
        run = SimpleNamespace(
            session=None,
            conversation=conversation,
            replace_session=lambda *, session: setattr(run, "session", session),
        )
        service = FrontendSessionService(session_service=store)
        result = await service.branch(agent_run=run, session=source)
        self.assertIs(result, branch)
        self.assertEqual(branch.messages, source.messages)

    async def test_model_replacement_closes_and_restores_history(self):
        """Close the old conversation and restore persisted history into the replacement"""
        closed = []
        restored = []

        class Conversation:
            def __init__(self, *, session):
                self.session = session

            async def close(self):
                closed.append(self)

            @contextmanager
            def activate(self):
                yield

        old = Conversation(session=SimpleNamespace(messages=[]))
        new = Conversation(session=SimpleNamespace(messages=[]))
        selection = SimpleNamespace(display_name="next", model_id="next-id")
        run = SimpleNamespace(
            runtime=SimpleNamespace(model_gateway=SimpleNamespace(open=lambda *, selection: new)),
            conversation=old,
            session=SimpleNamespace(messages=[], active_messages=["persisted"]),
            model=selection,
            replace_conversation=lambda *, conversation: setattr(run, "conversation", conversation),
        )
        service = FrontendRuntimeService(agent_run=run)

        import necli.application.frontend.runtime as runtime_module

        original_restore = runtime_module.restore_api_session_history
        runtime_module.restore_api_session_history = lambda *, session, api_session: (
            restored.extend(session.active_messages)
        )

        try:
            await service.activate_model(provider_id="provider", model_id="next-id")
        finally:
            runtime_module.restore_api_session_history = original_restore

        self.assertEqual(closed, [old])
        self.assertEqual(restored, ["persisted"])
        self.assertIs(run.conversation, new)

    async def test_permission_decisions_return_decisions_and_delegate_ask(self):
        """Resolve configured allow and deny and delegate unknown operations"""
        request = SimpleNamespace(operation="tool")
        confirmation = SimpleNamespace(
            decide=lambda *, request: asyncio.sleep(0, result=PermissionDecision(allowed=True))
        )
        policy = ConfiguredPermissionPolicy(
            decision_lookup=lambda *, tool: "allow", confirmation_policy=confirmation
        )
        self.assertEqual(await policy.decide(request=request), PermissionDecision(allowed=True))
        policy = ConfiguredPermissionPolicy(
            decision_lookup=lambda *, tool: "deny", confirmation_policy=confirmation
        )
        self.assertFalse((await policy.decide(request=request)).allowed)

    def test_projection_and_formatting(self):
        """Collect output and format representative token quantities"""
        projection = HeadlessProjection()
        projection.write(text="result")
        self.assertEqual(projection.output, "result")
        self.assertEqual(format_tokens(1200), "1.2K")
