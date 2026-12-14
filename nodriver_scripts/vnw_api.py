import requests
import json
import re
import os
import sys
import logging
import asyncio
from datetime import datetime
from bs4 import BeautifulSoup
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # find config.py in root dir
from shared.config import CRAWL_RUNTIME, SEARCH_KEYWORDS as KEYWORDS
from shared.crawl_utils import run_with_time_limit
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log
import time
script_start_time = time.time()
from zoneinfo import ZoneInfo
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
import pandas as pd
from datetime import datetime
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # get project root dir

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/vietnamworks/date={today}"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"data_{timestamp}.jsonl")

log = setup_crawler_log("vietnamworks")


SEARCH_HEADERS = {
    'accept': '*/*',
    'accept-language': 'vi',
    'content-type': 'application/json',
    'origin': 'https://www.vietnamworks.com',
    'priority': 'u=1, i',
    'referer': 'https://www.vietnamworks.com/',
    'sec-ch-ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'empty',
    'sec-fetch-mode': 'cors',
    'sec-fetch-site': 'same-site',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
    'x-source': 'Job-Details',
}

PAGE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
}


# 100 hits per page is the server's cap
def search_jobs(keyword, start_page=0, hits_per_page=100):
    # send POST to VietnamWorks search API and return raw JSON or None on error
    payload = {
        'query': keyword,
        'filter': [],
        'ranges': [],
        'order': [{'field': 'approvedOn', 'value': 'desc'}],
        'hitsPerPage': hits_per_page,
        'page': start_page, # start at page=0=first page
        'retrieveFields': [],
        'exclude': [],
        'userId': None,
    }

    try:
        response = requests.post(
            'https://ms.vietnamworks.com/job-search/v1.0/search',
            headers=SEARCH_HEADERS,
            json=payload,
            timeout=30,
        )
        if response.status_code == 200:
            return response.json()
        else:
            log.info(f"Search failed [{response.status_code}] keyword='{keyword}' page={start_page}")
            return None
    except Exception as e:
        log.info(f"Search request error: {e}")
        return None

# GET the job page HTML and use regex to extract jobDescription and jobRequirement, and put it in the record based on jobid
def clean_html(raw_html):
    if not raw_html:
        return None
    try:
        decoded = re.sub(
            r'\\u([0-9a-fA-F]{4})',
            lambda m: chr(int(m.group(1), 16)),
            raw_html
        )
        decoded = decoded.replace('\\"', '"').replace('\\n', '\n').replace('\\/', '/')
        soup = BeautifulSoup(decoded, 'html.parser')
        text = soup.get_text(separator='\n', strip=True)

        # Recursively strip dict/list-like structures, innermost first,
        # so nested structures like {"a": [1, {"b": 2}]} get fully removed
        prev = None
        while prev != text:
            prev = text
            text = re.sub(r'[\{\[][^{}\[\]]*[\}\]]', '', text)

        # Remove non-printable / control characters (keep normal text, punctuation, unicode letters)
        text = re.sub(r'[^\S\n]*[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+', ' ', text)

        # Remove characters that aren't letters, numbers, whitespace, or common punctuation
        text = re.sub(r'[^\w\s.,!?;:\'"()\-–—/%&\u00C0-\u1EF9]', '', text, flags=re.UNICODE)

        # Collapse multiple consecutive newlines (with optional whitespace between) into a single newline
        text = re.sub(r'\n\s*\n+', '\n', text)

        # Collapse multiple spaces/tabs into one
        text = re.sub(r'[ \t]+', ' ', text)

        # Trim leading/trailing whitespace on each line and remove empty lines
        lines = [line.strip() for line in text.split('\n')]
        text = '\n'.join(line for line in lines if line)

        return text if text else None
    except Exception as e:
        return None
    

def _stitch(html):
    # join content split across multiple self.__next_f.push(...) script tags
    # NOTE: each push call closes with `"])` (quote, then close-bracket, then
    # close-paren) -- the previous regex only matched `")` and so never fired,
    # leaving chunk refs like "$26" unresolved.
    return re.sub(r'"\]\)\s*</script>\s*<script[^>]*>\s*self\.__next_f\.push\(\[1,"', '', html)


def _unescape(s):
    s = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), s)
    return s.replace('\\"', '"').replace('\\n', '\n').replace('\\/', '/')


def _chunk_end(text, pos):
    # find next chunk header ("id:T/[/{"), skipping false hits inside a \uXXXX tail
    for m in re.finditer(r'(?=([0-9a-fA-F]{1,4}:[T\[{]))', text[pos:]):
        i = pos + m.start()
        prev = text[i - 1] if i else ''
        if prev not in '0123456789abcdefABCDEF' or re.fullmatch(r'\\u[0-9a-fA-F]{4}', text[i - 6:i]):
            return i
    return len(text)


def extract_field(name, stitched):
    # value is inline ("field":"...") or a ref to another chunk ("field":"$2a")
    m = re.search(rf'\\"{name}\\"\s*:\s*\\"(.*?)\\"(?=,|\}})', stitched)
    if not m:
        return None
    val = m.group(1)
    ref = re.match(r'^\$([a-zA-Z0-9]+)$', val)
    if ref:
        # only exclude a preceding digit (to avoid matching "26" inside "126"):
        # chunks are packed back-to-back with no delimiter, so the char right
        # before a valid header can legitimately be a letter (e.g. the "e" in
        # an escaped "\u003e" from the previous chunk's content).
        cm = re.search(rf'(?<!\d){re.escape(ref.group(1))}:T[0-9a-fA-F]+,', stitched)
        if not cm:
            return None
        val = stitched[cm.end():_chunk_end(stitched, cm.end())]
    return _unescape(val)

def fetch_job_jd_and_jr(job_url):
    if not job_url:
        return None, None
    try:
        response = requests.get(job_url, headers=PAGE_HEADERS, timeout=30)
        if response.status_code != 200:
            return None, None
        html_text = response.text
    except Exception:
        return None, None

    redirect = re.search(r'NEXT_REDIRECT;replace;(https://[^;]+);', html_text)
    if redirect:
        return fetch_job_jd_and_jr(redirect.group(1))

    stitched = _stitch(html_text)
    return (
        clean_html(extract_field('jobDescription', stitched)),
        clean_html(extract_field('jobRequirement', stitched)),
    )

# append job record to output files
def save_job(job_data):
    with open(OUTPUT_FILE, 'a', encoding='utf-8') as f:
        f.write(json.dumps(job_data, ensure_ascii=False) + '\n')
        f.flush()


async def main():
    total_saved = 0
    count = await init_dedup('vietnamworks')
    log.info(f"Loaded {count} visited IDs")
    
    log.info(f"Starting VietnamWorks scraper. Keywords: {len(KEYWORDS)}")

    for kw_idx, keyword in enumerate(KEYWORDS):
        log.info(f"[{kw_idx + 1}/{len(KEYWORDS)}] Keyword: '{keyword}'")
        page = 0 # don't change this to 1 or else will crash
        

        while True:
            await asyncio.sleep(0) # requests blocks the event loop, this lets the time limit take effect
            log.info(f"Fetching page {page} for '{keyword}'...")
            result = search_jobs(keyword, start_page=page)

            if not result:
                log.info(f"No result returned, skipping keyword.")
                break

            meta = result.get('meta', {})
            jobs = result.get('data', [])
            total_pages = meta.get('nbPages', 1)

            log.info(f"Page {page+1}/{total_pages - 1}, jobs on page: {len(jobs)}")

            if not jobs:
                break

            for job in jobs:
                await asyncio.sleep(0)
                if await is_visited(str(job.get('jobId'))):
                    continue
                
                # fetch full description and requirement from detail page and save them into the job record based on jobUrl
                job_url = job.get('jobUrl')
                jd, jr = fetch_job_jd_and_jr(job_url)
                job['jobDescription'] = jd
                job['jobRequirement'] = jr
                job['scraped_at'] = pd.Timestamp.now(tz=TZ).isoformat()

                # write to JSONL
                save_job(job)
                if jd or jr: # detail page failed -> leave unmarked so the next run tries again
                    await mark_visited(str(job.get('jobId')))
                log.info(f"  Saved: {job['jobTitle']} @ {job['companyName']}")

            # move to next page if there are more
            page += 1
            if page >= total_pages:
                log.info(f"  All pages done for '{keyword}'.")
                break

    log.info(f"Scraper finished. Total jobs saved: {total_saved}")

if __name__ == '__main__':
    asyncio.run(run_with_time_limit(main(), CRAWL_RUNTIME, log))