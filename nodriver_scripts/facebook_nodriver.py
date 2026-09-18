import nodriver as uc
import asyncio
import json
import random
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
import pandas as pd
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

async def dismiss_restore_popup(tab):
    try:
        await tab.key_press("Escape")
        await human_sleep(0.5, 1)
        log.info("Dismissed restore popup")
    except:
        pass

async def get_dom(tab, folder_name="f:/data_job_market_repo/facebook_dom"):

    timestamp = datetime.now(tz=TZ).strftime("%Y%m%d_%H%M%S")
    # await tab.scroll_down(2000)  # scroll xuống 150px
    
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

# in detail post, get post detail -> check if there are any comments 
# if no, return
# if yes, click all comments dropdown, scroll to load and get all comments
async def scrape_post_details(tab, detail_post, link) -> dict:
    data = {}
    data['post_id'] = link
    data['platform'] = 'Facebook'
    data['scraped_at'] =  pd.Timestamp.now(tz=TZ).isoformat()
    
    data['job_post_detail'] = None
    try:
        story_message_el = await detail_post.query_selector('[data-ad-rendering-role="story_message"]')
        if story_message_el:
            await story_message_el.scroll_into_view()
            data['job_post_detail'] = await story_message_el.apply("el => el.innerText")
    except Exception as e:
        log.error(f"Error getting story message element {e}", exc_info=True)
    
    await human_sleep(2,3)
    
    posted_at = None
    data['relative_posted_time'] = None
    time_link = await tab.select('a[role="link"][href*="multi_permalinks"]')
    if time_link:
        data['relative_posted_time'] = await time_link.apply('el => el.getAttribute("aria-label")')
        await time_link.scroll_into_view()
        await human_sleep(0.5, 1)

        await time_link.apply('''el => {
            el.dispatchEvent(new PointerEvent('pointerover', {bubbles: true}));
            el.dispatchEvent(new PointerEvent('pointerenter', {bubbles: true}));
            el.dispatchEvent(new MouseEvent('mouseover', {bubbles: true}));
            el.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
        }''')

        await time_link.mouse_move()
        log.info("Hover found")
        await human_sleep(1.5, 2) 
        
        try:
            tooltips = await tab.select_all('[role="tooltip"]')
            if tooltips:
                posted_at = tooltips[-1].text
        except Exception as e:
            log.error(f"Error getting tooltip for post time: {e}", exc_info=True)
    else:
        log.info("Time link not found")
    data['posted_at'] = posted_at
    await human_sleep(2,3)
    
    has_no_comments = await detail_post.apply("""
        el => el.innerText.includes('No comments yet')
    """)
    if has_no_comments:
        log.info("No comments found, returning")
        data['comments'] = []
        return data
    
    
    # show all comments dropdown
    dropdown_btn = await tab.query_selector('[style*="--x-marginInlineEnd"]')
    if dropdown_btn:
        await dropdown_btn.apply(f"el => el.scrollIntoView({{ behavior: 'smooth', block: 'center' }})")
        await dropdown_btn.click()
        log.info("Clicked on comment dropdown")
        await human_sleep(1,3)
        await tab.evaluate(
        """
            Array.from(document.querySelector('[aria-label="Comment Ordering"][role="menu"]')
                .querySelectorAll('[dir="auto"]'))
                .find(el => el.textContent.includes('All comments'))
                .click()
        """
        )
        log.info("Clicked on All comments option")
        await human_sleep(2,3)
    


    # await human_sleep(2,3)
    try:
        comments = await detail_post.apply("""
            el => Array.from(el.querySelectorAll('[role="article"][aria-label]'))
                .filter(el => /^(Comment|Reply) by .+/.test(el.getAttribute('aria-label')))
                .map(el => {
                    const commentNodes = el.querySelectorAll('div[dir="auto"]');
                    return Array.from(commentNodes)
                        .map(node => node.innerText.trim())
                        .filter(text => text.length > 0)
                        .join('\\n');
                })
        """)
    except Exception as e:
        log.error(f"Error getting comments: {e}", exc_info=True)
        comments=[]
    data['comments'] = comments
    await human_sleep(2,3)
    return data

    
# collect all post elements
async def navigation(tab, group_link) -> None:
    current_url = await tab.evaluate("window.location.href")
    if group_link not in current_url:
        log.warning(f"[NAV] Browser redirected to {current_url}, returning...")
        return
    duplication_count = 0
    scraped_count = 0
    visited_posinset = set()

    await tab.evaluate("window.scrollBy({ top: 200, behavior: 'smooth' })")
    await human_sleep(1, 2)

    while 1:
        current_url = await tab.evaluate("window.location.href")
        if group_link not in current_url:
            log.warning(f"Got kicked out from group, taking a long break after coming back")
            await human_sleep(120, 150)
            await tab.get(group_link)
            log.info("Backed to group, continue scraping")
            await human_sleep(10, 20)
            continue
        
        
        posts = await tab.query_selector_all('[role="feed"] [role="article"][aria-posinset]')
        new_posts_found = False
        for post in posts:
            posinset = post.attrs.get('aria-posinset')
            if posinset in visited_posinset:
                continue
            new_posts_found = True

            try:
                # check if this post is still in DOM
                is_alive = await post.apply("el => document.contains(el)")
                if not is_alive:
                    log.warning(f"Dead node posinset={posinset}, skipping")
                    continue

                await post.apply(
                    "el => el.scrollIntoView({ behavior: 'smooth', block: 'center' })"
                )
                await human_sleep(1, 2)


                is_alive = await post.apply("el => document.contains(el)")
                if not is_alive:
                    log.warning(f"Node died after scroll posinset={posinset}, skipping")
                    continue

                visited_posinset.add(posinset)

                comment_btn = await post.query_selector(
                    '[data-ad-rendering-role="comment_button"]'
                )
                if comment_btn:
                    await comment_btn.apply(
                        "el => el.scrollIntoView({ behavior: 'smooth', block: 'center' })"
                    )
                    await human_sleep(0.5, 0.75)
                    await comment_btn.click()
                    await human_sleep(2, 3)

                    raw_url = await tab.evaluate("window.location.href")
                    post_url = re.sub(r'^.*\.com/', '', raw_url)
                    log.info(f"Clicked Comment on post {post_url}")

                    if await is_visited(post_url):
                        log.info(f"Skipping {post_url}")
                        duplication_count += 1
                        if duplication_count%20==0 and duplication_count>0:
                            visited_list = list(visited_posinset)
                            await tab.evaluate(f"""
                                () => {{
                                    const visited = {visited_list};
                                    const articles = document.querySelectorAll('[role="feed"] [role="article"]');
                                    articles.forEach(el => {{
                                        const posinset = el.getAttribute('aria-posinset');
                                        if (visited.includes(Number(posinset))) {{
                                            el.remove();
                                        }}
                                    }});
                                }}
                            """)
                            log.info(f"Free memory by deleting visited posts, by duplication_count {duplication_count}")
                            await human_sleep(2,3)
                        if duplication_count == 150:
                            log.info(f"Hitted 150 duplicated posts in group {group_link}, moving to next group")
                            return
                    else:
                        dialog = await tab.query_selector(
                            '[aria-modal="true"][role="dialog"][aria-labelledby]'
                        )
                        detail_post = await dialog.query_selector(
                            '[role="article"][aria-posinset]'
                        )
                        data = await scrape_post_details(tab, detail_post, link=post_url)
                        if data is not None:
                            with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                                f.write(json.dumps(data, ensure_ascii=False) + "\n")
                                f.flush()
                            log.info(f"Saved data")

                        await mark_visited(post_url)
                        scraped_count += 1
                        
                        if scraped_count%20==0 and scraped_count>0:
                            visited_list = list(visited_posinset)
                            await tab.evaluate(f"""
                                () => {{
                                    const visited = {visited_list};
                                    const articles = document.querySelectorAll('[role="feed"] [role="article"]');
                                    articles.forEach(el => {{
                                        const posinset = el.getAttribute('aria-posinset');
                                        if (visited.includes(Number(posinset))) {{
                                            el.remove();
                                        }}
                                    }});
                                }}
                            """)
                            log.info(f"Free memory by deleting visited posts, by scraped_count: {scraped_count}")
                            await human_sleep(2,3)
                        
                        if scraped_count == 150:
                            log.info(f"Scraped 150 posts in group {group_link}, moving to the next group")
                            return

                    close_buttons = await tab.query_selector_all('[aria-label="Close"]')
                    close_btn = close_buttons[1]
                    await close_btn.click()
                    await human_sleep(2, 3)
                    log.info("Close button clicked")
                else:
                    log.warning(f"Comment button not found")

            except Exception as e:
                if "-32000" in str(e):
                    log.warning(f"Stale node posinset={posinset}, will retry next round")
                    continue
                log.error(f"Error on post: {e}", exc_info=True)

        if not new_posts_found:
            log.info("No new posts found, scrolling down")
            await tab.evaluate("window.scrollBy({ top: 1000, behavior: 'smooth' })")
            await human_sleep(9, 10)

async def main():
    browser = await uc.start(
        headless=False,
        user_data_dir="f:/data_job_market_repo/user_profile/facebook",
        browser_args=[
            "--lang=en-US",
            "--accept-lang=en,en-US",
            # "--disable-blink-features=AutomationControlled",
            "--password-store=basic",
            "--disable-save-password-bubble",
            "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
            "--disable-backgrounding-occluded-windows",  # still render when minimized
            "--disable-renderer-backgrounding", # still render when on another tab
        ],
        lang="en-US",
    )
    
    count = await init_dedup("facebook")
    log.info(f"Loaded {count} visited links")

    tab = browser.main_tab
    await tab.get("https://www.facebook.com/")
    await dismiss_restore_popup(tab)
    # await tab.fullscreen()
    # await human_sleep(5,10)
    # await get_dom(tab)
    await human_sleep(3, 4)
    
    candidates = await tab.select_all("div[aria-label]")
    pattern = re.complie(r"Continue*", re.IGNORECASE)

    matches = [
        el for el in candidates 
        if el.attrs.get("aria-label") and pattern.search(el.attrs["aria-label"])
    ]
    
    for el in matches:
        print(el)
        await el.click()    
    
    # continue_button = await tab.find()
    
    if await login(tab) is False:
        log.error("Login failed", exc_info=True)
        return
       
    links = await get_groups_links(tab)
    random.shuffle(links)
    log.info(f'Found {len(links)} group links, shuffled')
    
    # click on each link to go into each group
    if len(links)>0:
        for link in links:
            # link_el = await tab.select(f'a[href="{link}"]')
            # await link_el.click()
            await tab.get(link)
            # await human_sleep(2,3)
            # await tab.reload() # reload DOM
            await human_sleep(5, 8)
            log.info(f"Go to group {link}")
            await navigation(tab, group_link=link)
            await tab.get("https://www.facebook.com/")
            log.info("Backed to feed")
        log.info("Long break after 1 group")
        await human_sleep(30, 90)
    else:
        log.info("Function get_groups_links returns no links")
        
# async def test():
#     browser = await uc.start(
#         headless=False,
#         user_data_dir="f:/data_job_market_repo/user_profile/facebook",
#         browser_args=[
#             "--lang=en-US",
#             "--accept-lang=en,en-US",
#             "--disable-blink-features=AutomationControlled",
#             "--password-store=basic",
#             "--disable-save-password-bubble",
#             "--disable-features=PasswordManagerOnboarding,AutofillServerCommunication",
#             "--disable-backgrounding-occluded-windows",  # still render when minimized
#             "--disable-renderer-backgrounding", # still render when on another tab
#         ],
#         lang="en-US",
#     )

#     tab = browser.main_tab
#     await tab.get("https://www.facebook.com/")
#     await human_sleep(3,4)
#     await tab.get("https://www.facebook.com/groups/datajob")
#     await human_sleep(3, 4)
    
#     await navigation(tab)

if __name__ == '__main__':
    uc.loop().run_until_complete(main())
    log.info("Script complete")