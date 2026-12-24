"""Local password entry for the desktop starter."""

import gc
import os

from myai.app.backup_crypto import _password_bytes
from myai.app.profile_signin import new_account

WELCOME_TITLE = 'Willkommen bei MyAI'
NEW_ACCOUNT = 'Neu bei MyAI: Konto anlegen'
EXISTING_ACCOUNT = 'Ich nutze MyAI schon auf einem anderen Gerät: Anmelden'
OTHER_ACCOUNT = 'Anderes Konto …'
STAY_SIGNED_IN = 'Auf diesem PC angemeldet bleiben'


class DesktopDialogUnavailable(RuntimeError):
    pass


def _toolkit():
    try:
        import tkinter as tk
        from tkinter import messagebox, simpledialog, ttk
    except ImportError as exc:
        raise DesktopDialogUnavailable('Die grafische Passworteingabe ist nicht eingerichtet.') from exc
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise DesktopDialogUnavailable('Die grafische Passworteingabe kann hier nicht geöffnet werden.') from exc
    root.withdraw()
    return tk, messagebox, simpledialog, ttk, root


def _in_front(window, field=None):
    """Windows opens the first window of a start without a terminal behind the others."""
    if os.name == 'nt':
        window.attributes('-topmost', True)
        window.after(300, lambda: window.attributes('-topmost', False))
        window.after(50, (field or window).focus_force)


def _stay_box(tk, ttk, frame, stay):
    """The tick „Auf diesem PC angemeldet bleiben“, where this computer can keep the password (stay not None)."""
    if stay is None:
        return None
    ticked = tk.BooleanVar(frame, stay.wanted)
    ttk.Checkbutton(frame, text=STAY_SIGNED_IN, variable=ticked).pack(anchor='w', pady=(0, 8))
    return ticked


def _choose_start():
    """U7: the first start offers a new account or the account from another device."""
    _, _, simpledialog, ttk, root = _toolkit()

    class ChoiceDialog(simpledialog.Dialog):
        def body(self, frame):
            ttk.Label(frame, text='Wie möchtest du starten?').pack(anchor='w', pady=(0, 8))
            for text, value in ((NEW_ACCOUNT, 'new'), (EXISTING_ACCOUNT, 'join')):
                ttk.Button(frame, text=text, command=lambda value=value: self._pick(value)).pack(fill='x', pady=3)
            _in_front(self)
            return None

        def _pick(self, value):
            self.result = value
            self.destroy()

        def buttonbox(self):
            buttons = ttk.Frame(self)
            ttk.Button(buttons, text='Abbrechen', command=self.cancel).pack(padx=5)
            buttons.pack(padx=10, pady=(0, 10))
            self.bind('<Escape>', self.cancel)

    try:
        return ChoiceDialog(root, title=WELCOME_TITLE).result
    finally:
        root.destroy()


_notice = None


def notice(text):
    """U7: a small window while MyAI searches or waits for „Zulassen“; None closes it."""
    global _notice
    if _notice is not None:
        try:
            _notice.destroy()
        except Exception:  # noqa: BLE001 - an already closed Tk window
            pass
        _notice = None
        gc.collect()  # Tk objects must go in this thread, never later in another one.
    if text is None:
        return
    try:
        _, _, _, ttk, root = _toolkit()
    except DesktopDialogUnavailable:
        return
    root.deiconify()
    root.title('MyAI')
    ttk.Label(root, text=text, wraplength=360, justify='left', padding=16).pack()
    _in_front(root)
    root.update()
    _notice = root


def notice_shown():
    return _notice is not None


def refresh_notice(text=None):
    """Keeps the small window alive while MyAI is busy; one the person closed stays closed.

    A new text goes into the same window: a new one would take the focus from a password being typed.
    """
    global _notice
    if _notice is not None:
        try:
            if text is not None:
                _notice.winfo_children()[0].configure(text=text)
            _notice.update()
        except Exception:  # noqa: BLE001 - closed by the person
            _notice = None


def ask_join(device, message, *, stay=None):
    """U7: the account password for the found device; '' searches again, None goes back."""
    notice(None)
    tk, _, simpledialog, ttk, root = _toolkit()

    class JoinDialog(simpledialog.Dialog):
        def body(self, frame):
            self.password = None
            if device:
                text = f'MyAI auf „{device}“ gefunden. Gib dein MyAI-Passwort ein, dasselbe wie dort.'
                ttk.Label(frame, text=text, wraplength=360, justify='left').pack(anchor='w', pady=(0, 6))
            if message:
                ttk.Label(frame, text=message, wraplength=360, justify='left').pack(anchor='w', pady=(0, 6))
            if device:
                ttk.Label(frame, text='MyAI-Passwort').pack(anchor='w')
                self.password = ttk.Entry(frame, show='•', width=35, exportselection=False)
                self.password.pack(fill='x', pady=(2, 8))
                self.ticked = _stay_box(tk, ttk, frame, stay)
            _in_front(self, self.password)
            return self.password

        def buttonbox(self):
            buttons = ttk.Frame(self)
            if device:
                ttk.Button(buttons, text='Anmelden', command=self.ok).pack(side='left', padx=5)
            ttk.Button(buttons, text='Noch einmal suchen', command=self._again).pack(side='left', padx=5)
            ttk.Button(buttons, text='Zurück', command=self.cancel).pack(side='left', padx=5)
            buttons.pack(padx=10, pady=(0, 10))
            self.bind('<Return>', self.ok if device else self._again)
            self.bind('<Escape>', self.cancel)

        def _again(self, _event=None):
            self.result = ''
            self.destroy()

        def validate(self):
            value = self.password.get() if self.password is not None else ''
            if not value:
                return False
            if stay is not None:
                stay.wanted = self.ticked.get()
            self.result = value
            return True

    try:
        return JoinDialog(root, title='Bei deinem Konto anmelden').result
    finally:
        root.destroy()


def ask_password(*, create, account=False, message=None, other_account=True, stay=None):
    from myai.app.account_join_start import JoinRequest

    notice(None)
    if account:
        choice = _choose_start()
        if choice is None:
            return None
        if choice == 'join':
            return JoinRequest()
    tk, messagebox, simpledialog, ttk, root = _toolkit()
    if account:
        title = 'MyAI-Konto erstellen'
    else:
        title = 'MyAI-Passwort einrichten' if create else 'Bei MyAI anmelden'

    class PasswordDialog(simpledialog.Dialog):
        def body(self, frame):
            if message:
                ttk.Label(frame, text=message, wraplength=360, justify='left').pack(anchor='w', pady=(0, 8))
            if account:
                ttk.Label(frame, text='MyAI-Benutzername').pack(anchor='w')
                self.username = ttk.Entry(frame, width=35, exportselection=False)
                self.username.pack(fill='x', pady=(2, 8))
            ttk.Label(frame, text='MyAI-Passwort').pack(anchor='w')
            self.password = ttk.Entry(frame, show='•', width=35, exportselection=False)
            self.password.pack(fill='x', pady=(2, 8))
            if create:
                ttk.Label(frame, text='Passwort wiederholen').pack(anchor='w')
                self.confirmation = ttk.Entry(frame, show='•', width=35, exportselection=False)
                self.confirmation.pack(fill='x', pady=(2, 8))
            self.ticked = _stay_box(tk, ttk, frame, stay)
            first = self.username if account else self.password
            _in_front(self, first)
            return first

        def buttonbox(self):
            buttons = ttk.Frame(self)
            label = 'Einrichten' if account or create else 'Anmelden'
            ttk.Button(buttons, text=label, command=self.ok).pack(side='left', padx=5)
            ttk.Button(buttons, text='Abbrechen', command=self.cancel).pack(side='left', padx=5)
            if not (account or create) and other_account:
                # U7: this device had its own account; it can join the person's account instead.
                ttk.Button(buttons, text=OTHER_ACCOUNT, command=self._other).pack(side='left', padx=5)
            buttons.pack(padx=10, pady=(0, 10))
            self.bind('<Return>', self.ok)
            self.bind('<Escape>', self.cancel)

        def _other(self):
            current = self.password.get()
            if not current:
                messagebox.showinfo(
                    'Mit deinem Konto verbinden',
                    'Gib zuerst oben dein jetziges MyAI-Passwort ein. Ohne es wird nichts ersetzt.',
                    parent=self,
                )
                return
            if messagebox.askokcancel(
                'Mit deinem Konto verbinden',
                'Dieses Gerät mit deinem Konto verbinden: die Daten hier werden ersetzt. '
                'MyAI legt sie beiseite und löscht sie nicht. '
                'Du meldest dich danach mit dem Passwort deines Kontos an.',
                icon='warning',
                parent=self,
            ):
                self.result = JoinRequest(replace=True, current=current)
                self.destroy()

        def validate(self):
            value = self.password.get()
            try:
                if create and value != self.confirmation.get():
                    raise ValueError('Die MyAI-Passwörter stimmen nicht überein.')
                self.result = new_account(self.username.get(), value) if account else _password_bytes(value)
            except ValueError as exc:
                messagebox.showerror(title, str(exc), parent=self)
                return False
            if stay is not None:
                stay.wanted = self.ticked.get()
            return True

    try:
        return PasswordDialog(root, title=title).result
    finally:
        root.destroy()
