import asyncio

from necli.core.models.telegram import IncomingMessage
from necli.interfaces.cli.commands.registry import is_immediate
from necli.interfaces.cli.ui.submissions import (
    SUBMIT_BG_RESUME,
    SUBMIT_EOF,
    SUBMIT_INTERRUPT,
    SUBMIT_SLASH,
    SUBMIT_TG,
    SUBMIT_USER,
)


class InteractiveAdapter:
    """Drive terminal submissions without owning domain workflows"""

    def __init__(self, *, shell, queue, background_command, run_immediate, interrupt, mark_working, on_task_done, refresh_appearance, on_telegram_queued=None, run_shell=None, telegram_may_resume=None):
        """Store queue, shell, and terminal action dependencies"""
        self.shell = shell
        self.queue = queue
        self.background_command = background_command
        self.run_immediate = run_immediate
        self.interrupt = interrupt
        self.mark_working = mark_working
        self.on_task_done = on_task_done
        self.refresh_appearance = refresh_appearance
        self.immediate_tasks = set()
        self.on_telegram_queued = on_telegram_queued
        self.telegram_may_resume = telegram_may_resume
        self.run_shell = run_shell

    async def run(self):
        """Route input, interrupts, and slash commands until end of input"""
        while True:
            kind, text = await self.shell.submissions.get()

            if kind == SUBMIT_EOF:
                return

            if kind == SUBMIT_INTERRUPT:
                self.interrupt()
                continue

            if kind == SUBMIT_BG_RESUME:
                if not any(item.text == self.background_command for item in self.queue.pending):
                    self.queue.submit_slash(text=self.background_command, urgent=True)

                continue

            if kind in (SUBMIT_USER, SUBMIT_TG, SUBMIT_SLASH):
                self.refresh_appearance()

            if kind == SUBMIT_TG and isinstance(text, IncomingMessage) and not text.attachments and text.text.startswith("/"):
                text = text.text

            if kind == SUBMIT_TG and isinstance(text, IncomingMessage):
                resume_wait = self.telegram_may_resume is None or self.telegram_may_resume(message_id=text.message_id)
                self.queue.submit_telegram(
                    text=text.text, message_id=text.message_id, attachments=text.attachments, resume_wait=resume_wait,
                )

                if self.queue.busy:
                    self.mark_working()

                if self.on_telegram_queued is not None and text.message_id is not None:
                    await self.on_telegram_queued(message_id=text.message_id)

                continue

            if kind == SUBMIT_TG and text.startswith("/"):
                kind = SUBMIT_SLASH

            if kind == SUBMIT_SLASH:
                parts = text.strip().split(maxsplit=1)

                if not parts:
                    continue

                command_name = parts[0].lower()

                if not is_immediate(name=command_name):
                    self.queue.submit_slash(text=text, interrupts_wait=command_name in ("/new", "/branch"))
                    continue

                task = asyncio.create_task(coro=self.run_immediate(text=text), name="slash-now")
                self.immediate_tasks.add(task)
                task.add_done_callback(self.on_task_done)
                task.add_done_callback(self.immediate_tasks.discard)
                continue

            if kind == SUBMIT_USER and text.startswith("!"):
                command = text[1:]

                if command.strip():
                    task = asyncio.create_task(coro=self.run_shell(command=command), name="terminal-shell")
                    self.immediate_tasks.add(task)
                    task.add_done_callback(self.on_task_done)
                    task.add_done_callback(self.immediate_tasks.discard)

                continue

            if kind in (SUBMIT_USER, SUBMIT_TG):
                if not isinstance(text, str) or not text.strip():
                    continue

                if kind == SUBMIT_TG:
                    self.queue.submit_telegram(text=text)
                else:
                    self.queue.submit_user(text=text)

                if self.queue.busy:
                    self.mark_working()
