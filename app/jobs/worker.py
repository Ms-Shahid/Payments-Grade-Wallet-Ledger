from apscheduler.schedulers.blocking import BlockingScheduler

scheduler = BlockingScheduler()


if __name__ == "__main__":
    scheduler.start()
