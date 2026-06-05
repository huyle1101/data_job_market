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


# async def dismiss_popup(tab):
#     dismiss_texts = [
#         "Dismiss",
#         "Close",
#         "No thanks",
#         "Skip",
#         "Not now",
#         "Maybe later",
#     ]
#     for label in dismiss_texts:
#         try:
#             btn = await tab.find(label, timeout=2)
#             if btn:
#                 await btn.click()
#                 log.info(f"Dismissed popup: '{label}'")
#                 await human_sleep(0.5, 1)
#                 return
#         except Exception:
#             pass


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

# async def click_job_card(tab, index) -> bool:
#     cards = await tab.select_all('li.jobs-search-results__list-item')
    
#     if cards and index < len(cards):
#         card = cards[index]
        
#         await card.scroll_into_view()
        
#         clickable = await card.query_selector('.job-card-list__title') or \
#                     await card.query_selector('.job-card-container--clickable')
        
#         if clickable:
#             await clickable.click()
#             await human_sleep(1.0, 4.0)
#             return True
    
#     return False

# wait until the right panel (job details) to be populated
async def wait_for_job_panel(tab, timeout=15) -> bool:
    for _ in range(timeout):
        try:
            title_el = await tab.select(".job-details-jobs-unified-top-card__job-title")
            if title_el and title_el.text and title_el.text.strip():
                return True
        except Exception:
            pass
        await human_sleep(3, 5)
    return False


async def scrape_job_details(tab):
    # ── Job URL ──────────────────────────────────────────────
    job_url = None
    canonical = await tab.query_selector('link[rel="canonical"]')
    if canonical:
        job_url = await canonical.get_attribute("href")
    if not job_url:
        a = await tab.query_selector('a[href*="/jobs/view/"]')
        if a:
            job_url = await a.get_attribute("href")
    if not job_url:
        job_url = await tab.evaluate("window.location.href")

    # ── Job Title ────────────────────────────────────────────
    job_title = None
    for selector in [
        'h1[data-test-job-title]',
        '.job-details-jobs-unified-top-card__job-title h1',
        '.job-details-jobs-unified-top-card__job-title',
        'h1.t-24',
        'h1',
    ]:
        el = await tab.query_selector(selector)
        if el:
            text = await el.text
            if text and text.strip():
                job_title = text.strip()
                break

    # ── Company Name ─────────────────────────────────────────
    company_name = None
    for selector in [
        '.job-details-jobs-unified-top-card__company-name a',
        '.job-details-jobs-unified-top-card__company-name',
        'a[data-tracking-control-name*="company"]',
    ]:
        el = await tab.query_selector(selector)
        if el:
            text = await el.text
            if text and text.strip():
                company_name = text.strip()
                break
    if not company_name:
        links = await tab.select_all(
            '.job-details-jobs-unified-top-card__primary-description-without-tagline a'
        )
        for a in links:
            href = await a.get_attribute("href")
            if href and "/company/" in href:
                text = await a.get_attribute("innerText")
                if text and text.strip():
                    company_name = text.strip()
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
        img = await tab.query_selector(selector)
        if img:
            company_avt_url = await img.get_attribute("data-delayed-url") or \
                              await img.get_attribute("src")
            if company_avt_url:
                break

    # ── Location ─────────────────────────────────────────────
    location = None
    primary_desc = await tab.query_selector('.job-details-jobs-unified-top-card__primary-description')
    if primary_desc:
        full_text = await primary_desc.get_attribute("innerText")
        if full_text:
            parts = [p.strip() for p in full_text.replace('\n', ' ').split('·')]
            if parts:
                location = parts[0]

    # ── Posted Time ──────────────────────────────────────────
    posted_time = None
    if primary_desc:
        full_text = await primary_desc.get_attribute("innerText")
        if full_text:
            parts = [p.strip() for p in full_text.replace('\n', ' ').split('·')]
            for part in parts:
                if re.search(r'\d+', part):
                    posted_time = part
                    break

    # ── Work Type ─────────────────────────────────────────────
    work_type = None
    insight_items = await tab.select_all('.job-details-jobs-unified-top-card__job-insight span')
    for item in insight_items:
        # Chỉ lấy span lá (không có children) — chứa text thực
        has_child = await item.evaluate("(el) => el.children.length > 0")
        if not has_child:
            text = await item.get_attribute("innerText")
            if text and text.strip():
                work_type = text.strip()
                break

    # ── Click "more" button để expand About the job ───────────
    more_clicked = False
    buttons = await tab.select_all('button')
    for btn in buttons:
        text = await btn.get_attribute("innerText") or \
               await btn.get_attribute("aria-label") or ""
        if text.lower().strip() in ('more', 'show more', 'see more', 'xem thêm'):
            await btn.click()
            more_clicked = True
            break
    
    if more_clicked:
        await human_sleep(1.5, 2)

    # ── About the job ─────────────────────────────────────────
    about_the_job = None
    for selector in [
        '.jobs-description__content .jobs-box__html-content',
        '#job-details',
        '.jobs-description-content__text',
        '.job-details-jobs-unified-top-card__job-description',
        '[data-test-job-description]',
    ]:
        el = await tab.query_selector(selector)
        if el:
            text = await el.text
            if text and text.strip():
                about_the_job = text.strip()
                break
    if not about_the_job:
        headers = await tab.select_all('h2, h3')
        for h in headers:
            text = await h.get_attribute("innerText") or ""
            if 'about the job' in text.lower() or 'về công việc' in text.lower():
                # Thử lấy section cha hoặc element kế tiếp
                section_text = await tab.evaluate("""
                    (() => {
                        const headers = document.querySelectorAll('h2, h3');
                        for (const h of headers) {
                            const t = h.innerText.trim().toLowerCase();
                            if (t.includes('about the job') || t.includes('về công việc')) {
                                const section = h.closest('section') || h.nextElementSibling;
                                if (section) return section.innerText.trim();
                            }
                        }
                        return null;
                    })()
                """)
                if section_text:
                    about_the_job = section_text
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
        # await dismiss_popup(tab)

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

            for idx, card in enumerate(job_containers):
                log.info(f"Scraping job {idx + 1}/{len(job_containers)}...")

                # Extract job id to deduplicate
                # job_id = await card.get_attribute("data-occludable-job-id")
                # if not job_id:
                #     a = await card.query_selector('a[href*="/jobs/view/"]')
                #     if a:
                #         job_id = await a.get_attribute("href")

                await card.scroll_into_view()
                await human_sleep(0.5, 2)
                await card.click()
                await human_sleep(1.5, 3.0)
                # await dismiss_popup(tab)

                # loaded = await wait_for_job_panel(tab)
                # if not loaded:
                #     log.info("Job panel did not load, skipping.")
                #     continue

                # Scroll the right panel to bottom then back (lazy-load + human-like)
                for selector in [
                    '.jobs-search__job-details--wrapper',
                    '.job-details-jobs-unified-top-card__container--two-pane',
                ]:
                    panel = await tab.query_selector(selector)
                    if panel:
                        await tab.evaluate("(el) => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })", panel)
                        break

                await human_sleep(1, 1.5)

                for selector in [
                    '.jobs-search__job-details--wrapper',
                    '.job-details-jobs-unified-top-card__container--two-pane',
                ]:
                    panel = await tab.query_selector(selector)
                    if panel:
                        await tab.evaluate("(el) => el.scrollTo({ top: 0, behavior: 'smooth' })", panel)
                        break

                try:
                    job_data = await scrape_job_details(tab)
                    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                        f.flush()
                    log.info(f"Saved: {job_data['title']} @ {job_data['company_name']}")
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