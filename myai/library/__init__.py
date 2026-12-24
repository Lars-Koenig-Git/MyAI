"""Ablage: where MyAI keeps the person's files, and how they are found without MyAI.

Two places: the MyAI-Ordner (a folder on this PC the person chose, real files under real names, laid out like
MyAI shows them: ``Projekte/Café/kasse.csv``, ``Chats/2026-12/rechnung.pdf``) and „Nur in MyAI“ (MyAI's own
store in the data folder, protected in a protected profile; also the Eingang and the Papierkorb). The database,
keys and prepared data always stay in the data folder, which cannot be chosen.

- ``place``: the place in use (``ablage.json`` beside the profile), its mark, suggestions and checks.
- ``folders``: the folder rules and the chooser, shared with the photo search.
- ``names``: real names, „(2)“ for a taken one, the wished paths.
- ``store``: the interface every file store hangs into (``register_kind``, ``file``, ``locate``, ``withdraw``,
  ``forget``; states ``da``, ``fehlt``, ``geändert``, ``wartet``) and the table ``library_files``.
- ``uploads``: chat attachments and project files.
- ``move``: „Ort ändern …“ and „Alle Dateien als Ordner speichern …“.
- ``show``: „Im Ordner zeigen“ with the system's fixed file manager.
- ``routes``: ``/api/library/…``.
"""
