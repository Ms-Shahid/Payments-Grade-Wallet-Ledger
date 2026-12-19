"""
APScheduler worker process.

Runs as the 'worker' service in Docker Compose.
Registers all cron jobs and starts the blocking scheduler.
"""

import logging

from apscheduler.schedulers.blocking import BlockingScheduler

from app.jobs.reconciliation_job import reconciliation_job

logging.basicConfig(level="INFO")
logger = logging.getLogger(__name__)

scheduler = BlockingScheduler()

# Nightly reconciliation — 02:00 UTC
scheduler.add_job(
    reconciliation_job,
    trigger="cron",
    hour=2,
    minute=0,
    timezone="UTC",
    id="reconciliation_job",
    replace_existing=True,
)

if __name__ == "__main__":
    logger.info("Starting APScheduler worker")
    scheduler.start()
