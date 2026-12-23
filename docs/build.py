import json
import re
import shutil
import sys
from html import unescape
from pathlib import Path

import markdown
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from catalog import REPO, commands, defaults, repository
from short import localized

ROOT = Path(__file__).resolve().parent
GROUPS = (('start', 'models', 'terminal'), ('access', 'files', 'agents'), ('run', 'api', 'telegram', 'faq'),
          ('cmd-session', 'cmd-model', 'cmd-tools', 'cmd-display', 'cmd-misc', 'keys'),
          ('architecture', 'engine', 'providers', 'execution', 'storage', 'interfaces', 'development', 'sdk', 'defaults', 'sources'))
LANGS = dict(en='English', ru='Русский', es='Español', fr='Français', zh='简体中文')
LABELS = 'docs search empty copy copied select theme language menu toc prev next reference basics work integrations'.split()


def text(html):
    return ' '.join(unescape(re.sub(r'<[^>]+>', ' ', html)).split())


def parse(source, reference=False):
    pages = {}
    for block in re.split(r'^# (?=[\w-]+ \| )', source, flags=re.M)[1:]:
        heading, body = block.split('\n', 1)
        slug, title = heading.split(' | ', 1)
        sections = []
        document = [f'# {title}']
        section_pattern = r'^## ' if reference else r'^## (?=[\w-]+ \| )'
        for part in re.split(section_pattern, body, flags=re.M):
            anchor = subtitle = ''
            if sections:
                subtitle, part = part.split('\n', 1)
                if reference:
                    anchor = re.sub(r'[^a-z0-9]+', '-', subtitle.lower()).strip('-')
                else:
                    anchor, subtitle = subtitle.split(' | ', 1)
                if not anchor or any(s['id'] == anchor for s in sections):
                    raise ValueError(f'Invalid anchor: {slug}/{anchor}')
                document.append('## ' + subtitle)
            if not part.strip():
                raise ValueError(f'Empty section: {slug}/{anchor}')
            document.append(part.strip())
            html = markdown.markdown(part.strip(), extensions=['fenced_code', 'tables'])
            sections.append(dict(id=anchor, title=subtitle, html=html, text=text(html)))
        if slug in pages:
            raise ValueError(f'Duplicate page: {slug}')
        pages[slug] = dict(slug=slug, title=title, sections=sections, markdown='\n\n'.join(document) + '\n',
                           url='./' if slug == 'start' else slug + '.html')
    return pages


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError('Choose an empty output directory')
    env = Environment(loader=FileSystemLoader(ROOT), autoescape=True, undefined=StrictUndefined)
    template = env.get_template('page.html')
    shutil.copytree(ROOT / 'assets', out / 'assets')
    examples = dict(part.strip().split('\n', 1) for part in re.split(r'^# ', (ROOT / 'examples.md').read_text(), flags=re.M)[1:])
    reference = (ROOT / 'reference.md').read_text().split('## Installation and updates', 1)[1]
    reference = reference.replace('](../crates/', f']({REPO}/blob/main/crates/')
    ref = parse('# reference | Reference\nNeCLI · CLI, HTTP API, SDK & development\n\n## Installation and updates' + reference, True)
    labels = json.loads((ROOT / 'labels.json').read_text())
    for lang in LANGS:
        if lang in ('ru', 'en'):
            source = '\n\n'.join((ROOT / 'guides' / f'{prefix}{lang}.md').read_text() for prefix in ('', 'internal.'))
            source = re.sub(r'^\[.+?\]\(\.\./examples\.md#(\w+)\)$', lambda match: examples[match[1]], source, flags=re.M)
        else:
            source, labels[lang] = localized(lang, examples)
        source += '\n\n' + '\n\n'.join(f(lang) for f in (commands, defaults, repository))
        ui = dict(zip(LABELS, labels[lang], strict=True))
        by_slug = parse(source)
        if lang == 'en':
            english = by_slug.copy()
            if set(english) != set(sum(GROUPS, ())):
                raise ValueError(set(english) ^ set(sum(GROUPS, ())))
        if by_slug.keys() != english.keys():
            raise ValueError(f'Page mismatch: {lang}')
        for slug, page in by_slug.items():
            if [s['id'] for s in page['sections']] != [s['id'] for s in english[slug]['sections']]:
                raise ValueError(f'Section mismatch: {lang}/{slug}')
        if lang == 'en':
            by_slug.update(ref)
        pages = [by_slug[key] for key in (*sum(GROUPS, ()), 'reference') if key in by_slug]
        folder = out / lang
        folder.mkdir()
        index = []
        for i, page in enumerate(pages):
            for section in page['sections']:
                href = page['url'] + ('#' + section['id'] if section['id'] else '')
                index.append([page['title'], section['title'], section['text'], href])
            html = template.render(lang=lang, langs=LANGS, ui=ui, repo=REPO, page=page,
                                   pages=pages, groups=GROUPS, position=i, by_slug=by_slug)
            (folder / (page['slug'] + '.html' if i else 'index.html')).write_text(html)
        (folder / 'search.json').write_text(json.dumps(index, ensure_ascii=False))
    (out / 'index.html').write_text(env.get_template('index.html').render(langs=LANGS))


if __name__ == '__main__':
    build(Path(sys.argv[1]))
