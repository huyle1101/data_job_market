import re
from dateutil import parser as dateutil_parser

def remove_html_tags(text: str) -> str:
    if not isinstance(text, str):
        return text
    return re.sub(r"<[^>]+>", "", text).strip()
 
 
def parse_date(value) -> int | None:
    if value is None:
        return None
    try:
        dt = dateutil_parser.parse(str(value), fuzzy=True)
        return int(dt.strftime("%d%m%Y"))
    except Exception:
        return None