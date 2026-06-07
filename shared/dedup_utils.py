import asyncio
import aiofiles
from pathlib import Path

_dedup_set: set[str] = set()
_dedup_file: str = ""
_lock = asyncio.Lock()

STATE_DIR = Path("state")


async def init_dedup(keyword: str) -> int:
    """Load toàn bộ URL từ state/{keyword}.txt vào dedup_set. Trả về số URL đã load."""
    global _dedup_set, _dedup_file

    STATE_DIR.mkdir(exist_ok=True)
    _dedup_file = str(STATE_DIR / f"{keyword}.txt")

    if not Path(_dedup_file).exists():
        _dedup_set = set()
        return 0

    async with aiofiles.open(_dedup_file, "r", encoding="utf-8") as f:
        content = await f.read()
        _dedup_set = set(line.strip() for line in content.splitlines() if line.strip())

    return len(_dedup_set)


async def is_visited(url: str) -> bool:
    """Trả về True nếu đã cào, False nếu chưa. Nếu chưa thì thêm vào set + ghi file."""
    async with _lock:
        if url in _dedup_set:
            return True
        _dedup_set.add(url)

    async with aiofiles.open(_dedup_file, "a", encoding="utf-8") as f:
        await f.write("\n")
        await f.write(url + "\n")

    return False