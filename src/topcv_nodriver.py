import nodriver as uc
import asyncio
import json
import os
import random
import time
import logging
import math
import numpy as np
from datetime import datetime
from urllib.parse import urlparse, urlencode, parse_qs, urlunparse
from html.parser import HTMLParser
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # find config.py in root dir
from config import SEARCH_KEYWORDS as KEYWORDS

timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
script_start_time = time.time()

OUTPUT_DIR = "f:/data_job_market_repo/test/topcv/raw_data"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"topcv_test_data_{timestamp}.jsonl")

LOG_DIR = "f:/data_job_market_repo/test/topcv/logs"
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, f"topcv_{timestamp}.log")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%d/%m/%Y %H:%M:%S",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ]
)
log = logging.getLogger()


# strip paremeters in links
def clean_url(url: str) -> str:
    parsed = urlparse(url) # split the url into its components
    return urlunparse(parsed._replace(query="", fragment=""))
    '''
    https://www.topcv.vn/viec-lam/python-developer/123456.html?ta_source=search&sr_id=abc%2Fxyz#top (input)
    https://www.topcv.vn/viec-lam/python-developer/123456.html (output)
    '''


async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)


async def wait_for_cloudflare(tab, timeout=30):
    log.info("Waiting for Cloudflare to clear...")
    for _ in range(timeout):
        content = await tab.get_content()
        if "Just a moment" not in content and "Verify you are human" not in content:
            log.info("Cloudflare cleared!")
            return True
        await asyncio.sleep(1)
    log.warning("Cloudflare challenge timed out.")
    return False


async def dismiss_popup(tab):
    # (text_to_find, log_label)
    DISMISS_TEXTS = [
        ("Bỏ qua",        "rating/skip popup"),
        ("Nhắc tôi sau",  "CV upload popup"),
        ("Đồng ý",        "cookie/consent popup"),
        ("Không, cảm ơn", "upsell popup"),
        ("Đóng",          "generic close popup"),
    ]

    for attempt in range(2):
        dismissed_any = False

        # find for text-based buttons
        for text, label in DISMISS_TEXTS:
            try:
                btn = await tab.find(text, timeout=3)
                if btn:
                    await btn.click()
                    log.info(f"Dismissed [{label}] (attempt {attempt+1})")
                    await asyncio.sleep(0.8)
                    dismissed_any = True
                    break   # sau mỗi click, restart vòng lặp attempt
            except Exception:
                continue

        # if no text-based buttons, find for icon-based buttons (x)
        if not dismissed_any:
            try:
                closed = await tab.evaluate("""
                    (() => {
                        const selectors = [
                            // TopCV "Lời mời cơ hội nghề nghiệp" popup
                            '.job-invitation-modal .close',
                            '.job-invitation-modal button.close',
                            '.modal-job-invitation .close',
                            '[class*="invitation"] .close',
                            '[class*="invitation"] button[class*="close"]',
                            // Generic Bootstrap / custom modal close
                            '.modal .btn-close',
                            '.modal button[aria-label="Close"]',
                            '.modal .close',
                            '.popup .btn-close',
                            '.popup button[aria-label="Close"]',
                            '.popup .close',
                            '[class*="modal"] button[class*="close"]',
                            '[class*="popup"] button[class*="close"]',
                            // Last resort: click any x buttons visible
                            'button.close:not([style*="display:none"])',
                        ];
                        for (const sel of selectors) {
                            const btn = document.querySelector(sel);
                            // only click visible elements
                            if (btn && btn.offsetParent !== null) {
                                btn.click();
                                return sel;
                            }
                        }
                        return null;
                    })()
                """)
                if closed:
                    log.info(f"Dismissed fallback close button [{closed}] (attempt {attempt+1})")
                    await asyncio.sleep(0.8)
                    dismissed_any = True
            except Exception:
                pass

        # if find none of both cases, break the loop
        if not dismissed_any:
            break


# helper function to get text of an element
async def get_text(tab, selector):
    try:
        el = await tab.select(selector)
        if el is None:
            return None
        return el.text.strip() if el.text else None
    except Exception:
        return None


# helper function to get a list of texts of many elements
async def get_texts(tab, selector):
    try:
        els = await tab.select_all(selector)
        if not els:
            return []
        return [e.text.strip() for e in els if e.text and e.text.strip()]
    except Exception:
        return []


# use JS to het inner text of complex components
async def get_innertext(tab, js_selector):
    try:
        result = await tab.evaluate(f"""
            (() => {{
                const el = document.querySelector('{js_selector}');
                if (!el) return null;
                return el.innerText.trim();
            }})()
        """)
        return result if result else None
    except Exception:
        return None


# scrape a single job posting page page
async def scrape_job_page(tab, url):
    class _StripHTML(HTMLParser):
        def __init__(self):
            super().__init__()
            self._parts = []
        def handle_data(self, data):
            self._parts.append(data)
        def get_text(self):
            return " ".join(p.strip() for p in self._parts if p.strip())
 
    def strip_html(html_str: str) -> str:
        if not html_str:
            return ""
        p = _StripHTML()
        p.feed(html_str)
        return p.get_text()
 
    # extract information from LD+JSON (core)
    ld_raw = await tab.evaluate("""
        (() => {
            const el = document.querySelector('script[type="application/ld+json"]');
            return el ? el.textContent : null;
        })()
    """)
 
    ld = {}
    if ld_raw:
        try:
            ld = json.loads(ld_raw)
        except Exception:
            log.warning(f"Failed to parse JSON-LD at {url}")
 
    job_title = ld.get("title") or None
 
    try:
        salary_range = ld["baseSalary"]["value"]["value"]
    except (KeyError, TypeError):
        salary_range = None
 
    try:
        addr = ld["jobLocation"]["address"]
        parts = [
            addr.get("streetAddress", ""),
            addr.get("addressLocality", ""),
            addr.get("addressRegion", ""),
        ]
        location = ", ".join(p for p in parts if p) or None
    except (KeyError, TypeError):
        location = None
 
    # get YoE by parsing monthsOfExperience in LD+JSON
    try:
        months = ld["experienceRequirements"]["monthsOfExperience"]
        years_of_experience = str(math.ceil(months / 12)) if months else None
    except (KeyError, TypeError):
        years_of_experience = None
 
    position = ld.get("occupationalCategory") or None
 
    industry = ld.get("industry") or None
 
    date_posted = ld.get("datePosted", "")
    if date_posted:
        try:
            from datetime import datetime as _dt
            posted_date = _dt.fromisoformat(date_posted).strftime("%d/%m/%Y")
        except Exception:
            posted_date = date_posted[:10] 
    else:
        posted_date = None
 

    ld_description_html = ld.get("description", "")
 
    def extract_section(html: str, heading: str) -> str:
        import re
        pattern = rf'<h2[^>]*>{re.escape(heading)}<\/h2>(.*?)(?=<h2|$)'
        m = re.search(pattern, html, re.DOTALL | re.IGNORECASE)
        return strip_html(m.group(1)) if m else ""
 
    job_description  = extract_section(ld_description_html, "Mô tả công việc") or None
    job_requirements = extract_section(ld_description_html, "Yêu cầu ứng viên") or None
 
    benefits_html = ld.get("jobBenefits", "")
    if not benefits_html:
        benefits_html = extract_section(ld_description_html, "Quyền lợi được hưởng")
 
    import re as _re
    li_items = _re.findall(r'<li[^>]*>(.*?)<\/li>', benefits_html, _re.DOTALL)
    if li_items:
        benefits = [strip_html(li).strip() for li in li_items if strip_html(li).strip()]
    else:
        benefits = [strip_html(benefits_html)] if benefits_html else []
 
    skills_str = ld.get("skills", "")
    skills = [s.strip() for s in skills_str.split(",") if s.strip()] if skills_str else []
 
    general_information = await get_texts(tab, '.job-tags__group-list-tag-scroll .item')
 
    try:
        company_name = ld["hiringOrganization"].get("name") or None
    except (KeyError, TypeError):
        company_name = None
    # try:
    #     company_url = ld["hiringOrganization"].get("sameAs") or None
    # except (KeyError, TypeError):
    #     company_url = None
 
    # employer_overview = ld.get("employerOverview") or None
    
    # total openings = number of people company wants to hire
    try:
        total_openings = int(ld["totalJobOpenings"]) if ld.get("totalJobOpenings") else None
    except (ValueError, TypeError):
        total_openings = None
 
    # try:
    #     currency = ld["baseSalary"]["value"]["currency"] or None
    # except (KeyError, TypeError):
    #     currency = None
 
    # due date
    valid_through = ld.get("validThrough", "")
    if valid_through:
        try:
            from datetime import datetime as _dt
            dt = _dt.fromisoformat(valid_through)
            due_date = dt.strftime("%d/%m/%Y")
        except Exception:
            due_date = valid_through[:10]
    else:
        due_date = None
 
    # get text by label
    async def get_by_label(label_text: str) -> str | None:
        return await tab.evaluate(f"""
            (() => {{
                // find nodes that match the label
                const walker = document.createTreeWalker(
                    document.body,
                    NodeFilter.SHOW_ELEMENT,
                    null
                );
                while (walker.nextNode()) {{
                    const el = walker.currentNode;
                    if (el.children.length <= 1 &&
                        el.innerText &&
                        el.innerText.trim() === '{label_text}') {{
                        // try nextElementSibling
                        const sib = el.nextElementSibling;
                        if (sib) return sib.innerText.replace(/\\s+/g, ' ').trim();
                        // search parent node, if none then try sibling of parent node
                        const parentSib = el.parentElement?.nextElementSibling;
                        if (parentSib) return parentSib.innerText.replace(/\\s+/g, ' ').trim();
                    }}
                }}
                return null;
            }})()
        """)
 
    if not position:
        position = await get_by_label("Cấp bậc")
 
    degree = await get_by_label("Học vấn")
 
    if not job_title:
        job_title = await tab.evaluate("""
            (() => {
                const el = document.querySelector('h1, h2.job-detail__info--title');
                return el ? el.innerText.replace(/\\s+/g, ' ').trim() : null;
            })()
        """)
 
    if not salary_range:
        salary_range = await get_by_label("Mức lương") or \
                       await get_text(tab, '.section-salary .job-detail__info--section-content-value')
 
    if not location:
        loc_short = await get_by_label("Địa điểm") or \
                    await get_by_label("Địa điểm làm việc")
        location = loc_short
 
    if not years_of_experience:
        yoe_raw = await get_by_label("Kinh nghiệm")
        years_of_experience = yoe_raw.split()[0] if yoe_raw else None
 
    if not due_date:
        due_raw = await get_text(tab, '.job-detail__information-detail--actions-label')
        if due_raw:
            due_date = due_raw.strip().split()[-1]
        else:
            due_date = await tab.evaluate("""
                (() => {
                    const el = document.querySelector('.job-detail__info--deadline-date');
                    return el ? el.innerText.replace(/\\s+/g, ' ').trim() : null;
                })()
            """)
 
    return {
        "url": url,
        "job_title": job_title,
        "posted_date": posted_date,
        "industry": industry,
        "company_name": company_name,
        # "company_url": company_url,
        # "employer_overview": employer_overview,
        "total_openings": total_openings, 
        "salary_range": salary_range,
        # "currency": currency,
        "location": location,
        "years_of_experience": years_of_experience,
        "position": position,
        "degree": degree,
        "skills": skills,
        "general_information": general_information,
        "job_description": job_description,
        "job_requirements": job_requirements,
        "benefits": benefits,
        "due_date": due_date,
        "platform": "TopCV",
    }
    
    
async def scrape_listing_page(tab, keyword):

    # scroll to the end of listing page to trigger lazy loading
    await tab.evaluate("window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' })")
    await asyncio.sleep(1.5)
    await tab.evaluate("window.scrollTo({ top: 0, behavior: 'smooth' })")
    await asyncio.sleep(0.5)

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
    except Exception:
        return None


async def main():
    browser = await uc.start(
        headless=False,
        browser_args=[
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-features=PasswordLeakDetection,PasswordManagerOnboarding,AutofillEnableAccountWalletStorage",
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

        while current_url:
            await tab.get(current_url)
            await wait_for_cloudflare(tab)
            await human_sleep(2, 4)
            await dismiss_popup(tab)

            job_urls = await scrape_listing_page(tab, keyword)

            if not job_urls:
                log.info(f"[{keyword}] No jobs found at {current_url}")
                break

            for idx, job_url in enumerate(job_urls):
                job_url = clean_url(job_url)

                log.info(f"[{keyword}] Scraping job {idx+1}/{len(job_urls)}: {job_url}")

                try:
                    await tab.get(job_url)
                    await wait_for_cloudflare(tab)
                    await human_sleep(1.5, 3.5)
                    await dismiss_popup(tab)

                    # trigger lazy load
                    await tab.evaluate("window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' })")
                    await asyncio.sleep(1.5)
                    await tab.evaluate("window.scrollTo({ top: 0, behavior: 'smooth' })")
                    await asyncio.sleep(0.5)

                    job_data = await scrape_job_page(tab, job_url)

                    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(job_data, ensure_ascii=False) + "\n")
                        f.flush()
                    log.info(f"[{keyword}] Saved: {job_data['job_title']}")

                except Exception as e:
                    log.warning(f"[{keyword}] Error scraping {job_url}: {e}")

                await human_sleep(1.0, 2.5)


            await tab.get(current_url)
            await wait_for_cloudflare(tab)
            await human_sleep(1.5, 3.0)

            next_url = await get_next_page_url(tab)
            if next_url:
                log.info(f"[{keyword}] Going to next page: {next_url}")
                current_url = next_url
            else:
                log.info(f"[{keyword}] No more pages.")
                break

        log.info(f"[{keyword}] Done in {time.time() - keyword_start_time:.1f}s")

    log.info(f"Script finished in {time.time() - script_start_time:.1f}s")
    browser.stop()


uc.loop().run_until_complete(main())