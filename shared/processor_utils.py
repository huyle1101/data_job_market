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

def city_mapping(city_series):
    
    city_map_dict = {
        'Hà Nội': 'Hanoi', 'Huế': 'Hue', 'Đà Nẵng': 'Da Nang',
        'Hải Phòng': 'Hai Phong', 'Hồ Chí Minh': 'Ho Chi Minh City', 'Cần Thơ': 'Can Tho',
        'Lai Châu': 'Lai Chau', 'Điện Biên': 'Dien Bien', 'Sơn La': 'Son La',
        'Lạng Sơn': 'Lang Son', 'Quảng Ninh': 'Quang Ninh', 'Thanh Hóa': 'Thanh Hoa',
        'Nghệ An': 'Nghe An', 'Hà Tĩnh': 'Ha Tinh', 'Cao Bằng': 'Cao Bang',
        'Tuyên Quang': 'Tuyen Quang', 'Lào Cai': 'Lao Cai', 'Thái Nguyên': 'Thai Nguyen',
        'Phú Thọ': 'Phu Tho', 'Bắc Ninh': 'Bac Ninh', 'Hưng Yên': 'Hung Yen',
        'Ninh Bình': 'Ninh Binh', 'Quảng Trị': 'Quang Tri', 'Quảng Ngãi': 'Quang Ngai',
        'Gia Lai': 'Gia Lai', 'Khánh Hòa': 'Khanh Hoa', 'Lâm Đồng': 'Lam Dong',
        'Đắk Lắk': 'Dak Lak', 'Đồng Nai': 'Dong Nai', 'Tây Ninh': 'Tay Ninh',
        'Vĩnh Long': 'Vinh Long', 'Đồng Tháp': 'Dong Thap', 'Cà Mau': 'Ca Mau',
        'An Giang': 'An Giang'
    }

    # clean before mapping
    cleaned_series = city_series.str.replace('Thành phố ', '', regex=False)\
                                .str.replace('TP ', '', regex=False)\
                                .str.replace('TP. ', '', regex=False)\
                                .str.replace('Tỉnh ', '', regex=False)\
                                .str.strip()

    # Những giá trị không có trong city_map_dict sẽ tự động trở thành NaN (null)
    return cleaned_series.map(city_map_dict)
