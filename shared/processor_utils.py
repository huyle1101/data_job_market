import re
from dateutil import parser as dateutil_parser
import pandas as pd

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

def normalize_list_col(val):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        return [val]
    return [str(val)]
