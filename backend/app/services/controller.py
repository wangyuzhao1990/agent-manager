"""Background reconciler ("platform controller" loop).

Every ``TM_CONTROLLER_INTERVAL_SECONDS`` the loop mirrors Kubernetes Job state
into the database for active tasks and reclaims per-task Secrets once a Job is
terminal.  Run exactly once per deployment (replicas: 1).  With PostgreSQL and
multiple replicas this loop should be leader-elected; documented in the README.
"""

from __future__ import annotations

import asyncio
import logging

from ..config import Settings
from ..db import Database
from ..k8s.jobs import JobManager
from .tasks import cleanup_terminal_secrets, sync_active_tasks

logger = logging.getLogger(__name__)


def sync_once(db: Database, settings: Settings, jobs: JobManager) -> None:
    with db.session() as session:
        synced = sync_active_tasks(session, settings, jobs)
        cleaned = cleanup_terminal_secrets(session, jobs)
    if synced or cleaned:
        logger.info("controller sync: %s task(s) reconciled, %s secret(s) cleaned", synced, cleaned)


async def run_sync_loop(app) -> None:  # noqa: ANN001
    settings: Settings = app.state.settings
    stop: asyncio.Event = app.state.stop_event
    logger.info("controller loop started (interval=%ss)", settings.controller_interval_seconds)
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.controller_interval_seconds)
            break
        except asyncio.TimeoutError:
            pass
        try:
            await asyncio.to_thread(sync_once, app.state.db, settings, app.state.jobs)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop must survive a bad sync
            logger.exception("controller sync iteration failed")
    logger.info("controller loop stopped")
