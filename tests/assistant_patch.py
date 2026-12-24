"""Replace a name of myai.assistant in a test, wherever the assistant code looks it up.

myai.assistant is split into topic modules (myai.assistant_*). Each of them holds its own reference to shared
names such as SessionLocal or _owner_preferences, and other modules read those names from myai.assistant at
run time. A test that replaces such a name replaces it in all of them, as it did when they were one module.
"""

import importlib

MODULES = (
    'myai.assistant',
    'myai.assistant_base',
    'myai.assistant_turn_texts',
    'myai.assistant_providers',
    'myai.assistant_model_context',
    'myai.assistant_persona',
    'myai.assistant_sessions',
    'myai.assistant_chat_run',
    'myai.assistant_special_turns',
    'myai.assistant_turn_prepare',
    'myai.assistant_chat_routes',
)


def patch_assistant(monkeypatch, name, value):
    for module_name in MODULES:
        module = importlib.import_module(module_name)
        if module_name == 'myai.assistant' or hasattr(module, name):
            monkeypatch.setattr(module, name, value)
