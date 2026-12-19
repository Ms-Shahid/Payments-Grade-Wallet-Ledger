"""
APScheduler worker process.

Runs as the 'worker' service in Docker Compose.
Registers all cron jobs and starts the blocking scheduler.
"""

import logging

from apscheduler.schedulers.blocking import BlockingScheduler

from app.jobs.reconciliation_job import reconciliation_job
from app.jobs.fraud_analysis_job import fraud_analysis_job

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

# Nightly fraud analysis — 03:00 UTC
scheduler.add_job(
    fraud_analysis_job,
    trigger="cron",
    hour=3,
    minute=0,
    timezone="UTC",
    id="fraud_analysis_job",
    replace_existing=True,
)

if __name__ == "__main__":
    logger.info("Starting APScheduler worker")
    scheduler.start()
