"""U7: hold the Android Wi-Fi multicast lock only while joining is open, so broadcasts reach the app."""

import logging
import os


def hold(on):
    if os.environ.get('MYAI_RUNTIME') != 'android':
        return
    try:
        from jnius import autoclass

        activity = autoclass('org.kivy.android.PythonActivity').mActivity
        autoclass('org.kivy.android.BrainUnlock').multicast(activity, bool(on))
    except Exception as exc:  # noqa: BLE001 - finding still works on many networks without the lock
        logging.getLogger(__name__).warning('Multicast lock unavailable (%s)', type(exc).__name__)
