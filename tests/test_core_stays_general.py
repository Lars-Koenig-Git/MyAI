"""Der Kern (``myai/``) hält nur allgemeine Technik; was eine Erweiterung allein braucht, liegt in ihrem Paket. Jedes
Modul des Kerns wird darum vom Kern selbst geladen, und jedes Feld des Vertrags zeigt MyAI an einem eigenen Beispiel."""

import ast
from dataclasses import fields
from pathlib import Path

from myai import package_runs
from myai.app.packages import contract

ROOT = Path(__file__).resolve().parents[1]
# Gestartet als eigenes Programm oder über ihren Namen geladen, nicht über ``import``.
STARTED = {
    'myai.api.contacts',
    'myai.api.memory',
    'myai.api.note',
    'myai.app.background_once',
    'myai.app.brain_migration',
    'myai.app.launcher',
    'myai.app.piper_worker',
    'myai.app.shared_search_service',
    'myai.app.whisper_windows_worker',
    'myai.engine.tools',
    'myai.services',
    'myai.services.memory',
    'myai.terminal_child',
}


def _modules():
    found = {}
    for path in (ROOT / 'myai').rglob('*.py'):
        parts = list(path.relative_to(ROOT).with_suffix('').parts)
        found['.'.join(parts[:-1] if parts[-1] == '__init__' else parts)] = path
    return found


def _imports(name, path):
    package = name.split('.') if path.name == '__init__.py' else name.split('.')[:-1]
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        found = []
        if isinstance(node, ast.Import):
            found = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            base += node.module.split('.') if node.module else []
            found = ['.'.join(base), *('.'.join([*base, alias.name]) for alias in node.names)]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith('myai.'):
            found = [node.value.split(':')[0]]
        yield from (other for other in found if other != name)


def test_every_module_of_the_core_is_used_by_the_core():
    modules = _modules()
    used = {other for name, path in modules.items() for other in _imports(name, path)}
    assert sorted(set(modules) - used - STARTED) == []


def test_every_field_of_the_contract_has_an_example_of_myai():
    examples = '\n'.join(
        path.read_text(encoding='utf-8') for path in (ROOT / 'tests').rglob('*.py') if path != Path(__file__).resolve()
    )
    names = set(contract._REQUIRED | contract._OPTIONAL) | {'service'}
    for kind in (package_runs.Step, package_runs.Spec, package_runs.Schedule):
        names |= {field.name for field in fields(kind)}
    assert sorted(name for name in names if f"'{name}'" not in examples and f'{name}=' not in examples) == []
