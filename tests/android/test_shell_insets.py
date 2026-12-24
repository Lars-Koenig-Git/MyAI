"""Handy-Layout (S21, 3.12.): the Android shell keeps MyAI between the system bars and above the keyboard."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHELL = (ROOT / 'platforms/android/HostWebView.java').read_text()


def _method(signature):
    start = SHELL.index(signature)
    depth, index = 0, SHELL.index('{', start)
    for end in range(index, len(SHELL)):
        depth += {'{': 1, '}': -1}.get(SHELL[end], 0)
        if depth == 0:
            return SHELL[start : end + 1]
    raise AssertionError(signature)


def test_the_page_sits_between_the_bars_and_above_the_keyboard():
    fit = _method('private void fitBetweenBars()')
    # Android 15 draws apps under the bars; the shell pads the content itself from Android 11 on.
    assert 'Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return' in fit
    assert 'setDecorFitsSystemWindows(false)' in fit and 'SOFT_INPUT_ADJUST_RESIZE' in fit
    assert 'WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout()' in fit
    assert 'WindowInsets.Type.ime()' in fit and 'Math.max(bars.bottom, keyboard)' in fit
    # Consumed: the WebView then reports no safe area, so the page never pads the bar twice.
    assert 'return WindowInsets.CONSUMED;' in fit
    assert 'fitBetweenBars();' in _method('HostWebView(Activity activity, Bundle previous)')


def test_the_strips_take_the_page_colour_only_from_a_checked_value():
    colour = _method('private void barColour()')
    assert "meta[name=\\\"theme-color\\\"]" in colour and 'currentPageAllowed()' in colour
    assert 'result.matches("\\"#[0-9a-fA-F]{6}\\"")' in colour  # nothing else from the page is used
    assert '!resumed' in colour and 'handler.postDelayed(barTick, 2000)' in colour
    assert 'handler.removeCallbacks(barTick)' in _method('void onPause()')
    assert 'barColour();' in _method('void onResume()')
