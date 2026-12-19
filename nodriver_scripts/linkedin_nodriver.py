import nodriver as uc
import asyncio
import json
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # go back 2 steps from the current file dir, hence go to the project root dir
from shared.config import CRAWL_RUNTIME, SEARCH_KEYWORDS as KEYWORDS
from shared.crawl_utils import run_with_time_limit
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log
from dotenv import load_dotenv
load_dotenv()
from urllib.parse import urlparse, urlunparse
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
from zoneinfo import ZoneInfo
import pandas as pd
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
import numpy as np
import time
script_start_time = time.time()
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")

log = setup_crawler_log("linkedin")

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/linkedin/date={today}"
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


JOBS_URL = "https://www.linkedin.com/jobs/"
# Connections to LinkedIn are sometimes cut on the way (ERR_CONNECTION_CLOSED, seen 12/2026),
# then work again a little later: reload for up to this long before giving up on a page
NETWORK_RETRY_SECONDS = 10 * 60
# tab.get() / tab.reload() only return once Chrome has a result, which can take minutes
# while Chrome keeps retrying a cut connection: stop waiting after this and check the page
NAVIGATION_TIMEOUT_SECONDS = 60


async def navigate(tab, url: str | None = None) -> None:
    """Open `url` (or reload), waiting at most NAVIGATION_TIMEOUT_SECONDS for Chrome."""
    try:
        await asyncio.wait_for(tab.get(url) if url else tab.reload(), NAVIGATION_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        log.warning(f"Page still loading after {NAVIGATION_TIMEOUT_SECONDS}s: {url or 'reload'}")


async def network_error(tab) -> str:
    """Chrome's error code (e.g. ERR_CONNECTION_CLOSED) if the tab shows its "site can't be reached" page."""
    try:
        code = await tab.evaluate(
            "((document.querySelector('#main-message .error-code') || {}).textContent || '').trim()"
            " || (document.readyState === 'loading' ? 'STILL_LOADING' : '')"
        )
    except Exception:
        return ""
    return code.strip() if isinstance(code, str) else ""


async def wait_until_reachable(tab, url: str | None = None) -> bool:
    """If the tab shows a network error page, reload (or open `url`) with growing pauses,
    for up to NETWORK_RETRY_SECONDS. True once a real page is shown."""
    error = await network_error(tab)
    if not error:
        return True
    started, pause, attempt = time.time(), 15, 0
    while (remaining := NETWORK_RETRY_SECONDS - (time.time() - started)) > 0:
        attempt += 1
        pause = min(pause, max(remaining, 1))  # never wait past the limit
        log.warning(f"Network error {error}, reloading in {pause:.0f}s (attempt {attempt}, "
                    f"{time.time() - started:.0f}s of {NETWORK_RETRY_SECONDS}s)")
        await asyncio.sleep(pause)
        try:
            await navigate(tab, url)
        except Exception as e:
            log.warning(f"Reload failed: {e}")
        await human_sleep(3, 6)
        error = await network_error(tab)
        if not error:
            log.info(f"Page reachable again after {time.time() - started:.0f}s")
            return True
        pause = min(pause * 2, 120)
    log.error(f"Still {error} after {NETWORK_RETRY_SECONDS}s of reloading")
    return False

# click on the search bar and search keyword
async def search_jobs(tab, keyword) -> bool:
    first_time_search_box = None
    try:
        first_time_search_box = await tab.select('[componentkey="jobSearchBox"]')
        await human_sleep(0.5, 1)
    except Exception as e:
        log.error(f"first time search box error {e}", exc_info=True)
    
    # first time search
    if first_time_search_box:
        await first_time_search_box.send_keys(keyword)
        await tab.evaluate("""
            document.querySelector('[componentkey="jobSearchBox"]').dispatchEvent(
                new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true })
            )
        """)

        await human_sleep(5, 8)
        return True
    
    # if a search box is already filled with keywords, its component key changes
    else:
        try:
            search_box = await tab.select('[componentkey="semanticSearchBox"]')
            
            # click on x button to clear old texts
            clear_btn = await tab.select('[data-testid="typeahead-input-clear-button"]')
            if clear_btn:
                await clear_btn.click()
                await human_sleep(0.5, 1)
            
            await search_box.send_keys(keyword)
            await tab.evaluate("""
                document.querySelector('[componentkey="semanticSearchBox"]').dispatchEvent(
                    new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true })
                )
            """)

            await human_sleep(5, 8)
            return True
        except Exception as e:
            log.error(f"second time search box error {e}", exc_info=True)
            return False


async def scrape_job_details(tab, container) -> dict:
    company_name = None
    # company name and avt url: alt and src of the company logo <img>
    # a company without a logo has a placeholder <svg> instead, its name is in aria-label and avt url is null
    try:
        img_selector = 'img[alt^="Company logo for,"]'
        svg_selector = 'div[data-sdui-screen="com.linkedin.sdui.flagshipnav.jobs.SemanticJobDetails"] svg[aria-label^="Company logo for,"]'
        logo = await tab.select(f'{img_selector}, {svg_selector}') # wait for either one
        img = await tab.select(img_selector, timeout=0)
        company_avt_url = img.attrs.get('src') if img else None
        logo_label = img.attrs.get('alt') if img else logo.attrs.get('aria-label') if logo else None
        if logo_label:
            # "Company logo for, JDA WMS." -> "JDA WMS", only the last dot is added by LinkedIn
            company_name = logo_label.strip().removeprefix("Company logo for,").removesuffix(".").strip() or None

        # get work type tags: 3rd link after the logo (img or svg), stop if faced with text apply
        work_type_el = await tab.evaluate("""
            (() => {
                const img = document.querySelector('img[alt^="Company logo for,"]')
                    || document.querySelector('div[data-sdui-screen="com.linkedin.sdui.flagshipnav.jobs.SemanticJobDetails"] svg[aria-label^="Company logo for,"]');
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
        salary_range = None
        if work_type_el:
            tags = [item["value"] for item in work_type_el]
            # when the job shows a salary, it is always the first tag, e.g. "$2,000/month"
            if re.search(r'\d|negotiable', tags[0], re.IGNORECASE):
                salary_range = tags.pop(0)
            # the next 2 are the job tags, e.g. ["On-site", "Full-time"], the rest is other text on the page
            work_type = tags[:2] or None
        else:
            work_type = None

    except Exception as e:
        log.error(f"company_avt_url error {e}", exc_info=True)
        company_avt_url = None
        work_type = None
        salary_range=None

    location=None
    posted_time=None
    posted_date=None
    try:
        raw_container_text = await container.apply("""
            (el) => {
                const title = el.querySelector('span')?.innerText.trim() || null;
                const paras = Array.from(el.querySelectorAll('p'))
                    .map(p => p.innerText.trim())
                    .filter(t => t && t !== '·');
                    
                // find the span whose text starts with "Posted", then get its next sibling aria-hidden span
                let posted = null;
                const candidateSpans = el.querySelectorAll('span');
                for (const span of candidateSpans) {
                    if (span.innerText.trim().toLowerCase().startsWith('posted')) {
                        const sibling = span.nextElementSibling;
                        if (sibling && sibling.getAttribute('aria-hidden') === 'true') {
                            posted = sibling.innerText.trim();
                        }
                        break;
                    }
                }
                
                return { title, paras, posted };
            }
        """)

        # posted time: first text like "2 weeks ago" in the job details panel (div SemanticJobDetails)
        # find_elements_by_text searches the whole page, so the xpath limits it to that div
        try:
            ago_elements = await tab.find_elements_by_text(
                '//div[@data-sdui-screen="com.linkedin.sdui.flagshipnav.jobs.SemanticJobDetails"]'
                '//text()[contains(., " ago")]'
            )
            for el in ago_elements:
                match = re.search(r'\d+\s+(?:second|minute|hour|day|week|month|year)s?\s+ago', el.text_all)
                if match:
                    posted_time = match.group(0)
                    break
        except Exception as e:
            log.error(f"posted time error {e}", exc_info=True)

        # location at the 3rd line in the container
        if raw_container_text:
            paras = raw_container_text.get('paras', [])
            location = paras[2] if len(paras) > 2 else None 
            # posted_time = raw_container_text.get('posted')
        else:
            location = None
            # posted_time = None

        if posted_time:
            num = int(posted_time.split()[0])
            now = datetime.now(tz=TZ)

            # infer posted date based on posted time
            if "second" in posted_time:
                posted_date = now - timedelta(seconds=num)
            elif "minute" in posted_time:
                posted_date = now - timedelta(minutes=num)
            elif "hour" in posted_time:
                posted_date = now - timedelta(hours=num)
            elif "day" in posted_time:
                posted_date = now - timedelta(days=num)
            elif "week" in posted_time:
                posted_date = now - timedelta(weeks=num)
            elif "month" in posted_time:
                posted_date = now - relativedelta(months=num)
            elif "year" in posted_time:
                posted_date = now - relativedelta(years=num)
    
    except Exception as e:
        log.error(f"location, posted date, posted time error {e}", exc_info=True)

        
    # find and click more button
    try:
        for i in range(3):
            more_button = await tab.select('[data-testid="expandable-text-button"]')
            if more_button:
                await more_button.scroll_into_view()
                await more_button.click()
                more_button_clicked=True
                await human_sleep(1, 2) 
                break
            
    except Exception as e:
        log.error(f"more button error {e}", exc_info=True)
        more_button=None
        more_button_clicked=False
 
    # get about the job: text of the first expandable-text-box span in the job details panel (div SemanticJobDetails)
    # some jobs also have "Requirements added by the job poster": <p> tags next to an <hr>, joined at the end
    about_the_job = None
    # short about the job doesn't need to click on more button
    try:
        for i in range(3):
            about_the_job = await tab.evaluate("""
            (() => {
                const panel = document.querySelector('div[data-sdui-screen="com.linkedin.sdui.flagshipnav.jobs.SemanticJobDetails"]');
                const box = panel?.querySelector('span[data-testid="expandable-text-box"]');
                if (!box) return null;

                const texts = [box.innerText.trim()];

                // other sections can have an <hr> too, so only take the one with the requirements title
                for (const hr of panel.querySelectorAll('hr[role="presentation"]')) {
                    const paras = Array.from(hr.closest('div').children)
                        .filter(el => el.tagName === 'P')
                        .map(el => el.innerText.trim());
                    if (paras.some(text => text.includes('Requirements added by the job poster'))) {
                        texts.push(...paras);
                        break;
                    }
                }

                return texts.filter(text => text.length > 0).join("\\n");
            })()
        """)

            if about_the_job:
                break
            
            await human_sleep(1,2)
                
    except Exception as e:
        log.error(f"about the job error {e}", exc_info=True)

    if not about_the_job:
        log.warning("job description is empty")
    
 
    return {
        # "job_url":         job_url,
        "company_name":    company_name,
        "company_avt_url": company_avt_url,
        "location":        location,
        "work_type": work_type,
        "salary_range": salary_range,
        "posted_time":     posted_time,
        "posted_date": posted_date.strftime("%Y-%m-%d %H:%M:%S") if posted_date else None,
        "job_description":   about_the_job,
        "scraped_at": pd.Timestamp.now(tz=TZ).isoformat(),
        "platform": "LinkedIn",
    }



async def main():
    count = await init_dedup("linkedin")
    log.info(f"Loaded {count} visited IDs")

    browser = await uc.start(
        headless=False,
        user_data_dir="f:/data_job_market_repo/user_profile/linkedin",
        browser_args=[
            "--lang=en-US",
            "--accept-lang=en,en-US",
            # "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
            "--disable-quic",  # HTTP/3 to LinkedIn often fails on this network; TCP was reliable in tests (12/2026)
        ],
        lang="en-US",
    )

    tab = browser.main_tab

    # go to job page
    await navigate(tab, JOBS_URL)
    await human_sleep(1.0, 4.0)
    if not await wait_until_reachable(tab, JOBS_URL):
        log.error(f"Stopped: {JOBS_URL} not reachable")
        browser.stop()
        return

    for i, keyword in enumerate(KEYWORDS): # enumarate -> index + list value
        keyword_start_time = time.time()

        # Long break every 10 keywords
        if i > 0 and i % 10 == 0:
            log.info(f"Taking long break after {i/10} keywords")
            await human_sleep(30, 90)

        keyword += " posted in the past 24 hours"
        log.info(f"Searching: {keyword}")
        # the previous keyword may have ended on an error page: get back to a page with a search box
        if not await wait_until_reachable(tab, JOBS_URL):
            log.warning(f"Skipping keyword '{keyword}': LinkedIn not reachable")
            continue
        success = await search_jobs(tab, keyword)
        if not success:
            log.warning(f"Search failed for keyword '{keyword}' due to search box not found, skipping")
            continue
        if not await wait_until_reachable(tab):  # the search loads a new page
            log.warning(f"Skipping keyword '{keyword}': results page not reachable")
            continue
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
                record = {}

                await container.scroll_into_view()
                await human_sleep(0.5, 2)
                
                try:
                    title_link = await container.query_selector('a[href*="/jobs/view/"]')
                    if title_link:
                        await title_link.click()
                    else:
                        await container.click()  # fallback

                    await human_sleep(4, 7)

                    # job url and job title: href and text of the first /jobs/view/ link on the page
                    # a.text is the first text only, a.text_all also has hidden icon text
                    job_url = None
                    job_title = None
                    a = await tab.select('a[href*="/jobs/view/"]', timeout=0)
                    if a:
                        job_url = a["href"]
                        job_title = a.text.strip() or None
                    if not job_url:
                        job_url = tab.url
                    job_url_normalized = await normalize_job_url(job_url)
                    match = re.search(r'/jobs/view/(\d+)', job_url_normalized)
                    id_extracted = match.group(1) if match else None
                except Exception as e:
                    log.error(f"Error getting job_url: {e}", exc_info=True)
                    continue
                
                try: # catch extreme errors not in scrape_job_details function (timeout, network error, etc.)
                    # check if url is scraped or not
                    if await is_visited(id_extracted):
                        log.info(f"Skip: {job_url_normalized}")
                        continue
                    else:
                        record['job_url'] = job_url_normalized
                        job_data = await scrape_job_details(tab, container)
                        if job_data is not None:
                            job_data['job_title'] = job_title
                            record.update(job_data)
                            with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                                f.flush()
                            log.info(f"Saved: {record['job_title']} @ {record['company_name']}")
                            await mark_visited(id_extracted)
                        else:
                            log.info(f"job_data is None {job_url_normalized}")
                            
                except Exception as e:
                    log.error(f"Error scraping job: {e}", exc_info=True)
                    log.info(job_url_normalized)

                await human_sleep(1.0, 2.5)

            log.info(f"Page {page_num} done in {time.time() - page_start_time:.1f}s")

            # next button, if there is none of it (no more jobs) --> break
            try:
                next_btn = await tab.select('button[data-testid="pagination-controls-next-button-visible"]', timeout=0)

                if next_btn:
                    await next_btn.scroll_into_view()
                    await human_sleep(0.5, 0.75)
                    await next_btn.click()
                    await human_sleep(2, 5)
                    if not await wait_until_reachable(tab):
                        log.warning(f"Next page not reachable, moving on from keyword '{keyword}'")
                        break
                    await wait_for_cloudflare(tab)
                    page_num += 1
                else:
                    log.info("No more pages for this keyword.")
                    break
            except Exception as e:
                log.error(f"next button error {e}", exc_info=True)
                break
                

        log.info(f"Keyword '{keyword}' done in {time.time() - keyword_start_time:.1f}s")

    log.info(f"Script finished in {time.time() - script_start_time:.1f}s")
    browser.stop()


# async def test():
#     browser = await uc.start(
#             headless=False,
#             user_data_dir="f:/data_job_market_repo/user_profile/linkedin",
#             browser_args=[
#                 "--lang=en-US",
#                 "--accept-lang=en,en-US",
#                 # "--disable-blink-features=AutomationControlled",
#                 "--password-store=basic",
#                 "--disable-save-password-bubble",
#                 "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
#                 "--disable-backgrounding-occluded-windows",  # still render when minimized
#                 "--disable-renderer-backgrounding", # still render when on another tab
#             ],
#             lang="en-US",
#         )
#     record={}

#     tab = browser.main_tab
    
#     await tab.get("https://www.linkedin.com/jobs/")
#     await human_sleep(1.0, 4.0)

#     await search_jobs(tab, 'data-analyst')

#     while 1:
#         all_containers = await tab.select_all('[componentkey^="job-card-component-ref-"]') # found all job containers on a page using job-card-component-ref-{job_id}
            
#         for idx, container in enumerate(all_containers):
#             print(f"Scraping job {idx + 1}/{len(all_containers)}...")
#             record = {}
#             await container.scroll_into_view()
#             await human_sleep(0.5, 2)
            
#             title_link = await container.query_selector('a[href*="/jobs/view/"]')
#             if title_link:
#                 await title_link.click()
#             else:
#                 await container.click()  # fallback

#             await human_sleep(4, 7)

#             job_url = None
#             # get job_url first to check
#             a = await tab.select('a[href*="/jobs/view/"]', timeout=0)
#             if a:
#                 job_url = a["href"]
#             if not job_url:
#                 job_url = tab.url
#             job_url_normalized = await normalize_job_url(job_url)
#             match = re.search(r'/jobs/view/(\d+)', job_url_normalized)
#             id_extracted = match.group(1) if match else None
            
#             try: # catch extreme errors not in scrape_job_details function (timeout, network error, etc.)
#                 # check if url is scraped or not
#                 if await is_visited(id_extracted):
#                     print(f"Skip: {job_url_normalized}")
#                     continue
#                 else:
#                     record['job_url'] = job_url_normalized
#                     job_data = await scrape_job_details(tab, container)
#                     if job_data is not None:
#                         record.update(job_data)
#                         with open('f:/data_job_market_repo/test/linkedin/raw_data/linkedin_test_data_20260628.jsonl', "a", encoding="utf-8") as f:
#                             f.write(json.dumps(record, ensure_ascii=False) + "\n")
#                             f.flush()
#                         print(f"Saved: {record['job_title']} @ {record['company_name']}")
#                         await mark_visited(id_extracted)
#                     else:
#                         print(f"job_data is None {job_url_normalized}")
            
#             except Exception as e:
#                 print(f"Error scraping job: {e}")
#                 print(job_url_normalized)
    

if __name__ == '__main__':
    uc.loop().run_until_complete(run_with_time_limit(main(), CRAWL_RUNTIME, log))
    # uc.loop().run_until_complete(test())