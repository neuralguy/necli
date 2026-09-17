"""Select mascot phrases with cooldown, anti-repeat, ambient themes, and rare lines

Classes:
    Talker - Selects event or ambient phrases while limiting repetition
        __init__ - Initializes phrase selection state
        pick - Returns one phrase for an event when its cooldown allows one
        _pick_event - Selects a contextual event phrase or an ambient replacement
        _pick_ambient - Selects a phrase from a recently unused ambient theme
        _pick_variant - Selects one phrase while avoiding recent global and pool history
"""

from __future__ import annotations

import random
import time
from datetime import datetime

from ui.mascot_phrases import AMBIENT_PHRASES, RARE_PHRASES, REACTION_PHRASES


class Talker:
    """Select event or ambient phrases while limiting repetition"""

    def __init__(
        self,
        *,
        clock=time.monotonic,
        rng: random.Random | None = None,
        first_done: bool = False,
    ) -> None:
        """Initialize phrase selection state"""
        self._clock = clock
        self._rng = rng or random.Random()
        self._last_used: dict[str, float] = {}
        self._recent_by_pool: dict[str, list[str]] = {}
        self._recent_phrases: list[str] = []
        self._recent_categories: list[str] = []
        self.first_done = first_done

    def pick(
        self,
        event: str,
        *,
        force: bool = False,
        count: int | None = None,
    ) -> str | None:
        """Return one phrase for an event when its cooldown allows one"""
        if event == "first_run":
            if self.first_done:
                return None

            self.first_done = True

        if event != "ambient" and event not in REACTION_PHRASES:
            return None

        now = self._clock()

        if not force and now - self._last_used.get(event, -1e9) < 90.0:
            return None

        self._last_used[event] = now

        if event != "first_run" and self._rng.random() < 0.01:
            choice = self._pick_variant(pool_key="rare", variants=RARE_PHRASES)
        else:
            choice = self._pick_event(event=event)

        if count is not None:
            choice = choice.replace("{N}", str(count))

        return choice

    def _pick_event(self, event: str) -> str:
        """Select a contextual event phrase or an ambient replacement"""
        if event == "ambient":
            return self._pick_ambient()

        if event == "idle_short" and self._rng.random() < 0.8:
            return self._pick_ambient()

        if event == "idle_long" and self._rng.random() < 0.9:
            return self._pick_ambient()

        if event == "task_done" and self._rng.random() < 0.6:
            return self._pick_ambient()

        return self._pick_variant(pool_key=event, variants=REACTION_PHRASES[event])

    def _pick_ambient(self) -> str:
        """Select a phrase from a recently unused ambient theme"""
        categories = list(AMBIENT_PHRASES)
        hour = datetime.now().hour

        if 6 <= hour < 23:
            categories.remove("late_night")

        available = [name for name in categories if name not in self._recent_categories]

        if not available:
            available = categories

        category = self._rng.choice(available)
        self._recent_categories.append(category)
        del self._recent_categories[:-5]
        return self._pick_variant(
            pool_key=f"ambient:{category}",
            variants=AMBIENT_PHRASES[category],
        )

    def _pick_variant(self, pool_key: str, variants: list[str]) -> str:
        """Select one phrase while avoiding recent global and pool history"""
        recent_pool = self._recent_by_pool.setdefault(pool_key, [])
        pool = [
            phrase
            for phrase in variants
            if phrase not in recent_pool and phrase not in self._recent_phrases
        ]

        if not pool:
            pool = [phrase for phrase in variants if phrase not in recent_pool]

        if not pool:
            pool = variants

        choice = self._rng.choice(pool)
        recent_pool.append(choice)
        pool_limit = min(20, max(1, len(variants) - 1))
        del recent_pool[:-pool_limit]
        self._recent_phrases.append(choice)
        del self._recent_phrases[:-80]
        return choice
