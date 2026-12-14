import nodriver as uc
import asyncio
import json
import os
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd

TZ = ZoneInfo("Asia/Ho_Chi_Minh")

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # find config.py in root dir
from shared.config import CRAWL_RUNTIME, SEARCH_KEYWORDS as KEYWORDS
from shared.crawl_utils import run_with_time_limit
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log

timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")
script_start_time = time.time()

OUTPUT_DIR = f"f:/data_job_market_repo/data/bronze/careerviet/date={today}"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"data_{timestamp}.jsonl")

log = setup_crawler_log("careerviet")


def remove_html_tags(html_text: str) -> str:
    return re.sub(r'[\n\t]+', '', html_text)


async def human_sleep(min_s=1.0, max_s=4.0):
    # simple randomized delay (mirrors the DOWNLOAD_DELAY / AUTOTHROTTLE behavior of the scrapy spider)
    import numpy as np
    mean = (min_s + max_s) / 2
    std = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)


async def wait_for_cloudflare(tab, timeout=30):
    content = await tab.get_content()
    if "Just a moment" not in content and "Verify you are human" not in content:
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


def build_next_page_url(current_url: str):
    match = re.search(r'/viec-lam/(.+?)-k(?:-trang-(\d+))?-vi\.html', current_url)
    if not match:
        return None
    keyword = match.group(1)
    page = int(match.group(2) or 1)  # None = first page
    next_page = page + 1
    return f"https://careerviet.vn/viec-lam/{keyword}-k-trang-{next_page}-vi.html"


async def scrape_listing_page(tab, keyword):
    raw = await tab.evaluate("""
        (() => {
            const links = document.querySelectorAll('a[class*="job_link"]');
            const urls = Array.from(links).map(a => a.href).filter(Boolean);
            return JSON.stringify(urls);
        })()
    """)
    try:
        job_links = json.loads(raw) if raw else []
    except Exception:
        job_links = []
    job_links = [u for u in job_links if isinstance(u, str) and u.startswith("http")]
    log.info(f"[{keyword}] Found {len(job_links)} job links on {tab.url}")
    return job_links


async def scrape_job_details(browser, job_url, job_id):
    """Equivalent of parse_job(): extract job-posting-schema LD+JSON + 'other_information'."""
    new_tab = await browser.get(job_url, new_tab=True)

    await wait_for_cloudflare(new_tab)
    await human_sleep(1.5, 3)

    ld_json = None
    try:
        await new_tab.wait_for(selector='script#job-posting-schema', timeout=30)

        script_raw = await new_tab.evaluate("""
            (() => {
                const el = document.querySelector('script#job-posting-schema');
                return el ? el.textContent : null;
            })()
        """)
        if not script_raw:
            log.error("LD+JSON not found")
            await new_tab.close()
            return None

        ld_json = json.loads(script_raw)

        # equivalent of the xpath: //h3[contains(., "thông tin khác")]/following-sibling::div//text()
        other_info_raw = await new_tab.evaluate("""
            (() => {
                const h3s = Array.from(document.querySelectorAll('h3'));
                const target = h3s.find(h => /thông tin khác/i.test(h.textContent));
                if (!target) return JSON.stringify([]);
                const texts = [];
                let sibling = target.nextElementSibling;
                while (sibling) {
                    if (sibling.tagName && sibling.tagName.toLowerCase() === 'div') {
                        const walker = document.createTreeWalker(sibling, NodeFilter.SHOW_TEXT);
                        let node;
                        while (node = walker.nextNode()) {
                            texts.push(node.textContent);
                        }
                    }
                    sibling = sibling.nextElementSibling;
                }
                return JSON.stringify(texts);
            })()
        """)
        other_info_texts = json.loads(other_info_raw) if other_info_raw else []

        ld_json['other_information'] = ' '.join(remove_html_tags(t) for t in other_info_texts)
        ld_json['platform'] = "CareerViet"
        ld_json['scraped_at'] = pd.Timestamp.now(tz=TZ).isoformat()

    except Exception as e:
        log.error(f"LD+JSON extract error {e}", exc_info=True)
        ld_json = None

    await human_sleep(1, 2)
    await new_tab.close()
    return ld_json


async def main():
    count = await init_dedup("careerviet")
    log.info(f"Loaded {count} visited IDs")

    browser = await uc.start(
        headless=False,
        browser_args=[
            # "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ],
        lang="vi-VN",
    )

    tab = browser.main_tab
    for keyword in KEYWORDS:
        keyword_start_time = time.time()
        log.info(f"Searching for keyword {keyword}")

        current_url = f"https://careerviet.vn/viec-lam/{keyword}-k-vi.html"
        page = 1

        while current_url:
            await tab.get(current_url)
            await wait_for_cloudflare(tab)
            await human_sleep(1, 2)

            job_links = await scrape_listing_page(tab, keyword)

            if not job_links:
                log.info(f"No more jobs found for keyword {keyword}, moving to the next keyword")
                break

            for job_link in job_links:
                match = re.search(r'\.([A-Z0-9]+)\.html$', job_link)
                job_id = match.group(1) if match else None

                if await is_visited(job_id):
                    log.info(f"Skip: {job_link}")
                    continue

                try:
                    job_data = await scrape_job_details(browser, job_link, job_id)
                    if job_data is not None:
                        with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                            f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                            f.flush()
                        log.info(f"Saved: {job_link}")
                        if job_id:
                            await mark_visited(job_id)
                    else:
                        log.info(f"job_data is None on {job_link}")
                except Exception as e:
                    log.error(f"Error scraping {job_link}: {e}", exc_info=True)

                await human_sleep(1, 2)

            next_url = build_next_page_url(current_url)
            if next_url:
                page += 1
                log.info(f"Going to next page for keyword {keyword}")
                current_url = next_url
            else:
                current_url = None

        log.info(f"[{keyword}] Done in {time.time() - keyword_start_time:.1f}s")

    log.info(f"Script finished in {time.time() - script_start_time:.1f}s")
    browser.stop()


if __name__ == "__main__":
    uc.loop().run_until_complete(run_with_time_limit(main(), CRAWL_RUNTIME, log))