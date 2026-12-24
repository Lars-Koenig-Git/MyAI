"""Refresh the read copies of connected calendars while MyAI is running."""

import asyncio
import logging

from sqlalchemy.exc import SQLAlchemyError

from myai.app.backup_gate import BackupBusy, gate
from myai.calendar_connectors import sync_all_accounts

REFRESH_SECONDS = 60
logger = logging.getLogger(__name__)


async def run_calendar_refresh(stop, owners):
    while not stop.is_set():
        for owner in owners():
            if stop.is_set():
                return
            try:
                with gate.request():
                    await sync_all_accounts(owner, due_only=True)
            except BackupBusy:
                break
            except SQLAlchemyError:
                logger.warning("Verbundene Kalender konnten gerade nicht aktualisiert werden.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=REFRESH_SECONDS)
        except TimeoutError:
            pass
