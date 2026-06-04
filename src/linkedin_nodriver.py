import nodriver as uc
import asyncio
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import SEARCH_KEYWORDS as KEYWORDS
from dotenv import load_dotenv
load_dotenv()
from datetime import datetime, timedelta
import random
import numpy as np
import time
script_start_time = time.time()
import logging
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

LINKEDIN_EMAIL    = os.getenv("LINKEDIN_EMAIL")
LINKEDIN_PASSWORD = os.getenv("LINKEDIN_PASSWORD")
BASE_DIR          = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OUTPUT_DIR  = os.path.join(BASE_DIR, "test/linkedin/raw_data")
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "linkedin_test_data.jsonl")

LOG_DIR  = os.path.join(BASE_DIR, "test/linkedin/logs")
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, f"linkedin_{timestamp}.log")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%d/%m/%Y %H:%M:%S",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8")],
)
log = logging.getLogger()

COOKIES_FILE = os.path.join(BASE_DIR, "linkedin_cookies.json")
current_date = datetime.now()

async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)


# async def wait_for_cloudflare(tab, timeout=30):
#     log.info("Waiting for Cloudflare / LinkedIn challenge...")
#     for _ in range(timeout):
#         content = await tab.get_content()
#         if "Just a moment" not in content and "Verify you are human" not in content:
#             log.info("Challenge cleared.")
#             return True
#         await asyncio.sleep(1)
#     log.warning("Challenge timed out.")
#     return False

    


async def dismiss_popup(tab):
    dismiss_texts = [
        "Dismiss",
        "Close",
        "No thanks",
        "Skip",
        "Not now",
        "Maybe later",
    ]
    for label in dismiss_texts:
        try:
            btn = await tab.find(label, timeout=2)
            if btn:
                await btn.click()
                log.info(f"Dismissed popup: '{label}'")
                await asyncio.sleep(0.8)
                return
        except Exception:
            pass

async def search_jobs(tab, keyword):
    log.info(f"Đang mở trang Jobs để tìm từ khóa: {keyword}...")
    await tab.get("https://www.linkedin.com/jobs/")
    
    # Chờ trang tải và tìm ô search
    await asyncio.sleep(random.uniform(2, 4))
    
    # Dùng JS để nhập liệu và trigger search an toàn hơn
    search_success = await tab.evaluate(f"""
        (() => {{
            const searchBox = document.querySelector('input.jobs-search-box__keyboard-text-input') || 
                              document.querySelector('input[aria-label="Search jobs"]');
            if (searchBox) {{
                searchBox.value = "{keyword}";
                // Kích hoạt event input để React/LinkedIn nhận diện thay đổi
                searchBox.dispatchEvent(new Event('input', {{ bubbles: true }}));
                
                // Nhấn Enter
                const enterEvent = new KeyboardEvent('keydown', {{
                    key: 'Enter',
                    code: 'Enter',
                    keyCode: 13,
                    which: 13,
                    bubbles: true
                }});
                searchBox.dispatchEvent(enterEvent);
                return true;
            }}
            return false;
        }})()
    """)
    
    if search_success:
        log.info("Đã submit từ khóa, đang chờ kết quả...")
        await human_sleep(3.0, 5.0)
    else:
        log.error("Không tìm thấy thanh tìm kiếm!")

async def click_job_card(tab, index):
    # Trả về True nếu click thành công để tiếp tục scrape_job, ngược lại False
    clicked = await tab.evaluate(f"""
        (() => {{
            const cards = document.querySelectorAll('li.jobs-search-results__list-item');
            if (cards && cards[{index}]) {{
                const card = cards[{index}];
                
                // Cuộn thẻ job vào giữa màn hình
                card.scrollIntoView({{behavior: 'smooth', block: 'center'}});
                
                // Tìm vùng có thể click (thường là thẻ a chứa title hoặc toàn bộ div bọc ngoài)
                const clickable = card.querySelector('.job-card-list__title') || 
                                  card.querySelector('.job-card-container--clickable');
                if (clickable) {{
                    clickable.click();
                    return true;
                }}
            }}
            return false;
        }})()
    """)
    
    if clicked:
        # Quan trọng: Đợi panel bên phải load thông tin xong sau khi click
        await asyncio.sleep(random.uniform(1.5, 3))
    
    return clicked

async def wait_for_job_panel(tab, timeout=15):
    """Wait until the right-side job detail panel is populated."""
    for _ in range(timeout):
        try:
            title_el = await tab.select(".job-details-jobs-unified-top-card__job-title")
            if title_el and title_el.text and title_el.text.strip():
                return True
        except Exception:
            pass
        await asyncio.sleep(1)
    return False


async def scrape_job_details(tab):
    job_data = await tab.evaluate("""
        (() => {
            let data = {
                location: null,
                posted_time: null,
                work_type: null
            };

            // 1. Lấy Location và Posted Time
            // Chúng thường nằm chung trong 1 thẻ div mô tả chính, ngăn cách bởi dấu chấm '·'
            const primaryDesc = document.querySelector('.job-details-jobs-unified-top-card__primary-description');
            if (primaryDesc) {
                // Lấy toàn bộ text, xóa khoảng trắng thừa
                const fullText = primaryDesc.textContent.replace(/\\s+/g, ' ').trim();
                const parts = fullText.split('·').map(p => p.trim());
                
                // Phần tử đầu tiên thường là Location (vd: "Da Nang, Da Nang, Vietnam")
                if (parts.length > 0) data.location = parts[0];
                
                // Tìm phần tử chứa thông tin thời gian
                const timePart = parts.find(p => p.match(/\\d+/)); // Tìm chuỗi có chứa số (vd: 2 tuần trước, 3 days ago)
                if (timePart) data.posted_time = timePart;
            }

            // 2. Lấy Work Type (On-site, Remote, Hybrid)
            // Nằm trong các thẻ li có class job-insight
            const insightItems = document.querySelectorAll('.job-details-jobs-unified-top-card__job-insight span');
            let insightTexts = Array.from(insightItems).map(el => el.textContent.trim());
            
            const workTypes = ['On-site', 'Remote', 'Hybrid', 'Từ xa', 'Tại chỗ', 'Kết hợp'];
            data.work_type = insightTexts.find(text => 
                workTypes.some(wt => text.toLowerCase().includes(wt.toLowerCase()))
            ) || "Không xác định";

            return data;
        })()
    """)
    
    return job_data




async def main():
    browser = await uc.start(
        headless=False,
        user_data_dir = "f:/data_job_market_repo/user_profile/linkedin",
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

    # tab = await authenticate(browser)
    tab = browser.main_tab

    seen_job_ids = set()  # de-duplicate across pages / keywords

    for i, keyword in enumerate(KEYWORDS):
        keyword_start_time = time.time()

        # Long break every 10 keywords
        if i > 0 and i % 10 == 0:
            wait = random.uniform(30, 90)
            log.info(f"Long break: {wait:.0f}s")
            await asyncio.sleep(wait)

        # Build search URL
        # geoId 104195383 = Vietnam; remove or change as needed
        search_url = (
            f"https://www.linkedin.com/jobs/search/"
            f"?keywords={keyword.replace(' ', '%20')}"
            f"&location=Vietnam"
            f"&geoId=104195383"
            # f"&f_TPR=r2592000"   # posted in last 30 days
            f"&start=0"
        )
        log.info(f"Searching: {keyword}")
        await tab.get(search_url)
        await wait_for_cloudflare(tab)
        await human_sleep(2, 4)
        await dismiss_popup(tab)

        page_num = 1

        while True:
            page_start_time = time.time()
            log.info(f"Page {page_num} for keyword: '{keyword}'")

            # Give the job list a moment to render
            await human_sleep(1.5, 3.0)

            job_cards = await tab.select_all(
                'li.jobs-search-results__list-item, '
                'li.scaffold-layout__list-item'
            )
            log.info(f"Found {len(job_cards)} job cards on page {page_num}")

            if not job_cards:
                log.info("No job cards found — stopping pagination for this keyword.")
                break

            for idx, card in enumerate(job_cards):
                log.info(f"Scraping job {idx + 1}/{len(job_cards)}...")

                # Extract job id from data attribute to deduplicate
                job_id = await tab.evaluate(
                    f"""
                    (() => {{
                        const cards = document.querySelectorAll(
                            'li.jobs-search-results__list-item, li.scaffold-layout__list-item'
                        );
                        const card = cards[{idx}];
                        if (!card) return null;
                        return card.getAttribute('data-occludable-job-id') ||
                               card.querySelector('a[href*="/jobs/view/"]')?.href || null;
                    }})()
                    """
                )

                if job_id and job_id in seen_job_ids:
                    log.info(f"Duplicate job (id: {job_id}), skipping.")
                    continue
                if job_id:
                    seen_job_ids.add(job_id)

                await card.scroll_into_view()
                await asyncio.sleep(0.5)
                await card.click()
                await human_sleep(1.5, 3.0)
                await dismiss_popup(tab)

                loaded = await wait_for_job_panel(tab)
                if not loaded:
                    log.info("Job panel did not load, skipping.")
                    continue

                # Scroll the right panel to bottom then back (lazy-load + human-like)
                await tab.evaluate("""
                    (() => {
                        const panel =
                            document.querySelector('.jobs-search__job-details--wrapper') ||
                            document.querySelector('.job-details-jobs-unified-top-card__container--two-pane');
                        if (panel) panel.scrollTo({ top: panel.scrollHeight, behavior: 'smooth' });
                    })()
                """)
                await asyncio.sleep(2)
                await tab.evaluate("""
                    (() => {
                        const panel =
                            document.querySelector('.jobs-search__job-details--wrapper') ||
                            document.querySelector('.job-details-jobs-unified-top-card__container--two-pane');
                        if (panel) panel.scrollTo({ top: 0, behavior: 'smooth' });
                    })()
                """)

                try:
                    job_data = await scrape_job(tab)
                    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                        f.flush()
                    log.info(f"Saved: {job_data['title']} @ {job_data['company_name']}")
                except Exception as e:
                    log.info(f"Error scraping job: {e}")

                await human_sleep(1.0, 2.5)

            log.info(f"Page {page_num} done in {time.time() - page_start_time:.1f}s")

            # ── Pagination ────────────────────────────
            next_btn = await tab.evaluate("""
                (() => {
                    // aria-label="View next page" button
                    const btn = document.querySelector('button[aria-label="View next page"]');
                    return btn && !btn.disabled ? true : false;
                })()
            """)

            if next_btn:
                log.info("Going to next page...")
                btn_el = await tab.select('button[aria-label="View next page"]')
                if btn_el:
                    await btn_el.scroll_into_view()
                    await asyncio.sleep(0.5)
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