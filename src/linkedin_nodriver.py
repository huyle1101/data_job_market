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
from dateutil.relativedelta import relativedelta
from bs4 import BeautifulSoup
import re
import numpy as np
import time
script_start_time = time.time()
import logging
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")


OUTPUT_DIR  = "f:/data_job_market_repo/test/linkedin/raw_data"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"linkedin_test_data_{timestamp}.jsonl")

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
    await human_sleep(3.0, 4.0)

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


async def scrape_job_details(tab, raw_container_text) -> dict:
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

    # job title + company name
    title_texts = await tab.evaluate("document.title")
    job_title = title_texts.split('|')[0].strip()
    company_name = title_texts.split('|')[1].strip()
    
    # company avt url
    img = await tab.select('img[alt^="Company logo for,"]')
    try:
        company_avt_url = img.attrs.get('src') if img else None

        # get work type tags: from 3rd link after image, stop at "Apply"
        work_type = await tab.evaluate("""
            (() => {
                const img = document.querySelector('img[alt^="Company logo for,"]');
                if (!img) return null;

                const allLinks = Array.from(document.querySelectorAll('a'));
                const imgLinkIndex = allLinks.findIndex(a => a.contains(img) || img.closest('a') === a);

                const results = [];
                for (let i = imgLinkIndex + 3; i < allLinks.length; i++) {
                    const text = allLinks[i].innerText.trim();
                    if (text.toLowerCase().includes('apply')) break;
                    if (text) results.push(text);
                }

                return results.length > 0 ? results : null;
            })()
        """)

    except Exception as e:
        log.error(f"company_avt_url error -- {e}")
        company_avt_url = None
        work_type = None

                    
    lines = [line.strip() for line in raw_container_text.splitlines() if line.strip()]

    # location is always the 3rd line (index 2)
    location = lines[2] if len(lines) > 2 else None

    # posted time: find line containing "ago"
    try:
        posted_line = next(l for l in lines if 'ago' in l.lower())
        posted_time = re.search(r'\d+\s+\w+\s+ago', posted_line)
        posted_time = posted_time.group(0).strip() if posted_time else None
    except StopIteration:
        posted_time = None

    log.info(f"location -- {location}")
    log.info(f"posted_time -- {posted_time}")
        
    # find and click on more button to reveal about the job section
    more_button = await tab.find('[data-testid="expandable-text-button"]')
    if more_button:
        await more_button.scroll_into_view()
        await more_button.click()
        await human_sleep(1, 2)
 
    # about the job
    about_the_job = await tab.evaluate("""
    (() => {
        const parent = document.querySelector('[data-sdui-component="com.linkedin.sdui.generated.jobseeker.dsl.impl.aboutTheJob"]');
        if (!parent) return null;

        const expandableEls = parent.querySelectorAll('[data-testid="expandable-text-box"]');
        if (!expandableEls.length) return null;

        return Array.from(expandableEls)
            .map(el => el.innerText.trim())
            .filter(text => text.length > 0)
            .join("\\n");
    })()
""")
    
 
    return {
        "job_url":         job_url,
        "job_title":       job_title,
        "company_name":    company_name,
        "company_avt_url": company_avt_url,
        "location":        location,
        "posted_time":     posted_time,
        # "posted_date": posted_date,
        "work_type":       work_type,
        "job_description":   about_the_job,
        "platform": "Linkedin"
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
                
                # # scroll down
                # for selector in [
                #     '.jobs-search__job-details--wrapper',
                #     '.job-details-jobs-unified-top-card__container--two-pane',
                # ]:
                #     panel = await tab.query_selector(selector)
                #     if panel:
                #         await panel.apply("(el) => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })")
                #         break


                # await human_sleep(1, 1.5)

                # # scroll back to the top
                # for selector in [
                #     '.jobs-search__job-details--wrapper',
                #     '.job-details-jobs-unified-top-card__container--two-pane',
                # ]:
                #     panel = await tab.query_selector(selector)
                #     if panel:
                #         await panel.apply("(el) => el.scrollTo({ top: 0, behavior: 'smooth' })")
                #         break
                
                await human_sleep(2.0, 3.0)

                try:
                    raw_container_text = container.text # get all texts inside container then use regex in scrape_job_details to extract location and posted_time
                    log.info(f"raw_container_text {raw_container_text}")
                    job_data = await scrape_job_details(tab, raw_container_text)
                    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                        f.flush()
                    # log.info(f"Saved: {job_data['job_title']} @ {job_data['company_name']}")
                    log.info(f"Saved job number {idx}")
                except Exception as e:
                    log.error(f"Error scraping job: {e}", exc_info=True)

                await human_sleep(1.0, 2.5)

            log.info(f"Page {page_num} done in {time.time() - page_start_time:.1f}s")

            # next button, if there is none of it (no more jobs) --> break
            next_btn_el = await tab.select('button[data-testid="pagination-controls-next-button-visible"]', timeout=0)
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