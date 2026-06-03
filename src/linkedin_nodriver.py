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


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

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
        await asyncio.sleep(1)
    log.warning("Challenge timed out.")
    return False


async def dismiss_popup(tab):
    """Dismiss any modal / overlay that may block clicks."""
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


# ─────────────────────────────────────────────
# Cookie helpers
# ─────────────────────────────────────────────

async def save_cookies(tab):
    try:
        cookies = await tab.browser.cookies.get_all()
        data = [
            {
                "name":     c.name,
                "value":    c.value,
                "domain":   c.domain,
                "path":     c.path,
                "secure":   c.secure,
                "httpOnly": c.http_only,
                "sameSite": c.same_site,
            }
            for c in cookies
        ]
        with open(COOKIES_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        log.info(f"Saved {len(data)} cookies → {COOKIES_FILE}")
    except Exception as e:
        log.warning(f"Could not save cookies: {e}")


async def load_cookies(tab):
    if not os.path.exists(COOKIES_FILE):
        return False
    try:
        with open(COOKIES_FILE, "r", encoding="utf-8") as f:
            cookies = json.load(f)
        for c in cookies:
            await tab.browser.cookies.set_all([c])
        log.info(f"Loaded {len(cookies)} cookies from {COOKIES_FILE}")
        return True
    except Exception as e:
        log.warning(f"Could not load cookies: {e}")
        return False


async def is_logged_in(tab):
    """Navigate to feed; if redirected to login page we are NOT logged in."""
    await tab.get("https://www.linkedin.com/feed/")
    await asyncio.sleep(3)
    return "feed" in tab.url


# ─────────────────────────────────────────────
# Auth
# ─────────────────────────────────────────────

async def _wait_for_selector(tab, selectors, timeout=20, label="element"):
    """
    Poll until one of the CSS selectors matches an element.
    Returns the first element found, or raises RuntimeError on timeout.
    Language-agnostic: never relies on visible text or localised attributes.
    """
    if isinstance(selectors, str):
        selectors = [selectors]
    for _ in range(timeout):
        for sel in selectors:
            try:
                el = await tab.select(sel)
                if el:
                    return el
            except Exception:
                pass
        await asyncio.sleep(1)
    raise RuntimeError(
        f"Timed out waiting for {label} after {timeout}s. "
        f"Tried selectors: {selectors}"
    )


async def login_with_credentials(tab):
    log.info("Logging in with email/password...")
    await tab.get("https://www.linkedin.com/login")
    await wait_for_cloudflare(tab)
    await human_sleep(2, 4)

    # ——— Wait for the login form to be present in the DOM ————————
    # Selectors are intentionally language-agnostic: utilizing
    # legacy attributes and stable browser-autofill attributes.
    email_input = await _wait_for_selector(
        tab,
        [
            "input[name='session_key']",
            "#username",
            "input[autocomplete='username']"
        ],
        timeout=20,
        label="email input",
    )
    await email_input.clear_input()
    await email_input.send_keys(LINKEDIN_EMAIL)
    log.info("Filled email field.")

    password_input = await _wait_for_selector(
        tab,
        [
            "input[name='session_password']",
            "#password",
            "input[type='password']",
            "input[autocomplete='current-password']"
        ],
        timeout=10,
        label="password input",
    )
    await password_input.clear_input()
    await password_input.send_keys(LINKEDIN_PASSWORD)
    log.info("Filled password field.")

    await human_sleep(1, 2)

    # ——— Submit the form ————————
    # The new React DOM uses standard <button type="button"> outside of a <form> tag.
    # We use a mix of classic attributes, XPath text targets, and localized fallbacks.
    try:
        submit_btn = await _wait_for_selector(
            tab,
            [
                "button[data-litms-control-urn*='login-submit']",  # Classic legacy
                "form button[type='submit']",                      # Classic form
                "button[type='submit']",                           # Classic fallback
                "//button[contains(., 'Sign in')]",                # New DOM (English)
                "//button[contains(., 'Đăng nhập')]"               # New DOM (Vietnamese)
            ],
            timeout=10,
            label="submit button",
        )
        await submit_btn.click()
    except Exception as e:
        log.warning("Submit button not found via selectors, attempting ENTER key fallback...")
        # The ultimate language/DOM-agnostic fallback: sending the ENTER key 
        # directly to the active password input.
        await password_input.send_keys('\n')

    await tab.wait()
    await human_sleep(3, 5)

    # LinkedIn sometimes shows a CAPTCHA / security check here — just wait
    await wait_for_cloudflare(tab)

    if "feed" in tab.url or "checkpoint" not in tab.url:
        log.info(f"Login successful. URL: {tab.url}")
        await save_cookies(tab)
        return True
        
    log.warning(f"Login may have failed. URL: {tab.url}")
    return False

async def authenticate(browser):
    """
    Try cookie auth first; fall back to email/password.
    Returns the main tab after successful auth.
    """
    tab = browser.main_tab

    # 1. Try loading saved cookies
    if os.path.exists(COOKIES_FILE):
        loaded = await load_cookies(tab)
        if loaded:
            logged_in = await is_logged_in(tab)
            if logged_in:
                log.info("Cookie login succeeded.")
                return tab
            else:
                log.info("Cookie login failed (expired?). Falling back to credentials.")

    # 2. Fall back to email/password
    success = await login_with_credentials(tab)
    if not success:
        raise RuntimeError("LinkedIn authentication failed. Check credentials or handle CAPTCHA manually.")

    return tab


# ─────────────────────────────────────────────
# Wait helpers
# ─────────────────────────────────────────────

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


# ─────────────────────────────────────────────
# Scrape a single job from the right panel
# ─────────────────────────────────────────────

async def scrape_job(tab):
    async def text(selector):
        try:
            el = await tab.select(selector)
            return el.text.strip() if el and el.text else None
        except Exception:
            return None

    async def texts(selector):
        try:
            els = await tab.select_all(selector)
            return [e.text.strip() for e in els if e.text and e.text.strip()] if els else []
        except Exception:
            return []

    async def attr(selector, attribute):
        try:
            el = await tab.select(selector)
            return el.attrs.get(attribute) if el else None
        except Exception:
            return None

    # ── Job URL ──────────────────────────────
    job_url = await tab.evaluate("""
        (() => {
            const canonical = document.querySelector('link[rel="canonical"]');
            if (canonical) return canonical.href;
            const a = document.querySelector('a[href*="/jobs/view/"]');
            return a ? a.href : window.location.href;
        })()
    """)

    # ── Title ────────────────────────────────
    title = await text(".job-details-jobs-unified-top-card__job-title")
    if not title:
        title = await text("h1.t-24")

    # ── Company ──────────────────────────────
    company_name = await text(".job-details-jobs-unified-top-card__company-name")
    if not company_name:
        company_name = await text(".jobs-unified-top-card__company-name")

    # ── Location ─────────────────────────────
    location = await text(".job-details-jobs-unified-top-card__bullet")
    if not location:
        location = await text(".jobs-unified-top-card__bullet")

    # ── Posted date ───────────────────────────
    posted_raw = await text(".job-details-jobs-unified-top-card__primary-description-without-tagline span[class*='posted']")
    if not posted_raw:
        posted_raw = await tab.evaluate("""
            (() => {
                const spans = document.querySelectorAll(
                    '.job-details-jobs-unified-top-card__primary-description-without-tagline span'
                );
                for (const s of spans) {
                    const t = s.innerText.trim();
                    if (t.includes('ago') || t.includes('hour') || t.includes('day') || t.includes('week') || t.includes('month')) return t;
                }
                return null;
            })()
        """)

    posted_date = current_date.strftime("%d/%m/%Y")  # fallback
    if posted_raw:
        try:
            parts = posted_raw.lower().split()
            amount = int(parts[0])
            if "hour" in posted_raw:
                posted_date = (current_date - timedelta(hours=amount)).strftime("%d/%m/%Y")
            elif "day" in posted_raw:
                posted_date = (current_date - timedelta(days=amount)).strftime("%d/%m/%Y")
            elif "week" in posted_raw:
                posted_date = (current_date - timedelta(weeks=amount)).strftime("%d/%m/%Y")
            elif "month" in posted_raw:
                posted_date = (current_date - timedelta(days=amount * 30)).strftime("%d/%m/%Y")
        except Exception:
            pass

    # ── Work type / Workplace type ────────────────
    # LinkedIn shows "On-site / Remote / Hybrid" in the workplace type badge
    work_type = await tab.evaluate("""
        (() => {
            const items = document.querySelectorAll(
                '.job-details-jobs-unified-top-card__job-insight span, ' +
                '.jobs-unified-top-card__workplace-type'
            );
            for (const el of items) {
                const t = el.innerText.trim();
                if (['On-site','Remote','Hybrid'].some(k => t.includes(k))) return t;
            }
            return null;
        })()
    """)

    # ── Salary ───────────────────────────────
    salary = await tab.evaluate("""
        (() => {
            const items = document.querySelectorAll(
                '.job-details-jobs-unified-top-card__job-insight span, ' +
                '.jobs-unified-top-card__salary-info'
            );
            for (const el of items) {
                const t = el.innerText.trim();
                if (t.includes('$') || t.includes('₫') || t.includes('/yr') || t.includes('/mo') || t.includes('year') || t.includes('month')) return t;
            }
            return null;
        })()
    """)

    # ── Criteria (seniority, employment type, job function, industries) ──
    # LinkedIn lists these in .jobs-unified-top-card__job-insight or description criteria section
    criteria = await tab.evaluate("""
        (() => {
            const result = { seniority: null, employment_type: null, job_function: null, industries: null };
            const sections = document.querySelectorAll(
                'li.job-details-jobs-unified-top-card__job-insight, ' +
                '.description__job-criteria-item'
            );
            sections.forEach(sec => {
                const header = sec.querySelector('h3, span[class*="subheading"]');
                const value  = sec.querySelector('span[class*="text"], p');
                if (!header || !value) return;
                const h = header.innerText.trim().toLowerCase();
                const v = value.innerText.trim();
                if (h.includes('seniority'))       result.seniority       = v;
                else if (h.includes('employment')) result.employment_type = v;
                else if (h.includes('function'))   result.job_function    = v;
                else if (h.includes('industries') || h.includes('industry')) result.industries = v;
            });
            return result;
        })()
    """)

    seniority_level  = criteria.get("seniority")   if criteria else None
    employment_type  = criteria.get("employment_type") if criteria else None
    job_function     = criteria.get("job_function") if criteria else None
    industries       = criteria.get("industries")   if criteria else None

    # ── Skills ───────────────────────────────
    # LinkedIn shows "Skills: Python, SQL …" in a section; also try the tag pills
    skill_list = await tab.evaluate("""
        (() => {
            // Try the "Skills: X · Y · Z" insight line first
            const insights = document.querySelectorAll(
                '.job-details-jobs-unified-top-card__job-insight span, ' +
                '.jobs-unified-top-card__job-insight-view-model-secondary'
            );
            for (const el of insights) {
                const t = el.innerText;
                if (t.toLowerCase().startsWith('skills:') || t.toLowerCase().includes('skill match')) {
                    return t.replace(/skills?:?/i, '').split(/[,·\n]/).map(s => s.trim()).filter(Boolean);
                }
            }
            // Fallback: skill pills in the "How you match" section
            const pills = document.querySelectorAll('.job-details-skill-match-status-list li');
            if (pills.length) return Array.from(pills).map(p => p.innerText.trim()).filter(Boolean);
            return [];
        })()
    """)

    # ── Job description (full text) ──────────
    job_description = await tab.evaluate("""
        (() => {
            const el = document.querySelector('.jobs-description__content .jobs-box__html-content') ||
                       document.querySelector('#job-details') ||
                       document.querySelector('.jobs-description-content__text');
            return el ? el.innerText.trim() : null;
        })()
    """)

    return {
        "url":              job_url,
        "title":            title,
        "company_name":     company_name,
        "location":         location,
        "posted_date":      posted_date,
        "work_type":        work_type,
        "salary":           salary,
        "seniority_level":  seniority_level,
        "employment_type":  employment_type,
        "job_function":     job_function,
        "industries":       industries,
        "skill_list":       skill_list if isinstance(skill_list, list) else [],
        "job_description":  job_description,
    }


# ─────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────

async def main():
    browser = await uc.start(
        headless=False,
        browser_args=[
            "--lang=en-US", # use English to better locate elements
            "--accept-lang=en,en-US",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-features=PasswordLeakDetection,PasswordManagerOnboarding,AutofillEnableAccountWalletStorage",
            "--disable-features=PasswordManagerOnboarding,AutofillEnableAccountWalletStorage,PasswordImport",
        ],
        lang="en-US",
    )

    tab = await authenticate(browser)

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