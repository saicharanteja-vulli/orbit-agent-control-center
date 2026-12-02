"""Bounded snapshots, static symbol retrieval and exact replacement proposals."""
import ast
import difflib
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path, PurePosixPath


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def content_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def safe_path(value):
    if not isinstance(value, str) or len(value) > 180 or not re.fullmatch(r'[A-Za-z0-9_./-]+', value):
        raise ValueError('Invalid source path')
    parts = value.split('/')
    if any(p in {'', '.', '..', 'data', 'venv', 'node_modules', '__pycache__'} or p.startswith('.') for p in parts):
        raise ValueError('Hidden, runtime, private-data and traversal paths are excluded')
    if PurePosixPath(value).suffix != '.py':
        raise ValueError('This workflow accepts Python source only')
    return value


def validate_snapshot(files):
    if not isinstance(files, list) or not 1 <= len(files) <= 80:
        raise ValueError('Select 1–80 Python files')
    seen = set()
    total = 0
    for f in files:
        if not isinstance(f, dict) or set(f) != {'path', 'content'}:
            raise ValueError('Source needs exactly path and content')
        path = safe_path(f['path'])
        if path in seen or not isinstance(f['content'], str):
            raise ValueError('Duplicate path or non-text source')
        seen.add(path)
        size = len(f['content'].encode())
        if size > 150000 or '\x00' in f['content']:
            raise ValueError('Source exceeds 150 KB or contains NUL')
        total += size
    if total > 2000000:
        raise ValueError('Snapshot exceeds 2 MB')
    return sorted(files, key=lambda f: f['path'])


def snapshot(root, paths):
    root = Path(root).resolve(strict=True)
    files = []
    for name in paths:
        safe_path(name)
        current = root
        for part in name.split('/'):
            current = current / part
            if current.is_symlink():
                raise ValueError('Symlinks are excluded')
        if not current.is_file() or current.stat().st_size > 150000:
            raise ValueError('Missing or oversized source file')
        files.append({'path': name, 'content': current.read_bytes().decode('utf-8')})
    return validate_snapshot(files)


def tokens(text):
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
    return re.findall(r'[a-z0-9]+', text.lower())


def retrieve(files, issue, limit=6, budget=24000):
    """BM25 over AST symbol excerpts; imports exposed, never executed/resolved."""
    chunks = []
    for f in files:
        lines = f['content'].splitlines()
        try:
            tree = ast.parse(f['content'])
        except (SyntaxError, RecursionError):
            tree = None
        imports = sorted({n.names[0].name if isinstance(n, ast.Import) else n.module or ''
                          for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))}) if tree else []
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))] if tree else []
        spans = [(min([n.lineno] + [d.lineno for d in n.decorator_list]), n.end_lineno, n.name) for n in nodes]
        if not spans:
            spans = [(1, len(lines), '<module>')]
        for start, end, symbol in spans:
            excerpt = '\n'.join(lines[start - 1:end])[:6000]
            chunks.append({'path': f['path'], 'symbol': symbol, 'start': start, 'end': end,
                           'imports': imports, 'text': excerpt,
                           'excerpt_truncated': len('\n'.join(lines[start - 1:end])) > 6000})
    documents = [Counter(tokens(c['path'] + ' ' + c['symbol'] + ' ' + c['text'])) for c in chunks]
    avg = sum(sum(d.values()) for d in documents) / max(len(documents), 1)
    query = set(tokens(issue))
    for c, d in zip(chunks, documents):
        score = 0.0
        for word in query:
            df = sum(word in other for other in documents)
            tf = d[word]
            if tf:
                score += math.log(1 + (len(documents) - df + .5) / (df + .5)) * tf * 2.2 / (tf + 1.2 * (.25 + .75 * sum(d.values()) / max(avg, 1)))
        c['score'] = round(score, 5)
    selected = []
    used = 0
    for c in sorted(chunks, key=lambda c: (-c['score'], c['path'], c['start'])):
        size = len(canonical(c))
        if used + size > budget:
            continue
        selected.append(c)
        used += size
        if len(selected) >= limit:
            break
    return selected


def apply_proposal(files, proposal, allowed):
    if not isinstance(proposal, dict) or set(proposal) != {'rationale', 'changes'}:
        raise ValueError('Proposal needs rationale and changes only')
    if not isinstance(proposal['rationale'], str) or not 1 <= len(proposal['rationale']) <= 3000:
        raise ValueError('Invalid rationale')
    changes = proposal['changes']
    if not isinstance(changes, list) or not 1 <= len(changes) <= 8:
        raise ValueError('Provide 1–8 replacements')
    before = {f['path']: f['content'] for f in files}
    after = dict(before)
    seen = set()
    patches = []
    for change in changes:
        if not isinstance(change, dict) or set(change) != {'path', 'before_sha256', 'content'}:
            raise ValueError('Invalid replacement fields')
        path = safe_path(change['path'])
        if path in seen or path not in before or path not in allowed:
            raise ValueError('Duplicate, unknown or non-retrieved edit target')
        if path.split('/')[0] == 'tests' or Path(path).name.startswith('test_'):
            raise ValueError('Evaluation tests cannot be rewritten by the model')
        seen.add(path)
        content = change['content']
        if change['before_sha256'] != content_hash(before[path]):
            raise ValueError('Stale source hash')
        if not isinstance(content, str) or content == before[path] or not content.endswith('\n') or '\r' in content:
            raise ValueError('Replacement must change source and use LF with a final newline')
        if not before[path].endswith('\n') or '\r' in before[path]:
            raise ValueError('Baseline must use LF with a final newline')
        if len(content.encode()) > 150000:
            raise ValueError('Replacement too large')
        ast.parse(content)  # Syntax validation only; never imports submitted source.
        after[path] = content
        patches.append(''.join(difflib.unified_diff(before[path].splitlines(True), content.splitlines(True), fromfile='a/' + path, tofile='b/' + path)))
    candidate = validate_snapshot([{'path': k, 'content': v} for k, v in after.items()])
    patch = '\n'.join(patches)
    if len(patch.encode()) > 24000:
        raise ValueError('Patch exceeds the review budget (24 KB)')
    return candidate, patch
