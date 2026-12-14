"""Create staging.visited_links and copy the links of state/*.txt into it.

    python shared/migrate_visited_links.py --dry-run   only count the links, no DB needed
    python shared/migrate_visited_links.py             create the table and copy the links

Safe to run again: links that are already in the table are skipped. state/ is only read.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared.dedup_utils import TABLE, connect, insert_links, normalize

PLATFORMS = ("careerviet", "facebook", "itviec", "linkedin", "topcv", "vietnamworks")

# visited_at is empty for links copied from state/, which never stored a time
CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    platform   TEXT NOT NULL,
    link       TEXT NOT NULL,
    visited_at TIMESTAMPTZ,
    PRIMARY KEY (platform, link)
)
"""


def read_state(platform: str) -> list[str]:
    lines = (ROOT / "state" / f"{platform}.txt").read_text(encoding="utf-8").splitlines()
    return sorted({normalize(line) for line in lines} - {""})


def main() -> None:
    links = {platform: read_state(platform) for platform in PLATFORMS}
    for platform, found in links.items():
        print(f"{platform}: {len(found)} links in state/")
    print(f"total: {sum(map(len, links.values()))}")
    if "--dry-run" in sys.argv:
        return

    conn = connect()
    try:
        with conn, conn.cursor() as cur:  # one transaction: everything or nothing
            cur.execute(CREATE_TABLE)
            for platform, found in links.items():
                if found:
                    insert_links(cur, [(platform, link, None) for link in found])
            cur.execute(f"SELECT platform, count(*) FROM {TABLE} GROUP BY platform ORDER BY platform")
            in_db = dict(cur.fetchall())
    finally:
        conn.close()
    for platform, found in links.items():
        print(f"{platform}: {in_db.get(platform, 0)} links in the DB")


if __name__ == "__main__":
    main()
