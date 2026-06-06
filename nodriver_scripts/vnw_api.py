import requests
import json
import re
import os
import sys
import logging
from datetime import datetime
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
from bs4 import BeautifulSoup
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # find config.py in root dir
from shared.config import SEARCH_KEYWORDS as KEYWORDS


OUTPUT_DIR = "f:/data_job_market_repo/test/vnw/raw_data"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"vnw_test_data_{timestamp}.jsonl")

LOG_DIR = "f:/data_job_market_repo/test/vnw/logs"
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, f"vnw_{timestamp}.log")


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%d/%m/%Y %H:%M:%S",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ]
)
log = logging.getLogger()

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


# strip HTML tags and unescape entities, return plain text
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
        return soup.get_text(separator='\n', strip=True)
    except Exception as e:
        log.info(f"clean_html error: {e}")
        return None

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
def fetch_job_detail(job_url):
    if not job_url:
        return None, None

    try:
        response = requests.get(job_url, headers=PAGE_HEADERS, timeout=30)
        if response.status_code != 200:
            log.info(f"Detail page failed [{response.status_code}] url={job_url}")
            return None, None
        html_text = response.text
    except Exception as e:
        log.info(f"Detail page request error: {e}")
        return None, None

    redirect_match = re.search(r'NEXT_REDIRECT;replace;(https://[^;]+);', html_text)
    if redirect_match:
        correct_url = redirect_match.group(1)
        log.info(f"Redirect detected, following: {correct_url}")
        return fetch_job_detail(correct_url)

    stitched = re.sub(
        r'"\]\)\s*</script>\s*<script[^>]*>\s*self\.__next_f\.push\(\[1,"',
        '',
        html_text
    )

    def extract_field(field_name, text):
        match = re.search(rf'\\"{field_name}\\"\s*:\s*\\"(.*?)\\"', text)
        if not match:
            return None

        value = match.group(1)

        ref_match = re.match(r'^\$([a-zA-Z0-9]+)$', value)
        if ref_match:
            var_id = ref_match.group(1)
            # find the actual content stored under that variable id
            content_match = re.search(rf'{var_id}:[^,]+,(.*?)"\]\)', text)
            if content_match:
                return content_match.group(1).lstrip('"')
            return None

        return value

    raw_jd = extract_field('jobDescription', stitched)
    raw_jr = extract_field('jobRequirement', stitched)

    return clean_html(raw_jd), clean_html(raw_jr)

# append job record to output files
def save_job(job_data):
    with open(OUTPUT_FILE, 'a', encoding='utf-8') as f:
        f.write(json.dumps(job_data, ensure_ascii=False) + '\n')
        f.flush()


def main():
    total_saved = 0

    log.info(f"Starting VietnamWorks scraper. Keywords: {len(KEYWORDS)}")

    for kw_idx, keyword in enumerate(KEYWORDS):
        log.info(f"[{kw_idx + 1}/{len(KEYWORDS)}] Keyword: '{keyword}'")
        page = 0

        while True:
            log.info(f"Fetching page {page} for '{keyword}'...")
            result = search_jobs(keyword, start_page=page)

            if not result:
                log.info(f"No result returned, skipping keyword.")
                break

            meta = result.get('meta', {})
            jobs = result.get('data', []) 
            total_pages = meta.get('nbPages', 1)

            log.info(f"Page {page}/{total_pages - 1}, jobs on page: {len(jobs)}")

            if not jobs:
                break

            for job in jobs:
                # fetch full description and requirement from detail page and save them into the job record based on jobUrl
                job_url = job.get('jobUrl')
                # log.info(f"  Fetching detail for jobId={job_id} ...")
                jd, jr = fetch_job_detail(job_url)
                job['jobDescription'] = jd
                job['jobRequirement'] = jr

                # write to JSONL
                save_job(job)
                total_saved += 1
                log.info(f"  Saved: [{total_saved}] {job['jobTitle']} @ {job['companyName']}")

            # move to next page if there are more
            page += 1
            if page >= total_pages:
                log.info(f"  All pages done for '{keyword}'.")
                break

    log.info(f"Scraper finished. Total jobs saved: {total_saved}")

main()