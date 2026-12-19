"""
APScheduler job: nightly reconciliation.

Creates a fresh database connection (inside run_reconciliation), calls
run_reconciliation, logs the result.  Errors are caught and logged so the
scheduler does not crash on a single failed run.
"""

import logging

from app.services.reconciliation import run_reconciliation

logger = logging.getLogger(__name__)


def reconciliation_job() -> None:
    """Entry point called by APScheduler at 02:00 UTC daily."""
    logger.info("Starting nightly reconciliation job")
    try:
        result = run_reconciliation()
        logger.info(
            "Reconciliation finished — status=%s run_id=%s total_issues=%d",
            result["status"],
            result["run_id"],
            result["total_issues"],
        )
    except Exception:
        logger.exception("Reconciliation job raised an unhandled exception")
