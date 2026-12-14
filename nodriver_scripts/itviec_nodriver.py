import nodriver as uc
import asyncio
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # find config.py in root dir
from shared.config import CRAWL_RUNTIME, SEARCH_KEYWORDS as KEYWORDS
from shared.crawl_utils import run_with_time_limit
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log
from dotenv import load_dotenv
load_dotenv()
from datetime import datetime, timedelta
import random
import numpy as np
import time
script_start_time = time.time()
from zoneinfo import ZoneInfo
import pandas as pd
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
from datetime import datetime
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")

ITVIEC_EMAIL = os.getenv('ITVIEC_EMAIL')
ITVIEC_PASSWORD = os.getenv('ITVIEC_PASSWORD')
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # get project root dir

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/itviec/date={today}"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"data_{timestamp}.jsonl")

log = setup_crawler_log("itviec")

current_date = datetime.now(tz=TZ)

'''
async --> function A can be paused
await --> tells function B (dependent on function A) to wait till function A is finished to start running
gather --> runs multiple async functions in parrallel
'''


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

async def dismiss_popup(tab): # dismiss cv popup
    try:
        remind_later = await tab.find("Remind me later", timeout=5)
        if remind_later:
            await remind_later.click()
            log.info("Dismissed popup")
            await asyncio.sleep(1)
    except Exception:
        pass  # no popup, continue normally



async def login(browser):
    tab = await browser.get("https://itviec.com/sign_in")
    await wait_for_cloudflare(tab)
    await human_sleep(2, 4)

    email_input = await tab.find("#user_email")
    await email_input.clear_input()
    await email_input.send_keys(ITVIEC_EMAIL)

    password_input = await tab.find("#user_password")
    await password_input.clear_input()
    await password_input.send_keys(ITVIEC_PASSWORD)

    await human_sleep(1, 3)

    # click on the right submit button
    submit_btn = await tab.find("Sign In with Email")
    await submit_btn.click()

    await tab.wait()
    # await dismiss_password_popup(tab)
    await dismiss_popup(tab)
    log.info("Logged in. Currently at: " + tab.url)


# get all urls from a page, return a list
async def get_urls(tab) -> list:
    result = await tab.evaluate("""
            (() => {
                const scripts = document.querySelectorAll('script[type="application/ld+json"]');
                for (const script of scripts) {
                    try {
                        const data = JSON.parse(script.textContent);
                        if (data['@type'] === 'ItemList' && Array.isArray(data.itemListElement)) {
                            return JSON.stringify(data.itemListElement);
                        }
                    } catch (e) {
                        continue;
                    }
                }
                return null;
            })()
        """)
 
    if result is None:
        print("No ItemList JSON-LD script found on the page.")
        return []
 
    items = json.loads(result)
    urls = [item["url"] for item in items if "url" in item]
    return urls
    


async def scrape_job_details(browser, url) -> json:
    # help function to return a list of scraped data
    async def texts(selector):
        try:
            els = await new_tab.select_all(selector)
            if not els:
                return []
            return [e.text for e in els]
        except Exception:
            return []
        
    new_tab = await browser.get(url, new_tab=True)

    await human_sleep(1, 5)
    await dismiss_popup(new_tab)

    # scroll the preview panel to bottom (human-like + loads lazy content)
    await new_tab.evaluate("window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });")
    await human_sleep(2, 5)
    await new_tab.evaluate("window.scrollTo({ top: 0, behavior: 'smooth' });")
    await human_sleep(0.5, 2)
    
    job_domain = None
    try:
        job_domain = await texts('.itag.bg-light-grey.itag-sm.cursor-default')
    except Exception as e:
        log.error(f"job category error {e}", exc_info=True)
    
    job_jsonld=None
    try:
        await new_tab.wait_for(selector='script[type="application/ld+json"]', timeout=30)
        result = await new_tab.evaluate("""
        document.querySelector('script[type="application/ld+json"]').textContent
    """)
        
        job_jsonld = json.loads(result) if result else None
        job_jsonld['job_url'] = url
        job_jsonld['job_domain'] = job_domain
        job_jsonld['platform'] = "ITviec"
        job_jsonld['scraped_at'] = pd.Timestamp.now(tz=TZ).isoformat()
    except Exception as e:
        log.error(f"LD+JSON extract error error {e}", exc_info=True)
    
    await human_sleep(2,4)
    await new_tab.close()
    return job_jsonld


async def main():
    count = await init_dedup("itviec")
    log.info(f"Loaded {count} visited URLs")

    browser = await uc.start(
        headless=False,
        browser_args=[
            # "--disable-blink-features=AutomationControlled", # hide bot properties
            "--password-store=basic", 
            "--disable-save-password-bubble", # disable password store popup
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-features=PasswordLeakDetection,PasswordManagerOnboarding,AutofillEnableAccountWalletStorage",
            "--disable-features=PasswordManagerOnboarding,AutofillEnableAccountWalletStorage,PasswordImport",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
        ],
        lang="en-US",
    )

    await login(browser)
    log.info(f"Logged in")
    tab = browser.main_tab
    
    page=1
    for i, keyword in enumerate(KEYWORDS):
        keyword_start_time = time.time()
        # long break every 10 keywords
        if i > 0 and i % 10 == 0:
            wait = random.uniform(30, 90)
            log.info(f"Long break: {wait:.0f}s")
            await asyncio.sleep(wait)

        log.info(f"Searching: {keyword}")
        await tab.get(f"https://itviec.com/it-jobs/{keyword}")
        await wait_for_cloudflare(tab)
        await human_sleep(2, 4)

        while True:
            urls = await get_urls(tab)
            if len(urls) == 0:
                log.info("No jobs found - stopping pagination for this keyword")
                break
            log.info(f"Found {len(urls)} on page {page}")
            page_start_time = time.time()

            for idx, url in enumerate(urls):
                log.info(f"Scraping job {idx + 1}/{len(urls)}...")

                try:
                    if await is_visited(url):
                        log.info(f"Skip: {url}")
                        continue
                    else:
                        job_data = await scrape_job_details(browser, url)
                        if job_data is not None:
                            with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                                f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                                f.flush()
                            company = job_data.get("hiringOrganization", {}).get("name")
                            title = job_data.get("title")
                            log.info(f"Saved: {title} @ {company}")
                            await mark_visited(url)
                        else:
                            log.info(f"job_data is None {url}")
                except Exception as e:
                    log.info(f"Error scraping job: {e}")

                await human_sleep(1.0, 2.5)

            log.info(f"Page {page} done for keyword: {keyword} in {time.time()-page_start_time:.1f}s")
            
            # check for next page
            try:
                next_btn = await tab.select('a[rel="next"]')
                if next_btn:
                    log.info("Going to next page...")
                    await next_btn.scroll_into_view()
                    await next_btn.click()
                    await human_sleep(2, 5)
                    await wait_for_cloudflare(tab)
                    page+=1
                else:
                    log.info("No more pages for this keyword.")
                    break
            except Exception as e:
                log.error(f"Error scraping job: {e}", exc_info=True)
                log.info(url)
                
        log.info(f"Keyword '{keyword}' done in {time.time() - keyword_start_time:.1f}s")
        
    log.info(f"Script finished in {time.time() - script_start_time:.1f}s")
    browser.stop()

# use uc.loop() to run async functions since Python doesn't support async
if __name__ == "__main__":
    uc.loop().run_until_complete(run_with_time_limit(main(), CRAWL_RUNTIME, log))