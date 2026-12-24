"""Android password dialog (BrainUnlock): hidden letters, no stored input, visible problems, plain words.

The dialog runs only in the packaged app; these checks read the Java source. It compiles against the
Android SDK in test_phone_notices_shell.test_the_shell_compiles_against_the_android_sdk.
"""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / 'platforms/android'
UNLOCK = (ANDROID / 'BrainUnlock.java').read_text()
SHELL = (ANDROID / 'HostWebView.java').read_text()


def _method(source, signature):
    start = source.index(signature)
    depth, index = 0, source.index('{', start)
    for end in range(index, len(source)):
        depth += {'{': 1, '}': -1}.get(source[end], 0)
        if depth == 0:
            return source[start : end + 1]
    raise AssertionError(signature)


def _code(source):
    """The source without comments, so a comment that names a call never counts as the call."""
    strings_or_comments = r'("(?:[^"\\\n]|\\.)*")|//[^\n]*|/\*.*?\*/'
    return re.sub(strings_or_comments, lambda match: match.group(1) or '', source, flags=re.S)


def test_password_letters_stay_hidden_and_android_sees_a_password_field():
    field = _code(_method(UNLOCK, 'private static EditText passwordField('))
    kind = field.index('TYPE_TEXT_VARIATION_PASSWORD')
    assert 'TYPE_TEXT_FLAG_NO_SUGGESTIONS' in field
    # setSingleLine() after the password input type swaps the hiding for its own transformation (S21 test).
    assert 'setSingleLine' not in field
    assert field.index('setTransformationMethod(PasswordTransformationMethod.getInstance())') > kind
    # No Android password or PIN field anywhere in the shell calls setSingleLine.
    for source in ANDROID.glob('*.java'):
        code = _code(source.read_text())
        if re.search(r'TYPE_TEXT_VARIATION_(WEB_)?PASSWORD|TYPE_NUMBER_VARIATION_PASSWORD', code):
            assert 'setSingleLine' not in code, source.name


def test_typed_input_is_never_kept_suggested_or_autofilled():
    private = _code(_method(UNLOCK, 'private static void keepPrivate('))
    assert 'setSaveEnabled(false)' in private
    assert 'IMPORTANT_FOR_AUTOFILL_NO)' in private and 'IME_FLAG_NO_PERSONALIZED_LEARNING' in private
    code = _code(UNLOCK)
    # Two text fields: the password fields and the user name, both kept private.
    assert code.count('new EditText(') == 2
    assert 'keepPrivate(field)' in _method(code, 'private static EditText passwordField(')
    assert 'keepPrivate(username)' in _method(code, 'private static void show(')
    # Both password dialogs stay out of screenshots and the recent-apps picture.
    assert code.count('addFlags(WindowManager.LayoutParams.FLAG_SECURE)') == 2


def test_show_password_changes_only_the_drawing():
    toggle = _code(_method(UNLOCK, 'private static CheckBox showPassword('))
    assert '"Passwort anzeigen"' in toggle
    assert 'HideReturnsTransformationMethod.getInstance()' in toggle
    assert 'PasswordTransformationMethod.getInstance()' in toggle
    assert 'setInputType' not in toggle  # the keyboard stays in password mode
    assert 'showPassword(activity, password, repeat)' in UNLOCK and 'showPassword(activity, password)' in UNLOCK


def test_problems_show_in_a_line_under_the_fields_not_over_the_buttons():
    code = _code(UNLOCK)
    # An error bubble lies over the button row and took the taps of „Abbrechen“ (S21 test).
    assert '.setError(' not in code
    line = _method(code, 'private static TextView problemLine(')
    assert 'View.GONE' in line and 'ACCESSIBILITY_LIVE_REGION_POLITE' in line and 'setTextColor' in line
    for dialog in ('private static void show(', 'private static void showJoin('):
        body = _method(code, dialog)
        assert 'problemLine(builder.getContext())' in body and 'fields.addView(problem)' in body, dialog
        assert 'setOrientation(LinearLayout.VERTICAL)' in body, dialog
    assert 'problem(problem, "Gib zuerst oben dein jetziges MyAI-Passwort ein.' in code


def test_plain_words_one_name_for_the_password_and_which_one_is_meant():
    code = _code(UNLOCK)
    texts = re.findall(r'"((?:[^"\\]|\\.)*)"', code)
    shown = ' '.join(texts)
    for word in ('UTF-8', 'Bytes', 'Kontopasswort', 'dieses Geräts', '1024', '4096'):
        assert word not in shown, word
    assert 'Das Passwort braucht mindestens 12 Zeichen.' in texts
    assert 'Das Passwort ist zu lang.' in texts and 'Das Passwort ist zu lang. Nimm ein kürzeres.' in texts
    assert 'Gemeint ist das Passwort, das du beim Einrichten von MyAI gewählt hast.' in texts
    show = _method(code, 'private static void show(')
    # WHICH only without a problem text: that may name another password („… Gib das neue Passwort ein.“).
    assert '"Gib dein MyAI-Passwort ein. " + WHICH' in show
    assert (
        '.setMessage(error == null || error.isEmpty() ? explain : create ? error + "\\n\\n" + explain : error)' in show
    )


def test_cancelling_says_that_myai_closes():
    code = _code(UNLOCK)
    # Without the password the start ends and the app closes; the button says so.
    assert 'CLOSE = "MyAI schließen"' in code
    assert 'setNegativeButton(CLOSE' in _method(code, 'private static void show(')
    assert 'setNegativeButton(CLOSE' in _method(code, 'private static void showChoice(')
    # Only the extra question before „Verbinden“ keeps „Abbrechen“: it closes that question alone.
    assert code.count('"Abbrechen"') == 1
    assert '.setNegativeButton("Abbrechen", null)' in _method(code, 'private static void confirmOtherAccount(')


def test_closing_in_the_dialog_closes_the_app_without_an_error():
    # main.py writes status "cancelled" after „MyAI schließen“; the shell closes instead of
    # reporting that the server could not start.
    assert "state.update(status='cancelled'" in (ANDROID / 'main.py').read_text()
    wait = _code(_method(SHELL, 'private void awaitReady('))
    ended = wait.index('boolean ended = PythonActivity.mPythonThread != null')
    cancelled = wait.index('if (startCancelled())')
    unavailable = wait.index('showUnavailable("Der lokale MyAI-Server konnte nicht starten.')
    assert ended < cancelled < unavailable  # thread state read first: the status is written before it ends
    closing = wait[cancelled:unavailable]
    assert 'activity.finishAndRemoveTask();' in closing and 'showUnavailable' not in closing
    check = _code(_method(SHELL, 'private boolean startCancelled('))
    assert '"status.json"' in check and '"cancelled".equals(' in check and 'return false;' in check
