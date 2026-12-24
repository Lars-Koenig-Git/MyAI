"""Ein eigenes Modul des Beispielpakets; nur über ``from . import rechnen`` erreichbar."""


def dazu(stand, schritt):
    return max(0, stand + schritt)
