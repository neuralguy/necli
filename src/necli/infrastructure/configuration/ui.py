from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

import tomlkit
from prompt_toolkit.styles import Style as TerminalStyle
from pygments.style import Style as PygmentsStyle
from pygments.token import string_to_tokentype
from rich import box
from rich.color import Color, ColorParseError
from rich.errors import StyleSyntaxError
from rich.spinner import SPINNERS
from rich.style import Style
from wcwidth import width as terminal_width

from necli.core.ports.settings import SettingsPort
from necli.infrastructure.configuration.paths import resource_path
from necli.infrastructure.persistence.atomic import atomic_write_text, lock_file


def _merge(*, base: dict, override: dict) -> dict:
    """Overlay nested tables while replacing scalar values and arrays"""
    result = deepcopy(base)

    for key, value in override.items():
        if key == "extend":
            continue

        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(base=result[key], override=value)
        else:
            result[key] = deepcopy(value)

    return result


def _value(*, data: dict, key: str, default: object = None) -> Any:
    """Read an isolated value using a dotted configuration path"""
    current = data

    for part in key.split("."):
        if not isinstance(current, dict) or part not in current:
            return default

        current = current[part]

    if isinstance(current, (dict, list)):
        return deepcopy(current)

    return current


def _resolve_color_roles(*, document: dict) -> None:
    """Expand appearance color references against the final inherited palette"""
    colors = document["colors"]

    for section in (
        document["styles"], document["markdown_styles"], document["terminal_styles"],
        document["syntax"]["tokens"],
    ):
        for name, value in section.items():
            for role, color in colors.items():
                value = value.replace(f"{{{role}}}", color)

            section[name] = value

    for name in ("background", "highlight"):
        value = document["syntax"][name]
        if value.startswith("{") and value.endswith("}"):
            document["syntax"][name] = colors.get(value[1:-1], value)


def relative_luminance(*, color: str) -> float:
    """Compute the WCAG relative luminance of a terminal color"""
    rgb = Color.parse(color=color).get_truecolor()
    channels = [value / 255 for value in (rgb.red, rgb.green, rgb.blue)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


class UiSettingsAdapter(SettingsPort):
    """Own inherited terminal appearance and local comment-preserving TOML writes"""

    def __init__(self, *, general: SettingsPort, file: Path) -> None:
        """Store configuration ownership without reading or creating files"""
        self._general = general
        self._file = file
        self._lock_path = file.with_name(name=f"{file.name}.lock")
        self._documents: dict[Path, tuple[int, int, dict]] = {}
        self._resolved: dict | None = None
        self._revision = 0
        self._resolved_stamps: dict[Path, tuple[int, int]] = {}
        self._defaults: dict | None = None
        self._defaults_stamp: tuple[int, int] | None = None
        self._bundle_root: Path | None = None

    def _builtin_directory(self) -> Path:
        """Locate packaged appearance resources in source and frozen installations"""
        # The installation root cannot change while this settings owner is alive.
        # Do not resolve and stat the module path for every rendered UI cell.
        if self._bundle_root is None:
            self._bundle_root = resource_path("_bundle", "ui")
        return self._bundle_root

    def _read(self, *, file: Path) -> dict:
        """Read changed documents and retain parsed snapshots for repeated rendering"""
        stamp = file.stat()
        cached = self._documents.get(file)

        if cached is not None and cached[:2] == (stamp.st_mtime_ns, stamp.st_size):
            return deepcopy(cached[2])

        try:
            data = tomlkit.parse(string=file.read_text(encoding="utf-8")).unwrap()
        except tomlkit.exceptions.ParseError as error:
            raise ValueError(f"Invalid UI TOML in {file}: {error}") from error

        self._documents[file] = (stamp.st_mtime_ns, stamp.st_size, data)
        return deepcopy(data)

    def _default_template(self) -> dict:
        """Cache the base document until appearance refresh detects a change"""
        if self._defaults is None:
            file = self._builtin_directory() / "base.toml"
            self._defaults = self._read(file=file)
            self._defaults_stamp = self._documents[file][:2]

        return self._defaults

    def _parent(self, *, reference: str, owner: Path) -> Path:
        """Resolve a local parent or an explicitly named bundled resource"""
        if reference.startswith("builtin:"):
            root = self._builtin_directory().resolve()
            parent = (root / reference.removeprefix("builtin:")).resolve()

            if not parent.is_relative_to(root):
                raise ValueError(f"Bundled UI path escapes its resource directory: {reference}")

            return parent

        return (owner.parent / Path(reference).expanduser()).resolve()

    def _resolve(
        self, *, file: Path, chain: tuple[Path, ...] = (), local: dict | None = None, variant: str | None = None,
    ) -> dict:
        """Resolve one parent chain and overlay the requested variant section at every level"""
        file = file.resolve()

        if file in chain:
            raise ValueError(f"UI inheritance cycle: {' -> '.join(map(str, (*chain, file)))}")

        if local is None:
            local = self._read(file=file)

        base = {}
        reference = local.get("extend")

        if reference is not None:
            if not isinstance(reference, str) or not reference.strip():
                raise ValueError(f"{file}: extend must be one nonempty file path")

            base = self._resolve(
                file=self._parent(reference=reference, owner=file), chain=(*chain, file), variant=variant,
            )

        merged = _merge(base=base, override=local)
        section = local.get(variant) if variant in ("dark", "light") else None

        if isinstance(section, dict):
            merged = _merge(base=merged, override=section)

        for name in ("dark", "light"):
            merged.pop(name, None)

        return merged

    def _validate(self, *, data: dict, template: dict, colors: dict, path: str = "") -> None:
        """Reject unknown appearance fields, wrong types and invalid display values"""
        for key, value in data.items():
            location = f"{path}{key}"

            if path == "" and key == "variant":
                if value not in ("dark", "light"):
                    raise ValueError(f"{self._file}: variant must be dark or light")

                continue

            if key not in template:
                if path == "tools.":
                    expected = template["_default"]
                elif path in ("syntax.tokens.", "colors."):
                    expected = ""
                elif path == "tool_categories.":
                    expected = template["files"]
                elif path.startswith("tools.") and key == "color":
                    expected = ""
                else:
                    raise ValueError(f"{self._file}: unknown UI setting {location}")
            else:
                expected = template[key]

            if type(value) is not type(expected):
                raise ValueError(f"{self._file}: invalid type for {location}")

            if isinstance(value, dict):
                self._validate(data=value, template=expected, colors=colors, path=f"{location}.")
            elif path == "colors." or (path == "diff_colors." and not key.startswith("prefix") and value):
                try:
                    Color.parse(color=value)
                except ColorParseError as error:
                    raise ValueError(f"{self._file}: invalid color at {location}: {value}") from error
            elif (
                path == "symbols."
                and key in (
                    "horizontal", "input_cursor", "password", "input_edge",
                    "progress_filled", "progress_empty", "phase_active", "bullet", "multiplier",
                )
            ) or (path == "menu_icons." and key in ("bar_filled", "bar_empty", "swatch")):
                if terminal_width(value) != 1:
                    raise ValueError(f"{self._file}: {location} must occupy one terminal cell")

            elif path == "borders.":
                if not isinstance(getattr(box, value, None), box.Box):
                    raise ValueError(f"{self._file}: invalid border at {location}: {value}")

            elif path == "animation." and key in ("shimmer_radius", "shimmer_step_seconds") and value <= 0:
                raise ValueError(f"{self._file}: {location} must be positive")
            elif key == "color_role" and value not in colors:
                raise ValueError(f"{self._file}: unknown color role at {location}: {value}")
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and value < 0:
                raise ValueError(f"{self._file}: {location} cannot be negative")
            elif isinstance(value, list):
                if expected and any(type(item) is not type(expected[0]) for item in value):
                    raise ValueError(f"{self._file}: invalid array entries at {location}")

                if path == "paddings.":
                    if len(value) not in (1, 2, 4):
                        raise ValueError(f"{self._file}: {location} requires one, two or four entries")

                    if any(item < 0 for item in value):
                        raise ValueError(f"{self._file}: {location} cannot contain negative padding")

        if path == "animation." and not data["preview_brightness"]:
            raise ValueError(f"{self._file}: animation.preview_brightness cannot be empty")

        if path == "spinner.":
            if not data.get("frames"):
                raise ValueError(f"{self._file}: spinner.frames cannot be empty")

            if data["rich_name"] not in SPINNERS:
                raise ValueError(f"{self._file}: unknown Rich spinner: {data['rich_name']}")

        if path == "diff." and data.get("mode") not in ("inline", "side_by_side"):
            raise ValueError(f"{self._file}: diff.mode must be inline or side_by_side")

    def _checked(self, *, local: dict, require_hex_colors: bool = False) -> dict:
        """Validate the complete inherited document before exposing or saving it"""
        base = self._default_template()
        resolved = self._resolve(file=self._file, local=local, variant=local.get("variant", "dark"))
        self._validate(data=resolved, template=base, colors=resolved.get("colors", {}))

        for key in base:
            if key not in resolved:
                raise ValueError(f"{self._file}: missing UI section {key}, extend a complete base")

        if require_hex_colors:
            non_hex = [
                f"colors.{role}" for role, value in resolved["colors"].items()
                if not re.fullmatch(r"#[0-9a-fA-F]{6}", value)
            ]
            if non_hex:
                raise ValueError(f'{", ".join(non_hex)}: use "#RRGGBB" for ANSI renderers')

        _resolve_color_roles(document=resolved)

        for section in ("styles", "markdown_styles"):
            for name, value in resolved[section].items():
                try:
                    Style.parse(style_definition=value)
                except StyleSyntaxError as error:
                    raise ValueError(f"{self._file}: invalid style at {section}.{name}: {value}") from error

        for name in ("background", "highlight"):
            try:
                Color.parse(color=resolved["syntax"][name])
            except ColorParseError as error:
                raise ValueError(f"{self._file}: invalid color at syntax.{name}") from error

        TerminalStyle.from_dict(style_dict=resolved["terminal_styles"])
        type("ValidatedSyntaxStyle", (PygmentsStyle,), {
            "styles": {string_to_tokentype(s=token): value for token, value in resolved["syntax"]["tokens"].items()},
        })

        return resolved

    def resolve_theme(self, *, variant: str) -> dict:
        """Read the owned file as a theme without migrating or writing settings."""
        local = self._read(file=self._file.resolve())
        for name in ("dark", "light"):
            if name in local and not isinstance(local[name], dict):
                raise ValueError(f"{self._file}: {name} must be a TOML table")

        return self._checked(local={**local, "variant": variant}, require_hex_colors=True)

    def _ensure_local(self) -> None:
        """Create the shared UI document once before reading its settings"""
        if not self._file.exists():
            with lock_file(path=self._lock_path):
                self._local()

    def _local(self) -> tomlkit.TOMLDocument:
        """Load local overrides or migrate legacy JSON while holding the UI file lock"""
        if self._file.exists():
            return tomlkit.parse(string=self._file.read_text(encoding="utf-8"))

        legacy = self._file.with_suffix(".json")
        data = {}

        if legacy.exists():
            data = json.loads(s=legacy.read_text(encoding="utf-8"))

            if not isinstance(data, dict):
                raise ValueError(f"UI settings file must contain a JSON object: {legacy}")

        document = tomlkit.document()
        document["extend"] = "builtin:themes/necli.toml"
        colors = self._general.get(key="theme_custom", default={})

        if colors:
            document["colors"] = colors

        runtime_values = {}

        for section, values in data.items():
            if isinstance(values, dict):
                values = {key: value for key, value in values.items() if value is not None}

                for runtime in ("first_run_shown", "max_concurrency"):
                    if runtime in values:
                        runtime_values[f"{section}.{runtime}"] = values.pop(runtime)

            document[section] = values

        self._checked(local=document.unwrap())

        for key, value in runtime_values.items():
            self._general.set_value(key=key, value=value)

        atomic_write_text(path=self._file, text=tomlkit.dumps(data=document))
        return document

    def refresh_appearance(self) -> None:
        """Check participating documents at the next user submission boundary"""
        for file, stamp in self._resolved_stamps.items():
            current = file.stat()

            if (current.st_mtime_ns, current.st_size) != stamp:
                self._resolved = None
                self._defaults = None
                break

    def _appearance(self) -> dict:
        """Reuse validated appearance without filesystem checks during rendering"""
        if self._resolved is None:
            self._ensure_local()
            self._documents.clear()
            self._resolved = self._checked(local=self._read(file=self._file))
            self._resolved_stamps = {
                file: stamp[:2] for file, stamp in self._documents.items()
            }
            self._resolved_stamps[self._builtin_directory() / "base.toml"] = self._defaults_stamp
            self._revision += 1

        return self._resolved

    def appearance_revision(self) -> int:
        """Identify the validated current theme for presentation-level caches"""
        self._appearance()
        return self._revision

    def get(self, *, key: str, default: object = None) -> object:
        """Read resolved appearance, resource metadata or general runtime settings"""
        if key == "ui.defaults":
            return deepcopy(self._default_template())

        if key == "ui.themes":
            discovered = [
                (file.stem, file)
                for file in sorted((self._builtin_directory() / "themes").glob(pattern="*.toml"))
            ]
            discovered += [
                (f"themes/{file.stem}", file)
                for file in sorted((self._file.parent / "themes").glob(pattern="*.toml"))
            ]
            themes = {}

            for name, file in discovered:
                dark = self._resolve(file=file, variant="dark")
                light = self._resolve(file=file, variant="light")

                _resolve_color_roles(document=dark)
                _resolve_color_roles(document=light)

                if dark != light:
                    themes[name] = {"variants": ["dark", "light"], "dark": dark, "light": light}
                    continue

                polarity = "light" if relative_luminance(color=dark["colors"]["bg_output"]) >= 0.5 else "dark"
                themes[name] = {"variants": [polarity], polarity: dark}

            return themes

        if key in ("mascot.first_run_shown", "subagent.max_concurrency"):
            self._ensure_local()
            return self._general.get(key=key, default=default)

        roots = self._default_template()

        if key.split(".")[0] not in roots and key not in ("extend", "variant", "ui.resolved"):
            return self._general.get(key=key, default=default)

        resolved = self._appearance()

        if key == "extend":
            return self._documents[self._file][2].get("extend", default)

        if key == "variant":
            return self._documents[self._file][2].get("variant", default)

        if key == "ui.resolved":
            return deepcopy(resolved)

        return _value(data=resolved, key=key, default=default)

    def set_value(self, *, key: str, value: object) -> None:
        """Validate and write one local override or general setting"""
        roots = self._default_template()

        if key in ("mascot.first_run_shown", "subagent.max_concurrency") or (
            key.split(".")[0] not in roots and key not in ("extend", "variant")
        ):
            self._general.set_value(key=key, value=value)
            return

        self.set_values(values={key: value})

    def set_values(self, *, values: dict[str, object]) -> None:
        """Update a group of settings owned by the same document"""
        roots = self._default_template()
        appearance_locs = {
            key for key in values if key not in ("mascot.first_run_shown", "subagent.max_concurrency")
            and (key in ("extend", "variant") or key.split(".")[0] in roots)
        }

        if not appearance_locs:
            self._general.set_values(values=values)
            return

        if appearance_locs != values.keys():
            raise ValueError("An update cannot mix appearance and general settings")

        with lock_file(path=self._lock_path):
            document = self._local()

            for key, value in values.items():
                current = document
                parts = key.split(".")

                for part in parts[:-1]:
                    if part not in current:
                        current[part] = tomlkit.table()

                    current = current[part]

                current[parts[-1]] = value

            self._checked(local=document.unwrap())
            atomic_write_text(path=self._file, text=tomlkit.dumps(data=document))

        self._resolved = None
