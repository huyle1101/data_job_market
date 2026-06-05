import nodriver as uc
import asyncio
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # go back 2 steps from the current file dir, hence go to the project root dir
from config import SEARCH_KEYWORDS as KEYWORDS
from dotenv import load_dotenv
load_dotenv()
from datetime import datetime, timedelta
import re
import random
import numpy as np
import time
script_start_time = time.time()
import logging
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")


OUTPUT_DIR  = "f:/data_job_market_repo/test/linkedin/raw_data"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "linkedin_test_data.jsonl")

LOG_DIR  = "f:/data_job_market_repo/test/linkedin/logs"
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, f"linkedin_{timestamp}.log")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%d/%m/%Y %H:%M:%S",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8")],
)
log = logging.getLogger()

current_date = datetime.now()

async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)


async def wait_for_cloudflare(tab, timeout=30):
    log.info("Waiting for Cloudflare / LinkedIn challenge...")
    for _ in range(timeout):
        content = await tab.get_content()
        if "Just a moment" not in content and "Verify you are human" not in content:
            log.info("Challenge cleared.")
            return True
        await human_sleep(1, 3)
    log.warning("Challenge timed out.")
    return False

# click on the search bar and search keyword
async def search_jobs(tab, keyword) -> None:
    search_box = await tab.select('[componentkey="jobSearchBox"]')
    await human_sleep(1.0, 2.0)

    # triple click to select all old texts
    await search_box.click()
    await asyncio.sleep(0.1)
    await search_box.click()
    await asyncio.sleep(0.1)
    await search_box.click()

    await search_box.send_keys(keyword)
    await human_sleep(0.5, 1)
    await tab.evaluate("""
        document.querySelector('[componentkey="jobSearchBox"]').dispatchEvent(
            new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true })
        )
    """)

    await human_sleep(5, 8)


async def scrape_job_details(tab) -> dict:
    # job_url
    job_url = None
    canonical = await tab.select('link[rel="canonical"]', timeout=0)
    if canonical:
        job_url = canonical["href"]
    if not job_url:
        a = await tab.select('a[href*="/jobs/view/"]', timeout=0)
        if a:
            job_url = a["href"]
    if not job_url:
        job_url = tab.url
 
    # job title
    title_el = await tab.query_selector('a[href*="/jobs/view/"]')
    if title_el:
        job_title = title_el.text_all.strip()
 
    # ── Company Name ─────────────────────────────────────────
    company_name = None
    for selector in [
        '.job-details-jobs-unified-top-card__company-name a',
        '.job-details-jobs-unified-top-card__company-name',
        'a[data-tracking-control-name*="company"]',
    ]:
        el = await tab.select(selector, timeout=0)
        if el:
            text = el.text_all.strip()
            if text:
                company_name = text
                break
    # Fallback: find company link inside primary description
    if not company_name:
        links = await tab.select_all(
            '.job-details-jobs-unified-top-card__primary-description-without-tagline a',
            timeout=0,
        )
        for a in links:
            href = a["href"] or ""
            if "/company/" in href:
                company_name = a.text_all.strip()
                break
 
    # ── Company Avatar URL ───────────────────────────────────
    company_avt_url = None
    for selector in [
        '.job-details-jobs-unified-top-card__company-logo img',
        '.jobs-company__logo img',
        '.artdeco-entity-image',
        'img[data-delayed-url*="company-logo"]',
        'img[src*="company-logo"]',
    ]:
        img = await tab.select(selector, timeout=0)
        if img:
            company_avt_url = img["data-delayed-url"] or img["src"]
            if company_avt_url:
                break
    # Fallback: img inside primary description container
    if not company_avt_url:
        top_card = await tab.select(
            '.job-details-jobs-unified-top-card__primary-description-without-tagline',
            timeout=0,
        )
        if top_card:
            img = await top_card.query_selector("img")
            if img:
                company_avt_url = img["src"]
 
    # ── Location ─────────────────────────────────────────────
    location = None
    for selector in [
        '.job-details-jobs-unified-top-card__bullet',
        '.jobs-unified-top-card__bullet',
        '.job-details-jobs-unified-top-card__primary-description-without-tagline span',
    ]:
        els = await tab.select_all(selector, timeout=0)
        for el in els:
            text = el.text_all.strip()
            # Location is usually "City, Country" — skip time-ago or applicant count spans
            if text and "ago" not in text and "applicant" not in text and len(text) < 80:
                location = text
                break
        if location:
            break
 
    # ── Posted Time ──────────────────────────────────────────
    posted_time = None
    time_selectors = [
        '.job-details-jobs-unified-top-card__primary-description-without-tagline span',
        '.jobs-unified-top-card__posted-date',
        'span[class*="posted"]',
    ]
    for selector in time_selectors:
        spans = await tab.select_all(selector, timeout=0)
        for span in spans:
            text = span.text_all.strip()
            if re.search(r'\d+\s*(hour|day|week|month|minute)', text, re.IGNORECASE) or "ago" in text:
                posted_time = text
                break
        if posted_time:
            break
 
    # ── Work Type (On-site / Remote / Hybrid) ───────────────
    work_type = None
    work_keywords = ['On-site', 'Remote', 'Hybrid', 'Tại chỗ', 'Kết hợp']
    work_selectors = [
        '.job-details-jobs-unified-top-card__workplace-type',
        '.job-details-jobs-unified-top-card__job-insight span',
        '.jobs-unified-top-card__workplace-type',
        '.job-details-jobs-unified-top-card__primary-description-without-tagline span',
    ]
    for selector in work_selectors:
        els = await tab.select_all(selector, timeout=0)
        for el in els:
            text = el.text_all.strip()
            if any(k in text for k in work_keywords):
                work_type = text
                break
        if work_type:
            break
 
    # ── Click "more" button to expand About the job ─────────
    more_clicked = False
    more_labels = {'more', 'show more', 'see more', 'xem thêm'}
    for selector in ['button', '[aria-label*="more"]', '[aria-expanded="false"]']:
        candidates = await tab.select_all(selector, timeout=0)
        for btn in candidates:
            label = (btn.text_all or btn["aria-label"] or "").lower().strip()
            if label in more_labels:
                await btn.click()
                more_clicked = True
                break
        if more_clicked:
            break
 
    if more_clicked:
        await tab.sleep(1.5)
 
    # ── About the job (full text) ────────────────────────────
    about_the_job = None
    for selector in [
        '.jobs-description__content .jobs-box__html-content',
        '#job-details',
        '.jobs-description-content__text',
        '.job-details-jobs-unified-top-card__job-description',
        '[data-test-job-description]',
    ]:
        el = await tab.select(selector, timeout=0)
        if el:
            text = el.text_all.strip()
            if text:
                about_the_job = text
                break
    # Fallback: find section with "About the job" / "Về công việc" heading
    if not about_the_job:
        headers = await tab.select_all('h2, h3', timeout=0)
        for h in headers:
            h_text = h.text_all.strip().lower()
            if 'about the job' in h_text or 'về công việc' in h_text:
                # Walk up to the nearest <section>, or use the next sibling element
                siblings = await tab.select_all(
                    'section, .jobs-description__content', timeout=0
                )
                if siblings:
                    about_the_job = siblings[0].text_all.strip()
                break
 
    return {
        "job_url":         job_url,
        "job_title":       job_title,
        "company_name":    company_name,
        "company_avt_url": company_avt_url,
        "location":        location,
        "posted_time":     posted_time,
        "work_type":       work_type,
        "about_the_job":   about_the_job,
    }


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
        ],
        lang="en-US",
    )

    tab = browser.main_tab

    # go to job page
    await tab.get("https://www.linkedin.com/jobs/")
    await human_sleep(1.0, 4.0)

    for i, keyword in enumerate(KEYWORDS): # enumarate -> index + list value
        keyword_start_time = time.time()

        # Long break every 10 keywords
        if i > 0 and i % 10 == 0:
            log.info(f"Taking long break after {i/10} keywords")
            await human_sleep(30, 90)

        log.info(f"Searching: {keyword}")
        await search_jobs(tab, keyword)
        await wait_for_cloudflare(tab)
        await human_sleep(2, 4)
        
        page_num = 1
        while True:
            page_start_time = time.time()
            log.info(f"Page {page_num} for keyword: '{keyword}'")

            await human_sleep(1.5, 3.0)

            all_containers = await tab.select_all('[componentkey^="job-card-component-ref-"]') # found all job containers on a page using job-card-component-ref-{job_id}

            # since each ref appears 2 times in each page, need to dedup them
            seen_containers = set()
            job_containers = []
            for container in all_containers:
                key = container.attrs.get("componentkey")
                if key not in seen_containers:
                    seen_containers.add(key)
                    job_containers.append(container)
                    
            log.info(f"Found {len(job_containers)} job containers on page {page_num}")

            if not job_containers:
                log.info("No job containers found — stopping pagination for this keyword.")
                break

            for idx, container in enumerate(job_containers):
                log.info(f"Scraping job {idx + 1}/{len(job_containers)}...")


                await container.scroll_into_view()
                await human_sleep(0.5, 2)
                
                title_link = await container.query_selector('a[href*="/jobs/view/"]')
                if title_link:
                    await title_link.click()
                else:
                    await container.click()  # fallback

                await human_sleep(4, 7)
                
                # scroll down - to fix
                for selector in [
                    '.jobs-search__job-details--wrapper',
                    '.job-details-jobs-unified-top-card__container--two-pane',
                ]:
                    panel = await tab.query_selector(selector)
                    if panel:
                        await panel.apply("(el) => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })")
                        break


                await human_sleep(1, 1.5)

                # scroll back to the top - to fix 
                for selector in [
                    '.jobs-search__job-details--wrapper',
                    '.job-details-jobs-unified-top-card__container--two-pane',
                ]:
                    panel = await tab.query_selector(selector)
                    if panel:
                        await panel.apply("(el) => el.scrollTo({ top: 0, behavior: 'smooth' })")
                        break
                
                await human_sleep(2.0, 3.0)

                try:
                    job_data = await scrape_job_details(tab)
                    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                        f.flush()
                    # log.info(f"Saved: {job_data['job_title']} @ {job_data['company_name']}")
                    log.info(f"Saved job number {idx}")
                except Exception as e:
                    log.info(f"Error scraping job: {e}")

                await human_sleep(1.0, 2.5)

            log.info(f"Page {page_num} done in {time.time() - page_start_time:.1f}s")

            # ── Pagination ────────────────────────────────────────────────
            next_btn_el = await tab.query_selector('button[aria-label="Next"]')
            is_disabled = await tab.evaluate("(el) => el.disabled", next_btn_el) if next_btn_el else True
            next_btn = next_btn_el is not None and not is_disabled

            if next_btn:
                log.info("Going to next page...")
                btn_el = await tab.select('button[aria-label="Next"]')
                if btn_el:
                    await btn_el.scroll_into_view()
                    await human_sleep(0.5, 0.75)
                    await btn_el.click()
                    await human_sleep(2, 5)
                    await wait_for_cloudflare(tab)
                    page_num += 1
                else:
                    log.info("Next button not found in DOM, stopping.")
                    break
            else:
                log.info("No more pages for this keyword.")
                break

        log.info(f"Keyword '{keyword}' done in {time.time() - keyword_start_time:.1f}s")

    log.info(f"Script finished in {time.time() - script_start_time:.1f}s")
    browser.stop()


uc.loop().run_until_complete(main())