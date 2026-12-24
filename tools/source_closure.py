"""Static check of an export: what a selected test or tool needs, the export carries too.

A test that imports a helper, loads a tool by path or relies on a conftest.py must not
find the file missing in a fresh copy. The check reads only the selected Python and
JavaScript files of tests/, tools/ and platforms/ (imports and literal paths) and never
runs them. In a copy without Git every file there is selected, so nothing is missing.
"""

import ast
import os
from pathlib import Path
import re
import subprocess
import sys

# Directories whose modules are imported by plain name (a sys.path entry in the tests or tools).
MODULE_DIRS = ('', 'tools', 'tools/android', 'tools/android/corebuild', 'tests', 'tests/android')
# Literal paths are written relative to the repository root or to one of these directories.
PATH_BASES = (
    '',
    'tools/',
    'tools/android/',
    'tools/android/corebuild/',
    'tests/',
    'platforms/android/',
    'docs/voice-notices/',
)
CHECKED = ('tests/', 'tools/', 'platforms/')
_JS_IMPORT = re.compile(r"""(?:from|import\()\s*['"](\.{1,2}/[^'"]+)['"]""")


def repo_files(root):
    """Every file of the checkout: Git's list, or just the source folders in a copy without Git."""
    root = Path(root)
    if (root / '.git').exists():
        listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], check=True, capture_output=True).stdout
        return {name for name in listed.decode('utf-8').split('\0') if name}
    return {
        Path(os.path.join(base, name)).relative_to(root).as_posix()
        for folder in ('tools', 'tests', 'platforms', 'myai', 'licenses', 'docs')
        for base, _, names in os.walk(root / folder)
        for name in names
    } | {path.name for path in root.iterdir() if path.is_file()}


def _strings(tree):
    """Every string constant and every 'a' / 'b' path join of a Python file."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts, current = [], node
            while isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div):
                if not (isinstance(current.right, ast.Constant) and isinstance(current.right.value, str)):
                    break
                parts.append(current.right.value)
                current = current.left
            if parts:
                found.add('/'.join(reversed(parts)))
    return found


def _python_needs(text, available, folders):
    needs = set()
    tree = ast.parse(text)
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module, *(f'{node.module}.{alias.name}' for alias in node.names)]  # a name may be a submodule
        for name in names:
            if name.split('.')[0] in sys.stdlib_module_names:
                continue
            path = name.replace('.', '/')
            for base in MODULE_DIRS:
                for candidate in (f'{base}/{path}.py'.lstrip('/'), f'{base}/{path}/__init__.py'.lstrip('/')):
                    if candidate in available:
                        needs.add(candidate)
    for text_path in _strings(tree):
        text_path = text_path.strip('/')
        if not text_path or ' ' in text_path or '\n' in text_path or len(text_path) > 150 or text_path[0] == '.':
            continue
        if '/' not in text_path and '.' not in text_path:
            continue
        for base in PATH_BASES:
            if base + text_path in available:
                needs.add(base + text_path)
            elif base + text_path in folders and text_path.count('/'):
                needs.add(base + text_path + '/')  # a whole folder the code reads from
    return needs


def _javascript_needs(name, text, available):
    needs = set()
    for relative in _JS_IMPORT.findall(text):
        resolved = os.path.normpath(os.path.join(os.path.dirname(name), relative)).replace(os.sep, '/')
        if resolved in available:
            needs.add(resolved)
    return needs


def missing(root, files, generated=()):
    """['<file> braucht <file>', …] for selected files that need a repository file the export lacks.

    files maps repository paths to export paths; a mapped source counts as carried, and so does
    everything the exporter writes itself (generated: the file listing, the screenshots).
    """
    root = Path(root)
    carried = set(files) | set(files.values()) | set(generated)
    available = repo_files(root)
    folders = {parent.as_posix() for name in available for parent in Path(name).parents if parent.parts}
    gaps = set()
    for source, target in files.items():
        if not target.startswith(CHECKED):
            continue
        if target.endswith('.py'):
            needs = _python_needs((root / source).read_text(encoding='utf-8'), available, folders)
        elif target.endswith(('.mjs', '.js')):
            needs = _javascript_needs(target, (root / source).read_text(encoding='utf-8'), available)
        else:
            continue
        if target.startswith('tests/') and Path(target).name.startswith('test_'):  # pytest loads each conftest.py above
            conftests = (f'{folder.as_posix()}/conftest.py' for folder in Path(target).parents if folder.parts)
            needs.update(name for name in conftests if name in available)
        for need in needs - carried - {target}:
            if need in available or not any(name.startswith(need) for name in carried):
                gaps.add(f'{target} braucht {need}')
    return sorted(gaps)
