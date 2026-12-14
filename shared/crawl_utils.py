"""Run a crawler until it is done or its time is up (CRAWL_RUNTIME in shared/config.py)."""
import asyncio


async def run_with_time_limit(crawl, seconds: float, log) -> None:
    """Every job is written to disk as soon as it is scraped, so stopping loses at most
    the one being scraped. Open browsers are closed by nodriver when the script exits."""
    task = asyncio.ensure_future(crawl)
    done, _ = await asyncio.wait({task}, timeout=seconds)
    if done:
        task.result()  # raises the crawler's own error, if any
        return

    # shared/run_report.py looks for this line
    log.info(f"Script finished: reached the time limit of {seconds / 60:g} minutes")
    for _ in range(10):  # "except:" in nodriver can swallow a cancellation, so ask again
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=1)
        if done:
            if not task.cancelled() and task.exception():
                log.warning(f"Error while stopping: {task.exception()}")
            return
    log.warning("The crawler did not react, exiting anyway")
