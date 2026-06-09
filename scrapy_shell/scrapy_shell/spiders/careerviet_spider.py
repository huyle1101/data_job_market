from datetime import datetime
from zoneinfo import ZoneInfo
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
import re
import json
import scrapy
# from scrapy_shell.items import careerviet_item
import logging
log = logging.getLogger(__name__)
import os
import sys
from pathlib import Path
root_dir = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, root_dir) # find config.py in root dir
from shared.config import SEARCH_KEYWORDS as KEYWORDS
from datetime import datetime
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/careerviet/date={today}"
os.makedirs(OUTPUT_DIR, exist_ok=True)
OUTPUT_FILE = os.path.join(OUTPUT_DIR, f"data_{timestamp}.jsonl")


archive_dir = "f:/data_job_market_repo/logs/careerviet/crawling"
os.makedirs(archive_dir, exist_ok=True)
log_ts = datetime.now(tz=TZ).strftime("%Y-%m-%d_%Hh%M")
LOG_FILE = os.path.join(archive_dir, f"careerviet_{log_ts}.log")

page=1
class CareervietSpiderSpider(scrapy.Spider):
    name = "careerviet_spider"
    allowed_domains = ["careerviet.vn"]

    custom_settings = {
        "ROBOTSTXT_OBEY": False,
        "LOG_FILE": LOG_FILE,
        "LOG_LEVEL":"INFO",
        "FEEDS":{
            OUTPUT_FILE :{
                'format':'jsonlines',
                "encoding": "utf8"
                # "overwrite": False
            }
    },
        "CONCURRENT_REQUESTS": 500, # maximum number of requests to all domains
        "CONCURRENT_REQUESTS_PER_DOMAIN" : 32, # increase this first to increase speed
        "DOWNLOAD_DELAY" : 1,
        "RANDOMIZED_DOWNLOAD_DELAY":True,
        
        "RETRY_ENABLED":True,
        "RETRY_TIMES": 3, 
        "RETRY_HTTP_CODES": [500, 502, 503, 504, 408, 429, 403],

        
        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_START_DELAY": 0.5, # initial download delay
        "AUTOTHROTTLE_MAX_DELAY": 60, # maximum download delay to be set in case of high latencies
        "AUTOTHROTTLE_TARGET_CONCURRENCY"  : 32, # average number of requests Scrapy should be sending in parallel to each remote server
        
        "DELTAFETCH_ENABLED": True,
        "DELTAFETCH_ITEM_BASED":True,

    }

    # url = f'https://careerviet.vn/viec-lam/{search_keyword}-k-vi.html'
    # https://careerviet.vn/viec-lam/data-k-vi.html
    # https://careerviet.vn/viec-lam/data-analyst-k-vi.html
    # https://careerviet.vn/viec-lam/data-engineer-k-vi.html
    
    # https://careerviet.vn/vi/tim-viec-lam/data-analyst.35C7782C.html -> id=35C7782C
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        state_dir = Path("F:/data_job_market_repo/state")
        state_dir.mkdir(parents=True, exist_ok=True)
        self._dedup_file = os.path.join(state_dir, 'careerviet.txt')
        self.current_keyword_index = 0
        self._logged_skips = set() # remove duplicates log caused by spider sending multiple requests at once

        # inline init_dedup logic here
        with open(self._dedup_file, "r", encoding="utf-8") as f:
            content = f.read()
            self._dedup_set = set(line.strip() for line in content.splitlines() if line.strip())
        
        log.info(f"Loaded {len(self._dedup_set)} visited IDs")  # ← runs exactly once

    start_urls = [f"https://careerviet.vn/viec-lam/{KEYWORDS[0]}-k-vi.html"]
    
    def remove_html_tags(self, html_text):
        return re.sub(r'[\n\t]+', '', html_text)
    
    
    # _dedup_set: set[str] = set()
    # STATE_DIR = Path("F:/data_job_market_repo/state")
    # os.makedirs(STATE_DIR, exist_ok=True)
    # _dedup_file = os.path.join(STATE_DIR, 'careerviet.txt')


    # def init_dedup(self) -> int:
    #     # state_dir = Path("F:/data_job_market_repo/state")
    #     # state_dir.mkdir(parents=True, exist_ok=True)
    #     # self._dedup_file = os.path.join(state_dir, 'careerviet.txt')

    #     with open(self._dedup_file, "r", encoding="utf-8") as f:
    #         content = f.read()
    #         self._dedup_set = set(line.strip() for line in content.splitlines() if line.strip())
    #     return len(self._dedup_set)

    def is_visited(self, url: str) -> bool:
        return url in self._dedup_set

    def mark_visited(self, url: str):
        self._dedup_set.add(url)
        with open(self._dedup_file, "a", encoding="utf-8") as f:
            f.write(url + "\n")
            
    def parse(self, response):
        # count = self.init_dedup()
        # log.info(f"Loaded {count} visited IDs")
        
        log.info(f"Searching for keyword {KEYWORDS[self.current_keyword_index]}")
        job_links = response.xpath('//a[contains(@class, "job_link")]/@href').getall()
        if len(job_links) > 0:
            
            for job_link in job_links:
                match = re.search(r'\.([A-Z0-9]+)\.html$', job_link)
                job_id = match.group(1) if match else None
                if self.is_visited(job_id):
                    if job_link not in self._logged_skips: # only log once
                        self._logged_skips.add(job_link)
                        log.info(f"Skip: {job_link}")
                
                yield response.follow(
                    # f'https://careerviet.vn/{job_link}',
                    job_link,
                    callback=self.parse_job,
                    cb_kwargs={"job_id": job_id}           
                )
        
            # build next page url
            current_url = response.url
            match = re.search(r'/viec-lam/(.+?)-k(?:-trang-(\d+))?-vi\.html', current_url)
            if match:
                keyword = match.group(1) 
                page = int(match.group(2) or 1) # None = first page
                next_page = page + 1
                next_page_url = f"https://careerviet.vn/viec-lam/{keyword}-k-trang-{next_page}-vi.html"
                
                yield response.follow(next_page_url, callback=self.parse)

        # if no job links found, move to the next keyword
        else:
            log.info(f"No more jobs found for keyword {KEYWORDS[self.current_keyword_index]}, moving to the next keyword")
            self.current_keyword_index += 1
            if self.current_keyword_index < len(KEYWORDS):
                    next_keyword = KEYWORDS[self.current_keyword_index]
                    next_url = f"https://careerviet.vn/viec-lam/{next_keyword}-k-vi.html"
                    
                    log.info(f"Proceeding with {next_keyword}")
                    yield scrapy.Request(url=next_url, callback=self.parse)
            else:
                log.info("Keyword list exhausted. Crawling completed.")

    
    def parse_job(self, response, job_id):
        
        script_text = response.css('script#job-posting-schema::text').get()
        if not script_text:
            log.error("LD+JSON not found")
            return
        ld_json = json.loads(script_text)       
        other_info_text = response.xpath('//h3[re:test(., "thông tin khác", "i")]/following-sibling::div//text()').getall()
        ld_json['other_information'] = ' '.join(list(map(self.remove_html_tags, other_info_text)))
        ld_json['platform'] = "CareerViet"
        self.mark_visited(job_id)
        

        yield ld_json

