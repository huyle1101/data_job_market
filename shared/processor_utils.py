import re
from dateutil import parser as dateutil_parser
import pandas as pd
import html


def remove_html_tags(text: str) -> str:
    if not isinstance(text, str):
        return text
    text = re.sub(r"<[^>]+>", " ", text) # remove html tags
    text = html.unescape(text) # turn html entities into human-readable characters
    text = re.sub(r"\s+", " ", text) # collapse multiple spaces into 1
    return text.strip()
 
 
def parse_date(value) -> int | None:
    if value is None:
        return None
    try:
        dt = dateutil_parser.parse(str(value), fuzzy=True)
        return int(dt.strftime("%d%m%Y"))
    except Exception:
        return None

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

    return cleaned_series.map(city_map_dict)


def city_mapping_array(city_series) -> list:
    city_map_dict = {
        'Hà Nội': 'Hanoi', 'Huế': 'Hue', 'Đà Nẵng': 'Da Nang',
        'Hồ Chí Minh': 'Ho Chi Minh City', 'Cần Thơ': 'Can Tho',
        'Hải Phòng': 'Hai Phong', 'Lai Châu': 'Lai Chau',
        'Điện Biên': 'Dien Bien', 'Sơn La': 'Son La',
        'Lạng Sơn': 'Lang Son', 'Quảng Ninh': 'Quang Ninh',
        'Thanh Hóa': 'Thanh Hoa', 'Nghệ An': 'Nghe An',
        'Hà Tĩnh': 'Ha Tinh', 'Cao Bằng': 'Cao Bang',
        'Tuyên Quang': 'Tuyen Quang', 'Lào Cai': 'Lao Cai',
        'Thái Nguyên': 'Thai Nguyen', 'Phú Thọ': 'Phu Tho',
        'Bắc Ninh': 'Bac Ninh', 'Hưng Yên': 'Hung Yen',
        'Ninh Bình': 'Ninh Binh', 'Quảng Trị': 'Quang Tri',
        'Quảng Ngãi': 'Quang Ngai', 'Gia Lai': 'Gia Lai',
        'Khánh Hòa': 'Khanh Hoa', 'Lâm Đồng': 'Lam Dong',
        'Đắk Lắk': 'Dak Lak', 'Đồng Nai': 'Dong Nai',
        'Tây Ninh': 'Tay Ninh', 'Vĩnh Long': 'Vinh Long',
        'Đồng Tháp': 'Dong Thap', 'Cà Mau': 'Ca Mau',
        'An Giang': 'An Giang'
    }

    def clean_and_map(text):
        if pd.isna(text):
            return None
        cities = text.split(',')
        result = []
        for c in cities:
            c = (c.strip()
                  .replace('Thành phố ', '')
                  .replace('TP. ', '')
                  .replace('TP ', '')
                  .replace('Tỉnh ', '')
                  .strip())
            result.append(city_map_dict.get(c, None))
        return result

    return city_series.apply(clean_and_map)