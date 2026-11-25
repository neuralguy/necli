from __future__ import annotations

from dataclasses import dataclass, field, replace
from collections.abc import Callable
from pathlib import Path

from necli.core.models.skills import SkillInfo, SkillSummary
from necli.core.ports.skills import SkillRepository
from necli.core.ports.diagnostics import DiagnosticSink
from necli.application.diagnostics import emit


@dataclass
class ActiveSkills:
    """Own one run's active skill names and pending model messages"""

    active: set[str] = field(default_factory=set)
    pending_messages: list[str] = field(default_factory=list)


class SkillService:
    """Own skill discovery, reading, and run-scoped activation semantics"""

    def __init__(self, *, repository: SkillRepository, formatter, diagnostics: DiagnosticSink, state: ActiveSkills | None = None) -> None:
        """Store the repository, formatter, and run-scoped activation state"""
        self.repository = repository
        self.formatter = formatter

        if state is not None:
            self.state = state
        else:
            self.state = ActiveSkills()

        self.diagnostics = diagnostics
        self._contextual_skills: dict[str, Callable[[SkillInfo], str]] = {}
        self._subagent_mode: str | None = None
        self._loaded_subagent_mode: str | None = None

    @property
    def user_directory(self) -> Path:
        """Return the user-skill destination for frontend hints."""
        return self.repository.user_directory

    def list(self) -> list[SkillSummary]:
        """List available skill summaries"""
        return list(self.repository.list())

    def read(self, name: str) -> str:
        """Read effective skill content by name"""
        if name not in self._contextual_skills:
            return self.repository.read(name=name)
        skill = self.load(name=name)
        return skill.body if skill is not None else ""

    def load(self, name: str) -> SkillInfo | None:
        """Load a skill, selecting current-mode instructions when configured."""
        skill = self.repository.load(name=name)
        if skill is not None and skill.name in self._contextual_skills:
            return replace(skill, body=self._contextual_skills[skill.name](skill))
        return skill

    def configure_subagents(self, *, mode: str, renderer: Callable[[SkillInfo], str]) -> None:
        """Configure the run's dynamically rendered subagents skill."""
        if mode not in {"agent", "swarm"}:
            return
        self._subagent_mode = mode
        self._contextual_skills["subagents"] = renderer

    def mark_loaded(self, *, name: str) -> None:
        """Track the mode whose instructions the agent actually received."""
        if name == "subagents":
            self._loaded_subagent_mode = self._subagent_mode

    def subagents_ready(self, *, mode: str) -> bool:
        """Prevent calls with absent or stale mode-specific instructions."""
        return self._subagent_mode == mode and self._loaded_subagent_mode == mode

    def create(self, *, name: str, description: str, body: str) -> SkillInfo:
        """Write and return a new user skill"""
        return self.repository.create(name=name, description=description, body=body)

    def remove(self, *, name: str) -> bool:
        """Delete a user skill and clear its active canonical name"""
        skill = self.repository.load(name=name)
        removed = self.repository.remove(name=name)

        if removed and skill is not None:
            self.state.active.discard(skill.name)
            if skill.name == "subagents":
                self._loaded_subagent_mode = None

            emit(sink=self.diagnostics, level="info", event_name="skill.remove", values={"name": skill.name})

        return removed

    def activate(self, name: str) -> None:
        """Activate a skill and queue its instructions"""
        skill = self.load(name=name)

        if skill is None:
            emit(sink=self.diagnostics, level="warning", event_name="skill.activate.not_found", values={"name": name})

            return

        emit(sink=self.diagnostics, level="info", event_name="skill.activate", values={"name": skill.name})

        message = self.formatter.format_skill_activation(name=skill.name, body=skill.body)
        self.state.active.add(skill.name)
        self.mark_loaded(name=skill.name)
        self.state.pending_messages.append(message)

    def deactivate(self, name: str) -> None:
        """Deactivate a skill and queue the state change"""
        emit(sink=self.diagnostics, level="info", event_name="skill.deactivate", values={"name": name})

        message = self.formatter.format_skill_deactivation(name=name)
        self.state.active.discard(name)
        if name == "subagents":
            self._loaded_subagent_mode = None
        self.state.pending_messages.append(message)

    def consume_messages(self) -> list[str]:
        """Remove and return all queued skill state messages"""
        messages = list(self.state.pending_messages)
        self.state.pending_messages.clear()

        return messages

    def reset(self) -> None:
        """Clear active skills and queued messages"""
        self.state.active.clear()
        self.state.pending_messages.clear()
        self._loaded_subagent_mode = None

    def is_active(self, name: str) -> bool:
        """Report whether a named skill is active"""
        return name in self.state.active

    def is_user(self, *, skill: SkillInfo) -> bool:
        """Report whether a skill belongs to the user skill directory"""
        return self.repository.is_user(skill=skill)
