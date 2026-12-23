from pathlib import Path


LAYOUT = {
    'start': [('linux', 'linux'), ('windows', 'windows'), ('first', 'launch'), ('update', 'source')],
    'models': [('connect', ''), ('routes', ''), ('tune', '')],
    'terminal': [('input', ''), ('history', ''), ('look', '')],
    'access': [('review', ''), ('sandbox', ''), ('extensions', '')],
    'files': [('word', ''), ('pdf', ''), ('slides', '')],
    'agents': [('mentor', ''), ('workflow', '')],
    'run': [('prompt', 'run'), ('output', '')],
    'api': [('serve', 'server health'), ('request', 'request'), ('auth', '')],
    'telegram': [('bridge', ''), ('standalone', 'telegram'), ('attachments', '')],
    'faq': [('path', ''), ('account', ''), ('profile', 'profile')],
    'architecture': [('entry', ''), ('layers', ''), ('ports', ''), ('boundaries', '')],
    'engine': [('prepare', ''), ('iteration', ''), ('states', ''), ('events', '')],
    'providers': [('prompt', ''), ('gateway', ''), ('routing', ''), ('network', '')],
    'execution': [('catalog', ''), ('arguments', ''), ('policy', ''), ('operations', ''), ('background', '')],
    'storage': [('paths', ''), ('db', ''), ('history', ''), ('recovery', '')],
    'interfaces': [('terminal', 'theme'), ('bot', ''), ('protocol', ''), ('sse', 'stream')],
    'development': [('tool', ''), ('frontend', ''), ('integrations', ''), ('office', ''), ('checks', 'checks')],
    'sdk': [('first', 'workflow'), ('phases', ''), ('verdict', '')],
}


def localized(code, examples):
    lines = (Path(__file__).parent / 'guides' / f'{code}.guide').read_text().strip().splitlines()
    prompt, review = lines.pop(0).split('|')
    labels = lines.pop(0).split('|')
    snippets = dict(examples, run=f'```sh\nnecli run --workdir . --timeout 120 "{prompt}"\ngit diff --cached | necli run --json "{review}"\n```',
                    request=f'''```sh
curl -sS http://127.0.0.1:8080/run \\
  -H 'Content-Type: application/json' \\
  -d '{{"prompt":"{prompt}"}}'
```''')
    result = []
    for (slug, sections), line in zip(LAYOUT.items(), lines, strict=True):
        title, lead, *parts = line.split('|')
        result.append(f'# {slug} | {title}\n\n{lead}')
        for (anchor, blocks), part in zip(sections, parts, strict=True):
            heading, body = part.split(': ', 1)
            result.append(f'## {anchor} | {heading}\n\n{body}')
            result.extend(snippets[name] for name in blocks.split())
            if anchor == 'first' and slug == 'start':
                result.append(f'> {prompt}')
    return '\n\n'.join(result), labels
