import nodriver as uc
import asyncio
import json
import os
import re
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) # go back 2 steps from the current file dir, hence go to the project root dir
from shared.dedup_utils import init_dedup, is_visited, mark_visited
from shared.log_utils import setup_crawler_log
from dotenv import load_dotenv
load_dotenv()
from urllib.parse import urlparse, urlunparse
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
from zoneinfo import ZoneInfo
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
import numpy as np
import pyautogui # use keyword and mouse
import time
script_start_time = time.time()
timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
today = datetime.now(tz=TZ).strftime("%Y-%m-%d")

log = setup_crawler_log("facebook")

FACEBOOK_PASSWORD=os.getenv("FACEBOOK_PASSWORD")

OUTPUT_DIR  = f"f:/data_job_market_repo/data/bronze/facebook/date={today}"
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


async def human_sleep(min_s=1.0, max_s=4.0):
    mean = (min_s + max_s) / 2
    std  = (max_s - min_s) / 6
    secs = float(np.clip(np.random.normal(mean, std), min_s, max_s))
    await asyncio.sleep(secs)

# # wait for clouflare verification to pass and do nothing else since nodriver looks like a real human
# async def wait_for_cloudflare(tab, timeout=30):
#     content = await tab.get_content()
#     if "Just a moment" not in content and "Verify you are human" not in content: # skip if there is no cloudflare
#         return True
    
#     log.info("Waiting for Cloudflare to clear...")
#     for _ in range(timeout):
#         content = await tab.get_content()
#         if "Just a moment" not in content and "Verify you are human" not in content:
#             await human_sleep(60, 120)
#             log.info("Cloudflare cleared!")
#             return True
#         await asyncio.sleep(1)

#     log.warning("Cloudflare challenge timed out.")
#     return False



async def get_dom(tab, folder_name="f:/data_job_market_repo/facebook_dom"):

    timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
    await tab.scroll_down(2000)  # scroll xuống 150px
    
    html_content = await tab.get_content()
    try:
        if html_content:
            with open(f"{folder_name}/snapshot_{timestamp}.html", "w", encoding="utf-8") as f:
                f.write(html_content)
            log.info("Got dom")
    except Exception as e:
        log.error(f"Error getting dom {e}", exc_info=True)


# only need to login once maybe
async def login(tab):
    # if already logged in then return True
    try:
        # Thử tìm kiếm một phần tử chỉ xuất hiện sau khi đã đăng nhập
        await tab.find("What's on your mind", timeout=5)
        log.info("Already logged in")
        return True
    except:
        # continue with this account
        continue_el = await tab.find("Continue")
        try:
            await continue_el.click()
            await human_sleep(1, 2)
        except Exception as e:
            log.error(f"Login failed {e}", exc_info=True)
            return False
        
        # fill password and click on Login
        try:
            password_bar = await tab.find("Password")
            await password_bar.send_keys(FACEBOOK_PASSWORD)
            await human_sleep(3,4)
            # all_login_els = await tab.find_all("Log in")
            # log.info(all_login_els)
            # await all_login_els[0].click() # click on the second Log in button (the 1st one is at the bottom and cannot go in)
            spans = await tab.find_all("Log in")
            for span in spans:
                if span.tag_name == "span":
                    await span.click()
                    break
            log.info("Waiting to be logged in")
            await human_sleep(30, 40)
        except Exception as e:
            log.error(f"Login failed {e}", exc_info=True)
            return False
        
        return True
    

# get all group links under Your shortcuts
async def get_groups_links(tab) -> list:
    # find and click see more_button
    try:
        await tab.evaluate("""
        (() => {
            const allSpans = document.querySelectorAll('span');
            for (const span of allSpans) {
                if (span.textContent.trim() === 'Your shortcuts') {
                    let parent = span;
                    for (let i = 0; i < 15; i++) {
                        parent = parent.parentElement;
                        if (!parent) break;
                        const seeMore = Array.from(parent.querySelectorAll('span'))
                            .find(s => s.textContent.trim() === 'See more');
                        if (seeMore) {
                            const clickEvent = new MouseEvent('click', {
                                view: window,
                                bubbles: true,
                                cancelable: true
                            });
                            seeMore.dispatchEvent(clickEvent);
                            return true;
                        }
                    }
                }
            }
            return false;
        })()
    """)
    
    
    except Exception as e:
        log.error(f"Error click see more button {e}", exc_info=True)
        return []
    
    # get group links
    log.info("See more button clicked, waiting")
    await human_sleep(3,4)
    try:
        link_dict = await tab.evaluate("""
        (() => {
            const allSpans = document.querySelectorAll('span');
            for (const span of allSpans) {
                if (span.textContent.trim() === 'Your shortcuts') {
                    let parent = span;
                    for (let i = 0; i < 10; i++) {
                        parent = parent.parentElement;
                        if (!parent) break;
                        const anchors = parent.querySelectorAll('a[href]');
                        if (anchors.length > 0) {
                            return Array.from(anchors).map(a => a.href);
                        }
                    }
                }
            }
            return [];
        })()
    """)

        return [item['value'] for item in link_dict]
    
    except Exception as e:
        log.error(f"Error getting links {e}", exc_info=True)
        return []


# collect all post elements
async def scrape_job_postings(tab) -> list:
    await tab.scroll_down(150)
    # init_post_els = await tab.query_selector_all(
    #     'div[data-pagelet="GroupFeed"] div[role="feed"] > div'
    # )
    # posts = init_  # skip first div (filter)
    # log.info(f"Length of initial post list: {len(posts)}")
    processed = set()
    cnt=0
    current_post_idx=0
    while cnt<2:       
        # log.info(f"Posts: {posts}")
        post_els = await tab.query_selector_all(
            'div[data-pagelet="GroupFeed"] div[role="feed"] > div'
        )
        posts = post_els[1:]
        log.info(f"Length of initial post list on count {cnt}: {len(posts)}")
        for post in posts[current_post_idx:]:
            try:
                await post.scroll_into_view()
                await human_sleep(1, 2)
                
                comment_btn = await post.query_selector('[data-ad-rendering-role="comment_button"]')
                if comment_btn:
                    await comment_btn.click()
                    await human_sleep(3,4)
                    post_url = tab.url
                    log.info(f"Clicked Comment on post {post_url}")
                    if post_url not in processed:
                        processed.add(post_url)
                        log.info(f"Added {post_url}")
                        await tab.back() # fix: click on a random spot outside the post
                        await human_sleep(3,4)
                    else:
                        log.info(f"Skipping {post_url}")
                        continue
                else:
                    log.warning(f"Comment button not found")
                await tab.scroll_down(150)
                current_post_idx=len(posts)-1
                cnt+=1

            except Exception as e:
                log.error(f"Error on post: {e}", exc_info=True)
                cnt+=1
                continue
        log.info(f"Current cnt: {cnt}")
                
        # prev_scroll = await tab.evaluate("window.scrollY")
        # await tab.evaluate("window.scrollBy(0, window.innerHeight)")
        # await human_sleep(2, 3)
        # new_scroll = await tab.evaluate("window.scrollY")

        # if new_scroll == prev_scroll:
        #     log.info("Reached end of feed, no more posts")
        #     break


async def main():
    browser = await uc.start(
        headless=False,
        user_data_dir="f:/data_job_market_repo/user_profile/facebook",
        browser_args=[
            "--lang=en-US",
            "--accept-lang=en,en-US",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
        ],
        lang="en-US",
    )

    tab = browser.main_tab
    await tab.get("https://www.facebook.com/")
    # await tab.fullscreen()
    await human_sleep(3, 4)
    
    if await login(tab) is False:
        log.error("Login failed", exc_info=True)
        return
       
    links = await get_groups_links(tab)
    log.info(f'Found {len(links)} group links')
    
    # click on each link to go into each group
    if len(links)>0:
        for link in links:
            link_el = await tab.select(f'a[href="{link}"]')
            await link_el.click()
            await human_sleep(4, 5)
            log.info(f"Go to group {link}")
            await human_sleep(5,8)
            await scrape_job_postings(tab)
            # await get_dom(tab)
            await human_sleep(10, 20)
            await tab.back()
            await human_sleep(3,4)
            log.info("Backed to feed, sleeping")
            
    else:
        log.info("Function get_groups_links returns no links")
        
async def test():
    browser = await uc.start(
        headless=False,
        user_data_dir="f:/data_job_market_repo/user_profile/facebook",
        browser_args=[
            "--lang=en-US",
            "--accept-lang=en,en-US",
            "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
        ],
        lang="en-US",
    )

    tab = browser.main_tab
    await tab.get("https://www.facebook.com/")
    await human_sleep(3,4)
    await tab.get("https://www.facebook.com/groups/653788109986328")
    await human_sleep(3, 4)
    # await get_dom(tab)
    await scrape_job_postings(tab)


if __name__ == '__main__':
    uc.loop().run_until_complete(test())
    log.info("Script complete")
    # pass
