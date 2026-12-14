import nodriver as uc
import asyncio
import json
import os
import random
import time
import re
import math
import numpy as np
from datetime import datetime
from zoneinfo import ZoneInfo
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
import pandas as pd
from urllib.parse import urlparse, urlencode, parse_qs, urlunparse
from html.parser import HTMLParser
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # find config.py in root dir
from shared.config import CRAWL_RUNTIME, SEARCH_KEYWORDS as KEYWORDS
from shared.crawl_utils import run_with_time_limit
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log

timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")
script_start_time = time.time()

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/topcv/date={today}"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"data_{timestamp}.jsonl")

log = setup_crawler_log("topcv")


# strip paremeters in links
def clean_url(url: str) -> str:
    parsed = urlparse(url) # split the url into its components
    return urlunparse(parsed._replace(query="", fragment=""))


async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)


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


async def dismiss_popup(tab):
    DISMISS_TEXTS = [
        ("Bỏ qua",        "rating/skip popup"),
        ("Nhắc tôi sau",  "CV upload popup"),
        ("Đồng ý",        "cookie/consent popup"),
        ("Không, cảm ơn", "upsell popup"),
        ("Đóng",          "generic close popup"),
    ]
    for attempt in range(2):
        dismissed_any = False

        # Ưu tiên JS click trước (bắt được cả <a> lẫn <button>, kể cả trong modal aria-hidden)
        try:
            closed = await tab.evaluate("""
                (() => {
                    const selectors = [
                        // TopCV rating/skip popup - từ ảnh: <a class="btn btn-cancel">
                        'a.btn-cancel',
                        'a.btn-cancel[aria-label="Close"]',
                        '.modal a.btn-cancel',
                        // TopCV "Lời mời cơ hội nghề nghiệp" popup
                        '.job-invitation-modal .close',
                        '.job-invitation-modal button.close',
                        '.modal-job-invitation .close',
                        '[class*="invitation"] .close',
                        '[class*="invitation"] button[class*="close"]',
                        // Generic Bootstrap / custom modal close
                        '.modal .btn-close',
                        '.modal button[aria-label="Close"]',
                        '.modal a[aria-label="Close"]',
                        '.modal .close',
                        '.popup .btn-close',
                        '.popup button[aria-label="Close"]',
                        '.popup .close',
                        '[class*="modal"] button[class*="close"]',
                        '[class*="modal"] a[class*="close"]',
                        '[class*="popup"] button[class*="close"]',
                        '[class*="popup"] a[class*="close"]',
                        // Last resort: bất kỳ nút close nào đang visible
                        'button.close:not([style*="display:none"])',
                        'a.close:not([style*="display:none"])',
                    ];

                    // Tìm theo selector
                    for (const sel of selectors) {
                        const btn = document.querySelector(sel);
                        if (btn && btn.offsetParent !== null) {
                            btn.click();
                            return `selector:${sel}`;
                        }
                    }

                    // Fallback: tìm theo text content
                    const dismissTexts = ["Bỏ qua", "Nhắc tôi sau", "Đồng ý", "Không, cảm ơn", "Đóng"];
                    const candidates = document.querySelectorAll(
                        '.modal a, .modal button, .popup a, .popup button, [class*="modal"] a, [class*="modal"] button'
                    );
                    for (const el of candidates) {
                        const txt = el.textContent.trim();
                        if (dismissTexts.includes(txt) && el.offsetParent !== null) {
                            el.click();
                            return `text:${txt}`;
                        }
                    }

                    return null;
                })()
            """)
            if closed:
                log.info(f"Dismissed via JS [{closed}] (attempt {attempt+1})")
                await asyncio.sleep(0.8)
                dismissed_any = True
        except Exception:
            pass

        # Fallback: dùng tab.find() cho các text thông thường (trường hợp JS bị chặn)
        if not dismissed_any:
            for text, label in DISMISS_TEXTS:
                try:
                    btn = await tab.find(text, timeout=3)
                    if btn:
                        await btn.click()
                        log.info(f"Dismissed [{label}] via tab.find (attempt {attempt+1})")
                        await asyncio.sleep(0.8)
                        dismissed_any = True
                        break
                except Exception:
                    continue

        if not dismissed_any:
            break

# helper function to get a list of texts of many elements
async def get_texts(tab, selector):
    try:
        els = await tab.select_all(selector)
        if not els:
            return []
        return [e.text.strip() for e in els if e.text and e.text.strip()]
    except Exception:
        return []

    
async def scrape_listing_page(tab, keyword) :

    # scroll to the end of listing page to trigger lazy loading
    await tab.evaluate("window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' })")
    await dismiss_popup(tab)
    await human_sleep(2, 4)
    await tab.evaluate("window.scrollTo({ top: 0, behavior: 'smooth' })")
    await dismiss_popup(tab)
    await human_sleep(1,3)

    raw = await tab.evaluate("""
        (() => {
            const links = document.querySelectorAll('.job-item-search-result h3.title a[href]');
            const urls = Array.from(links).map(a => a.href).filter(Boolean);
            return JSON.stringify(urls);
        })()
    """)
    try:
        job_urls = json.loads(raw) if raw else []
    except Exception:
        job_urls = []
    job_urls = [u for u in job_urls if isinstance(u, str) and u.startswith("http")]
    log.info(f"[{keyword}] Found {len(job_urls)} job links on {tab.url}")
    return job_urls


# scrape a single job posting page page
async def scrape_job_details(browser, url):
    new_tab = await browser.get(url, new_tab=True)
    
    await wait_for_cloudflare(new_tab)
    await human_sleep(2, 4)

    
    # trigger lazy load
    await new_tab.evaluate("window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' })")
    # await dismiss_popup(new_tab)
    await human_sleep(1.5, 3)
    await new_tab.evaluate("window.scrollTo({ top: 0, behavior: 'smooth' })")
    
    ld_json= None
    await new_tab.wait_for(selector='script[type="application/ld+json"]', timeout=30)
    try:
        results = await new_tab.evaluate("""
        (() => {
            const scripts = document.querySelectorAll('script[type="application/ld+json"]');
            return Array.from(scripts).map(s => s.textContent.trim());
        })()
    """)

        ld_json_list = [json.loads(item["value"]) for item in results if item.get("value")]
        ld_json = ld_json_list[0] if ld_json_list else None
        general_information = await get_texts(new_tab, '.job-tags__group-list-tag-scroll .item')
        ld_json['general_information']=general_information
        ld_json['job_url']=url
        ld_json['platform']="TopCV"
        ld_json['scraped_at'] = pd.Timestamp.now(tz=TZ).isoformat()
        
    except Exception as e:
        log.error(f"LD+JSON extract error {e}", exc_info=True)

    await human_sleep(2,4)
    await new_tab.close()
    return ld_json


async def get_next_page_url(tab):
    try:
        raw = await tab.evaluate("""
            (() => {
                const next = document.querySelector('ul.pagination li a[rel="next"]');
                if (!next) return null;
                return next.href || next.getAttribute('data-href') || null;
            })()
        """)
        if not raw or not isinstance(raw, str):
            return None
        
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query, keep_blank_values=False)
        clean_qs = {k: v for k, v in qs.items() if k == "page"}
        clean_url = urlunparse(parsed._replace(query=urlencode(clean_qs, doseq=True)))
        return clean_url if clean_url.startswith("http") else None
    except Exception as e:
        log.error(f"Error getting next page url {e}", exc_info=True)
        return None


async def main():
    count = await init_dedup("topcv")
    log.info(f"Loaded {count} visited IDs")

    browser = await uc.start(
        headless=False,
        browser_args=[
            # "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-features=PasswordLeakDetection,PasswordManagerOnboarding,AutofillEnableAccountWalletStorage",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
        ],
        lang="vi-VN",
    )

    tab = browser.main_tab

    for i, keyword in enumerate(KEYWORDS):
        keyword_start_time = time.time()

        # long break every 10 keywords
        if i > 0 and i % 10 == 0:
            wait = random.uniform(30, 90)
            log.info(f"Long break: {wait:.0f}s after {i} keywords")
            await asyncio.sleep(wait)

        log.info(f"[{keyword}] Searching...")
        current_url = f"https://www.topcv.vn/tim-viec-lam-{keyword}"


        page=1
        while current_url:
            await tab.get(current_url)
            await wait_for_cloudflare(tab)
            await human_sleep(2, 4)

            job_urls = await scrape_listing_page(tab, keyword)
            log.info(f"Found {len(job_urls)} on page {page} of keyword {keyword}")
            page_start_time = time.time()

            if not job_urls:
                log.info(f"No jobs found at for keyword {keyword}")
                break

            for idx, job_url in enumerate(job_urls):
                log.info(f"[{keyword}] Scraping job {idx+1}/{len(job_urls)}")
                job_url = clean_url(job_url)
                job_id = re.search(r'[/-]j?(\d+)\.html', job_url).group(1)
                if await is_visited(job_id):
                    log.info(f"Skip {job_url}")
                    continue  

                try:
                    job_data = await scrape_job_details(browser, job_url)
                    if job_data is not None:
                        with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                            f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                            f.flush()
                        title = job_data.get("title")
                        company = job_data.get("hiringOrganization", {}).get("name")
                        log.info(f"[{keyword}] Saved: {title} @ {company}")
                        await mark_visited(job_id)
                    else:
                        log.info(f"job_data is None {job_url}")
                            
                except Exception as e:
                    log.error(f"[{keyword}] Error scraping {job_url}: {e}", exc_info=True)

                await human_sleep(1.0, 2.5)
            log.info(f"Page {page} done for keyword: {keyword} in {time.time()-page_start_time:.1f}s")


            next_url = await get_next_page_url(tab)
            if next_url:
                page+=1
                log.info(f"Going to next page")
                current_url = next_url
            else:
                log.info(f"No more pages for this keyword")
                break

        log.info(f"[{keyword}] Done in {time.time() - keyword_start_time:.1f}s")

    log.info(f"Script finished in {time.time() - script_start_time:.1f}s")
    browser.stop()


if __name__ == "__main__":
    uc.loop().run_until_complete(run_with_time_limit(main(), CRAWL_RUNTIME, log))