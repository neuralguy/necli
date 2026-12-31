import csv
import json
import re
from pathlib import Path

CRATES = Path(__file__).resolve().parents[1] / 'crates'
REPO = 'https://github.com/neuralguy/necli'


def source(path):
    return (CRATES / path).read_text()


def translations(lang):
    with (Path(__file__).parent / 'guides/reference.tsv').open() as file:
        return {row['id']: row[lang] for row in csv.DictReader(file, delimiter='\t')}


def commands(lang):
    localized = lang not in ('en', 'ru')
    extra = translations(lang) if localized else {}
    locale = '' if localized else source(f'necli-resources/src/bundle/locales/{lang}.rs')
    strings = {key: json.loads(value) for key, value in re.findall(
        r'\("((?:help\.(?:guide\.|section\.|cat_)|keybinds\.)\w+)", (".*")\)', locale)}
    catalog = source('necli-presentation/src/commands/definitions/catalog.rs')
    entries = re.findall(r'name: "/(\w+)",\s+category: "(\w+)"', catalog)
    if not entries or len(entries) != catalog.count('CommandDefinition {'):
        raise ValueError('Unrecognized command registry')
    intro = ('Команды вводятся в строке чата, а не в системной оболочке. Нажмите `/` и начните вводить название.' if lang == 'ru' else
             'Enter commands in chat, not in your system shell. Type `/` followed by part of the name.')
    pages = []
    for category in dict.fromkeys(group for _, group in entries):
        title = extra[category] if localized else strings['help.cat_' + category]
        page = [f'# cmd-{category} | / {title}', extra.get('intro', intro)]
        for name, group in entries:
            if group != category:
                continue
            page.append(f'## {name} | /{name}')
            if localized:
                page.append(extra['/' + name])
                continue
            parts = re.split(r'^@(why|usage|examples|tip)\n', strings[f'help.guide.{name}'], flags=re.M)
            if parts[0] or len(parts) < 5:
                raise ValueError(name)
            for label, body in zip(parts[1::2], parts[2::2], strict=True):
                lines = body.strip().splitlines()
                if label != 'why':
                    page.append('### ' + strings['help.section.' + label].capitalize())
                for line in lines:
                    if line.startswith('/'):
                        command, sep, desc = line.partition(' — ')
                        line = f'`{command}`{sep}{desc}'
                    page.append(line)
        pages.append('\n\n'.join(page))
    keys = source('necli-terminal/src/ui/keybindings.rs').split('shortcuts! {')[1].split('}')[0]
    pairs = re.findall(r'"(\w+)" = "([^"]+)"', keys)
    if len(pairs) != keys.count(' = '):
        raise ValueError('Unrecognized keybindings')
    title, heading, action = ('Горячие клавиши', 'По умолчанию', 'Действие') if lang == 'ru' else ('Keyboard shortcuts', 'Defaults', 'Action')
    if localized:
        title, heading, action = extra['keys'], extra['defaults'], extra['action']
        description = extra['/keybinds']
    else:
        description = strings['help.guide.keybinds'].split('@usage\n/keybinds\n')[1].splitlines()[0]
    table = [f'# keys | {title}\n\n{description}',
             f'\n## defaults | {heading}\n\n| {action} | /keybinds |', '| --- | --- |']
    for key, combo in pairs:
        label = extra[key] if localized else strings['keybinds.' + key]
        table.append(f'| {label} | `{combo}` |')
    return '\n\n'.join(pages + ['\n'.join(table)])


def repository(lang):
    ru = lang == 'ru'
    title = 'Карта исходников' if ru else 'Source map'
    intro = ('Ссылки открывают файлы в основной ветке. Справа указаны публичные типы и контракты верхнего уровня. Зависимости перечислены только внутри рабочего пространства.' if ru else
             'Links open files on the main branch. The right column lists top-level public types and contracts. Dependencies only include workspace packages.')
    if lang not in ('en', 'ru'):
        extra = translations(lang)
        title, intro = extra['sources'], extra['source_intro']
    pages = [f'# sources | {title}\n\n{intro}']
    for package in sorted(CRATES.glob('necli*/Cargo.toml')):
        name = package.parent.name
        dependencies = re.findall(r'^(necli[\w-]*)[. ]', package.read_text().split('[dev-dependencies]')[0], re.M)
        pages.append(f'\n## {name} | {name}\n\n[Cargo.toml]({REPO}/blob/main/crates/{name}/Cargo.toml) ' + ' '.join(f'→ [{d}](#{d})' for d in dependencies))
        pages.append('\n| src/ | struct · enum · trait |\n| --- | --- |')
        root = package.parent / 'src'
        for file in sorted(root.rglob('*.rs')):
            path = file.relative_to(root).as_posix()
            if 'tests' in file.parts or file.stem.endswith('_tests'):
                continue
            body = file.read_text()
            declarations = []
            for match in re.finditer(r'^pub (?:struct|trait|enum) (\w+)', body, re.M):
                line = body.count('\n', 0, match.start()) + 1
                declarations.append(f'[{match[1]}]({REPO}/blob/main/crates/{name}/src/{path}#L{line})')
            pages.append(f'| [{path}]({REPO}/blob/main/crates/{name}/src/{path}) | {", ".join(declarations)} |')
    return '\n'.join(pages)


def defaults(lang):
    store = source('necli-infra/src/persistence/settings_store.rs').split('static DEFAULT_CONFIG:')[1].split('\n});')[0]
    subq = re.search(r'SUBQ_API_KEY_SETTING: &str = "(\w+)"', source('necli-core/src/ports/decisions.rs'))[1]
    store = store.replace('SUBQ_API_KEY_SETTING.into()', f'"{subq}".into()')
    pairs = re.findall(r'data.insert\("(\w+)".into\(\), json!\((.*)\)\);', store)
    if len(pairs) != store.count('data.insert('):
        raise ValueError('Unrecognized default settings')
    title, intro, heading = ('Начальные настройки', 'Значения из сборки до применения профиля и параметров запуска. Это не содержимое вашего профиля. Меняйте отдельные параметры через меню, не заменяйте ими файл целиком.', 'Значение') if lang == 'ru' else ('Built-in defaults', 'Values before profile and invocation overrides, not a dump of your profile. Change individual options in the menus rather than replacing your files.', 'Value')
    if lang not in ('en', 'ru'):
        extra = translations(lang)
        title, intro, heading = extra['settings'], extra['settings_intro'], extra['value']
    lines = [f'# defaults | {title}\n\n{intro}', f'\n## config | config.json\n\n| {heading} | JSON |\n| --- | --- |']
    lines.extend(f'| `{key}` | `{value}` |' for key, value in pairs)
    theme = source('necli-resources/src/bundle/ui/base.toml')
    for part in re.split(r'(?=^\[\w+\]$)', theme, flags=re.M):
        name = part.splitlines()[0].strip('[]') if part.startswith('[') else 'root'
        lines.append(f'\n## ui-{name} | ui.toml · {name}\n\n```toml\n{part.strip()}\n```')
    return '\n'.join(lines)
