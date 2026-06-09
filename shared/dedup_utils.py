import asyncio
import aiofiles
from pathlib import Path

_dedup_set: set[str] = set()
_dedup_file: str = ""
_lock = asyncio.Lock() # lock the file to avoid being written by many processes concurrently

STATE_DIR = Path("F:/data_job_market_repo/state")


async def init_dedup(keyword: str) -> int:
    global _dedup_set, _dedup_file # use global vars

    STATE_DIR.mkdir(exist_ok=True)
    _dedup_file = str(STATE_DIR / f"{keyword}.txt")

    if not Path(_dedup_file).exists(): # if doesn't exist then create a new set, return 0 lines 
        _dedup_set = set()
        return 0

    async with aiofiles.open(_dedup_file, "r", encoding="utf-8") as f:
        content = await f.read()
        _dedup_set = set(line.strip() for line in content.splitlines() if line.strip())

    return len(_dedup_set)


async def is_visited(url: str) -> bool:
    async with _lock: # for safety
        return url in _dedup_set


async def mark_visited(url: str):
    _dedup_set.add(url)
    async with aiofiles.open(_dedup_file, "a", encoding="utf-8") as f:
        await f.write(url + "\n")