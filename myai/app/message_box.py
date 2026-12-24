"""A Windows message box. Only the standard library, so it opens even when a package of MyAI is missing."""


def show(text, *, problem=False):
    import ctypes

    icon = 0x10 if problem else 0x40
    in_front = 0x10000 | 0x40000  # MB_SETFOREGROUND, MB_TOPMOST
    ctypes.windll.user32.MessageBoxW(None, text, 'MyAI', icon | in_front)
