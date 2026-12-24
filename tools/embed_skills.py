"""Compile bundled resources to static Hydro strings. No runtime files."""
import ast
import json
from pathlib import Path
import re
import sys


def plugin_api():
    # Inspect the exact Python wrappers supplied to Chai without executing them.
    src = Path('src/plugins.hydro').read_text()
    natives = set(re.findall(r'_reg_plug_nat\(vm, "(_plug_\w+)"', src))
    prelude = src.split('function _prelude_src(', 1)[1].split('\nend', 1)[0]
    strings = re.findall(r'buf_push_cstr\(out, ("(?:[^"\\]|\\.)*")', prelude)
    tree = ast.parse(''.join(map(json.loads, strings)))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    lines = []

    def emit(name, fn):
        calls = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id.startswith('_plug_')}
        if not calls or not calls <= natives:
            raise ValueError(f'Check Chai bindings for {name}: {calls - natives}')
        if fn.args.args and fn.args.args[0].arg == 'self':
            fn.args.args.pop(0)
        args = ast.unparse(fn.args)
        lines.append(f'{name}({args})')

    prefixes = {'_AbraAPI': 'abra.', '_AbraUI': 'abra.ui.', '_AbraStore': 'abra.store.'}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in prefixes:
            for fn in node.body:
                if isinstance(fn, ast.FunctionDef) and not fn.name.startswith('_'):
                    emit(prefixes[node.name] + fn.name, fn)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
            name = ast.unparse(node.targets[0])
            if name.startswith('abra.'):
                emit(name, functions[node.value.id])
    if not lines:
        raise ValueError('No Chai API found')
    return '\n'.join(lines)


def literal(s):
    return json.dumps(s, ensure_ascii=False)


def build():
    entries, pages = [], {}
    for path in sorted(Path('skills').glob('*/SKILL.md')):
        _, meta, body = path.read_text(encoding='utf-8').split('---\n', 2)
        fields = dict(line.split(': ', 1) for line in meta.splitlines())
        name = fields['name']
        if name != path.parent.name or not re.fullmatch('[a-z0-9-]+', name):
            raise ValueError(f'Invalid bundled skill name: {name}')
        key = 'skill:' + name
        entries.append((key, fields['description']))
        pages[key] = body.strip()
        for ref in sorted((path.parent / 'references').glob('*.md')):
            text = ref.read_text(encoding='utf-8').strip()
            if '{{plugin_api}}' in text:
                text = text.replace('{{plugin_api}}', plugin_api())
            pages[f'{key}/{ref.stem}'] = text

    yield 'module_version 1, 0, 0\nimport "buf.hydro" as buf\nregion text'
    allonsy = Path('plugins/allonsy/plugin.py').read_text(encoding='utf-8')
    yield f'export function allonsy(): *const u8\n\treturn {literal(allonsy)}\nend'
    updater = Path('install.sh').read_text(encoding='utf-8')
    yield f'export function updater(): *const u8\n\treturn {literal(updater)}\nend'
    yield 'export function entry(i: usize): (*const u8, *const u8)'
    for i, (key, desc) in enumerate(entries):
        yield f'\tif i == {i} then return {literal(key)}, {literal(desc)} end'
    yield '\treturn 0 as *const u8, 0 as *const u8\nend'
    yield 'export function lookup(path: *const u8, n: usize): (*const u8, usize)'
    for key, text in pages.items():
        yield f'\tif buf.bytes_eq(path, n, {literal(key)}, {len(key.encode())}) then return {literal(text)}, {len(text.encode())} end'
    yield '\treturn 0 as *const u8, 0\nend\nend\n'


if __name__ == '__main__':
    Path(sys.argv[1]).write_text('\n'.join(build()), encoding='utf-8')
