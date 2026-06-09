import nodriver as uc
import asyncio
import json
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # go back 2 steps from the current file dir, hence go to the project root dir
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log
from dotenv import load_dotenv
load_dotenv()
from urllib.parse import urlparse, urlunparse
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
from zoneinfo import ZoneInfo
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
import numpy as np
import time
script_start_time = time.time()
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")

log = setup_crawler_log("facebook")

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/facebook/date={today}"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"data_{timestamp}.jsonl")

async def normalize_job_url(url: str) -> str:
    p = urlparse(url)
    return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))

async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)


async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)

# wait for clouflare verification to pass and do nothing else since nodriver looks like a real human
async def wait_for_cloudflare(tab, timeout=30):
    content = await tab.get_content()
    if "Just a moment" not in content and "Verify you are human" not in content: # skip if there is no cloudflare
        return True
    
    log.info("Waiting for Cloudflare to clear...")
    for _ in range(timeout):
        content = await tab.get_content()
        if "Just a moment" not in content and "Verify you are human" not in content:
            await human_sleep(60, 120)
            log.info("Cloudflare cleared!")
            return True
        await asyncio.sleep(1)

    log.warning("Cloudflare challenge timed out.")
    return False

async def main():
    browser = await uc.start(
        headless=False,
        user_data_dir="f:/data_job_market_repo/user_profile/linkedin",
        browser_args=[
            "--lang=en-US",
            "--accept-lang=en,en-US",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
        ],
        lang="en-US",
    )

    tab = browser.main_tab
    await tab.get("https://www.facebook.com/")
    await human_sleep(1.0, 4.0)
    


if __name__ == '__main__':
    # uc.loop().run_until_complete(main())
    pass
