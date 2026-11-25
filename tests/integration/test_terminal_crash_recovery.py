import json
import os
import signal

from necli.bootstrap.session import create_session_service
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig
from tests.integration.test_session_journal_recovery import CharacterCounter


def test_terminal_sigkill_restores_completed_tool_and_unknown_pending_call(tmp_path):
    """Recover real CLI progress after killing it during the next tool execution"""
    def respond(payload):
        """Perform one filesystem edit and then start a long-running command"""
        if any(message.get("role") == "tool" for message in payload["messages"]):
            return "Waiting for command", [("shell", {"command": "sleep 120", "background": False})]

        return "Saving work", [("create_file", {"path": "saved.txt", "content": "survived\n"})]

    rig = TerminalRig(tmp_path=tmp_path, responder=respond)
    rig.start()

    def pending_call_recorded():
        """Wait for the durable start record rather than terminal decoration"""
        for path in (rig.home / "sessions").glob("*/journal.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(s=line)
                except json.JSONDecodeError:
                    return False

                if event["kind"] == "tool_started" and event["call"]["name"] == "shell":
                    return True

        return False

    try:
        rig.send(text="Write the file and then wait")
        rig.until(predicate=pending_call_recorded, timeout=40)
        assert (rig.work / "saved.txt").read_text(encoding="utf-8") == "survived\n"
        os.killpg(rig.process.pid, signal.SIGKILL)
        rig.process.wait(timeout=10)
        assert rig.process.returncode == -signal.SIGKILL
        service = create_session_service(root=rig.home / "sessions", pricing=ModelPricingCatalog(), token_counter=CharacterCounter())
        entries = service.list_sessions()
        assert len(entries) == 1
        loaded = service.load(session_id=entries[0]["id"])
        assert loaded.messages[0].content == "Write the file and then wait"
        results = [result for message in loaded.messages for result in message.tool_results]
        assert [(result["name"], result["status"]) for result in results] == [("create_file", "ok"), ("shell", "error")]
        assert results[-1]["output"] == "Interrupted by process termination. Execution outcome is unknown. Do not retry automatically"
        assert len(rig.requests) == 2
    finally:
        rig.close()
