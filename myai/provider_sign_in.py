"""Whether „Mit Google anmelden“ and „Mit Microsoft anmelden“ are offered on this device.

The one place that decides. The pages only ask (`offered` in the readiness lists) and show no button that would fail.

MyAI's own registration at Google and Microsoft counts only once they have approved it; until then their sign-in
refuses people outside the test accounts. A device with its own registration (file or environment variables, as on
the author's PC) is offered the sign-in at once. Accounts that are already connected stay connected: this decides
only about starting a new sign-in.
"""

import os

PENDING = 'pending'


def approved(connection: str, provider: str) -> bool:
    """False while the registration the build shipped has not been approved (connection: MAIL or CALENDAR)."""
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return os.environ.get(f'MYAI_ANDROID_REGISTRATION_{provider.upper()}') != PENDING
    return os.environ.get(f'{provider.upper()}_{connection}_OAUTH_PENDING') != '1'


def offered(connection: str, provider: str, configured: bool) -> bool:
    return configured and approved(connection, provider)
