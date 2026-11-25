from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from loguru import logger

from necli.core.models.skills import SkillInfo
from necli.infrastructure.configuration.frontmatter import parse_frontmatter
from necli.infrastructure.configuration.paths import BASE_DIR
from necli.infrastructure.hooks.schema import HookMatcher, HookSpec
from necli.infrastructure.persistence.atomic import atomic_write_json


def _name(*, value: str) -> str:
    """Validate a package identifier used in namespaces and configuration"""
    if not value or not value[0].isalnum() or not all(char.isalnum() or char in '-_.' for char in value):
        raise ValueError(f"Invalid plugin identifier: {value!r}")

    return value


def _json(*, path: Path) -> dict:
    """Read a JSON object without suppressing malformed configuration"""
    value = json.loads(s=path.read_text(encoding="utf-8"))

    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")

    return value


def _replace_plugin_root(*, value, root: Path):
    """Expand plugin-root tokens recursively in JSON-compatible values."""
    if isinstance(value, str):
        return value.replace('${CLAUDE_PLUGIN_ROOT}', str(root)).replace('${PLUGIN_ROOT}', str(root))
    if isinstance(value, list):
        return [_replace_plugin_root(value=item, root=root) for item in value]
    if isinstance(value, dict):
        return {
            _replace_plugin_root(value=key, root=root): _replace_plugin_root(value=item, root=root)
            for key, item in value.items()
        }
    return value


def _inside(*, root: Path, value: str) -> Path:
    """Resolve a package component without escaping the package directory"""
    path = (root / value).resolve()

    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Component escapes plugin directory: {value}")

    return path


def _checkout(*, source: str, destination: Path) -> Path:
    """Copy local content or clone a repository without executing package code"""
    local = Path(source).expanduser()

    if local.is_dir():
        shutil.copytree(src=local, dst=destination, symlinks=False)
    else:
        remote = source

        if '://' not in source and not source.startswith('git@'):
            parts = source.split('/')

            if len(parts) != 2 or not all(parts):
                raise ValueError(f"Expected an existing directory, Git URL, or owner/repository: {source}")

            remote = f"https://github.com/{source}.git"

        subprocess.run(args=['git', 'clone', '--depth', '1', '--', remote, str(destination)], check=True, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)

    return destination


class FilesystemPluginManager:
    """Own package installation, catalogs, persistence, and runtime discovery"""

    def __init__(self, *, directory: Path | None = None) -> None:
        """Bind an isolated package storage directory"""
        if directory is None:
            directory = BASE_DIR / 'plugins'

        self.directory = directory

    def _load(self) -> dict:
        """Read the persisted package registry"""
        path = self.directory / 'registry.json'

        if not path.exists():
            return {'plugins': {}, 'marketplaces': {}}

        return _json(path=path)

    def _save(self, *, state: dict) -> None:
        """Atomically persist the registry"""
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path=self.directory / 'registry.json', data=state)

    def list(self) -> list[dict]:
        """Return installed packages sorted by identifier"""
        return sorted(self._load()['plugins'].values(), key=lambda entry: entry['name'])

    def marketplaces(self) -> list[dict]:
        """Return registered marketplaces sorted by identifier"""
        return sorted(self._load()['marketplaces'].values(), key=lambda entry: entry['name'])

    def _catalog(self, *, root: Path) -> dict:
        """Load a Claude-compatible marketplace catalog"""
        catalog = _json(path=root / '.claude-plugin' / 'marketplace.json')
        _name(value=catalog['name'])

        if not isinstance(catalog.get('plugins'), list):
            raise ValueError('Marketplace must contain a plugins array')

        return catalog

    def add_marketplace(self, *, source: str) -> dict:
        """Register a checked marketplace source without installing its packages"""
        with TemporaryDirectory(prefix='plugin-marketplace-') as temporary:
            root = _checkout(source=source, destination=Path(temporary) / 'source')
            catalog = self._catalog(root=root)

        if Path(source).expanduser().is_dir():
            source = str(Path(source).expanduser().resolve())

        entry = {'name': catalog['name'], 'source': source}
        state = self._load()
        state['marketplaces'][entry['name']] = entry
        self._save(state=state)
        return entry

    def remove_marketplace(self, *, name: str) -> None:
        """Forget a marketplace without removing installed packages"""
        state = self._load()
        del state['marketplaces'][name]
        self._save(state=state)

    def discover(self, *, name: str) -> list[dict]:
        """Fetch a marketplace and list its current package entries"""
        entry = self._load()['marketplaces'][name]

        with TemporaryDirectory(prefix='plugin-marketplace-') as temporary:
            root = _checkout(source=entry['source'], destination=Path(temporary) / 'source')
            return self._catalog(root=root)['plugins']

    def _acquire(self, *, source: str, destination: Path) -> Path:
        """Resolve a direct source or a namespaced marketplace package"""
        plugin, separator, marketplace = source.partition('@')
        markets = self._load()['marketplaces']

        if not separator or marketplace not in markets:
            return _checkout(source=source, destination=destination)

        catalog_root = _checkout(source=markets[marketplace]['source'], destination=destination)
        catalog = self._catalog(root=catalog_root)
        entry = next((entry for entry in catalog['plugins'] if entry['name'] == plugin), None)

        if entry is None:
            raise ValueError(f"Plugin not found: {source}")

        location = entry['source']

        if isinstance(location, str):
            return _inside(root=catalog_root, value=location)

        if location['source'] == 'github':
            remote = location['repo']
        elif location['source'] == 'url':
            remote = location['url']
        else:
            raise ValueError(f"Unsupported marketplace source: {location['source']}")

        if location.get('ref') or location.get('sha'):
            raise ValueError('Pinned marketplace revisions are not supported')

        return _checkout(source=remote, destination=destination.parent / 'external')

    def _components(self, *, root: Path, manifest: dict, key: str, default: str) -> list[Path]:
        """Resolve conventional and explicitly declared package components"""
        values = manifest.get(key, [])

        if isinstance(values, str):
            values = [values]

        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f"Expected component paths for {key}")

        result = []

        for value in [default, *values]:
            path = _inside(root=root, value=value)

            if path.exists() and path not in result:
                result.append(path)

        return result

    def _manifest(self, *, root: Path) -> dict:
        """Read supported plugin manifests or recognize a skill-only package"""
        for relative in ('.claude-plugin/plugin.json', '.codex-plugin/plugin.json', 'plugin.json'):
            path = root / relative

            if path.is_file():
                manifest = _json(path=path)
                _name(value=manifest['name'])
                return manifest

        if (root / 'skills').is_dir() or (root / 'SKILL.md').is_file():
            return {'name': _name(value=root.name)}

        raise ValueError('No plugin manifest or skills found')

    def install(self, *, source: str) -> dict:
        """Validate a package before publishing an isolated installed snapshot"""
        return self._install(source=source, expected_name=None)

    def _install(self, *, source: str, expected_name: str | None) -> dict:
        """Publish a validated snapshot and preserve enablement when updating"""
        self.directory.mkdir(parents=True, exist_ok=True)

        if Path(source).expanduser().is_dir():
            source = str(Path(source).expanduser().resolve())

        with TemporaryDirectory(prefix='staging-', dir=self.directory) as temporary:
            root = self._acquire(source=source, destination=Path(temporary) / 'source')
            manifest = self._manifest(root=root)

            if manifest['name'] == 'source' and not any((root / path).is_file() for path in ('.claude-plugin/plugin.json', '.codex-plugin/plugin.json', 'plugin.json')):
                manifest['name'] = _name(value=Path(source.split('@')[0]).stem)

            name = manifest['name']

            if expected_name is not None and name != expected_name:
                raise ValueError(f"Updated plugin name changed from {expected_name} to {name}")

            state = self._load()
            old = state['plugins'].get(name)
            enabled = True

            if old is not None:
                enabled = old['enabled']

            entry = {'name': name, 'description': manifest.get('description', ''), 'version': manifest.get('version', ''), 'source': source, 'enabled': enabled, 'directory': uuid4().hex, 'manifest': manifest}
            self._skills(entry=entry, root=root)
            self._mcp(entry=entry, root=root)
            self._hooks(entry=entry, root=root)
            destination = self.directory / entry['directory']
            shutil.copytree(src=root, dst=destination)
            state['plugins'][name] = entry

            try:
                self._save(state=state)
            except Exception:
                shutil.rmtree(path=destination)
                raise

        if old is not None:
            shutil.rmtree(path=self.directory / old['directory'])

        return entry

    def update(self, *, name: str) -> dict:
        """Replace a package using its recorded origin"""
        entry = self._load()['plugins'][name]
        return self._install(source=entry['source'], expected_name=name)

    def remove(self, *, name: str) -> None:
        """Unregister a package and remove only its installed snapshot"""
        state = self._load()
        entry = state['plugins'].pop(name)
        self._save(state=state)
        shutil.rmtree(path=self.directory / entry['directory'])

    def set_enabled(self, *, name: str, enabled: bool) -> None:
        """Persist whether a package contributes runtime capabilities"""
        state = self._load()
        state['plugins'][name]['enabled'] = enabled
        self._save(state=state)

    def _skills(self, *, entry: dict, root: Path) -> list[SkillInfo]:
        """Load namespaced skills, Markdown commands, and agent instructions"""
        result = []
        files = []

        if (root / 'SKILL.md').is_file():
            files.append((root / 'SKILL.md', entry['name']))

        for key, default in (('skills', 'skills'), ('commands', 'commands'), ('agents', 'agents')):
            for component in self._components(root=root, manifest=entry['manifest'], key=key, default=default):
                if component.is_file():
                    candidates = [component]
                elif key == 'skills':
                    candidates = sorted(component.rglob(pattern='SKILL.md'))
                else:
                    candidates = sorted(component.rglob(pattern='*.md'))

                for path in candidates:
                    _inside(root=root, value=str(path.relative_to(root)))
                    label = path.stem

                    if path.name == 'SKILL.md':
                        label = path.parent.name

                    files.append((path, label))

        for path, label in files:
            metadata, body = parse_frontmatter(text=path.read_text(encoding='utf-8'))
            name = metadata.get('name', label)
            result.append(SkillInfo(name=f"{entry['name']}:{name}", description=metadata.get('description', ''), path=path.parent, body=body.replace('${CLAUDE_PLUGIN_ROOT}', str(root)).replace('${PLUGIN_ROOT}', str(root)).strip()))

        return result

    def skills(self) -> list[SkillInfo]:
        """Discover instructions from enabled packages"""
        result = []

        for entry in self.list():
            if entry['enabled']:
                result.extend(self._skills(entry=entry, root=self.directory / entry['directory']))

        return result

    def _mcp(self, *, entry: dict, root: Path) -> list[dict]:
        """Load supported stdio MCP definitions with namespaced server identifiers"""
        value = entry['manifest'].get('mcpServers', '.mcp.json')

        if isinstance(value, str):
            path = _inside(root=root, value=value)

            if not path.exists():
                return []

            value = _json(path=path)

        servers = value.get('mcpServers', value)
        result = []

        for name, config in servers.items():
            if config.get('type', 'stdio') != 'stdio' or config.get('transport', 'stdio') != 'stdio' or 'command' not in config:
                raise ValueError(f"Plugin MCP server {name} requires unsupported transport")

            config = _replace_plugin_root(value=config, root=root)
            result.append({**config, 'id': f"plugin_{entry['name']}_{_name(value=name)}", 'transport': 'stdio', 'enabled': True})

        return result

    def mcp_servers(self) -> list[dict]:
        """Return effective MCP server definitions from enabled packages"""
        result = []

        for entry in self.list():
            if entry['enabled']:
                result.extend(self._mcp(entry=entry, root=self.directory / entry['directory']))

        return result

    def _hooks(self, *, entry: dict, root: Path) -> dict:
        """Read supported hook events and expand package-root references"""
        value = entry['manifest'].get('hooks', 'hooks/hooks.json')

        if isinstance(value, str):
            path = _inside(root=root, value=value)

            if not path.exists():
                return {}

            value = _json(path=path)

        events = value.get('hooks', value)
        unsupported = set(events) - {'PreToolUse', 'PostToolUse', 'UserPromptSubmit', 'Stop'}

        if unsupported:
            logger.warning(f"Plugin {entry['name']} skips unsupported hook events: {', '.join(sorted(unsupported))}")
            events = {event: groups for event, groups in events.items() if event not in unsupported}

        for groups in events.values():
            for group in groups:
                if 'hooks' in group:
                    hooks = HookMatcher.from_dict(d=group).hooks
                else:
                    hooks = [HookSpec.from_dict(d=group)]

                for hook in hooks:
                    hook.validate()

        return _replace_plugin_root(value=events, root=root)

    def hooks(self) -> dict:
        """Merge hook groups contributed by enabled packages"""
        result = {}

        for entry in self.list():
            if entry['enabled']:
                for event, groups in self._hooks(entry=entry, root=self.directory / entry['directory']).items():
                    result.setdefault(event, []).extend(groups)

        return result
