import re
from dateutil import parser as dateutil_parser
import pandas as pd
import html


def remove_html_tags(text: str) -> str:
    if not isinstance(text, str):
        return text
    text = re.sub(r"<[^>]+>", " ", text)  # remove html tags
    text = html.unescape(text)  # turn html entities into human-readable characters
    text = re.sub(r"[ \t]+", " ", text)  # collapse multiple spaces/tabs into 1 (không đụng \n)
    text = re.sub(r" *\n *", "\n", text) # strip whitespace around newlines
    text = re.sub(r"\n{3,}", "\n\n", text)  # collapse multiple consecutive blank lines into a maximum of 1 blank line
    return text.strip()
 
 
def parse_date(value) -> int | None:
    if value is None:
        return None

    try:
        dt = dateutil_parser.parse(str(value), fuzzy=True)
        return int(dt.strftime("%Y%m%d"))
    except Exception:
        return None

city_map_dict = {
    'Hà Nội': 'Hanoi',
    'Thừa Thiên Huế': 'Hue',
    'Huế': 'Hue',
    'Lai Châu': 'Lai Chau',
    'Điện Biên': 'Dien Bien',
    'Sơn La': 'Son La',
    'Lạng Sơn': 'Lang Son',
    'Quảng Ninh': 'Quang Ninh',
    'Thanh Hóa': 'Thanh Hoa',
    'Nghệ An': 'Nghe An',
    'Hà Tĩnh': 'Ha Tinh',
    'Cao Bằng': 'Cao Bang',

    'Hà Giang': 'Tuyen Quang',
    'Tuyên Quang': 'Tuyen Quang',
    'Yên Bái': 'Lao Cai',
    'Lào Cai': 'Lao Cai',
    'Bắc Kạn': 'Thai Nguyen',
    'Thái Nguyên': 'Thai Nguyen',
    'Vĩnh Phúc': 'Phu Tho',
    'Hòa Bình': 'Phu Tho',
    'Phú Thọ': 'Phu Tho',
    'Bắc Giang': 'Bac Ninh',
    'Bắc Ninh': 'Bac Ninh',
    'Thái Bình': 'Hung Yen',
    'Hưng Yên': 'Hung Yen',
    'Hải Dương': 'Hai Phong',
    'Hải Phòng': 'Hai Phong',
    'Hà Nam': 'Ninh Binh',
    'Nam Định': 'Ninh Binh',
    'Ninh Bình': 'Ninh Binh',

    'Quảng Bình': 'Quang Tri',
    'Quảng Trị': 'Quang Tri',
    'Quảng Nam': 'Da Nang',
    'Đà Nẵng': 'Da Nang',
    'Kon Tum': 'Quang Ngai',
    'Quảng Ngãi': 'Quang Ngai',
    'Bình Định': 'Gia Lai',
    'Gia Lai': 'Gia Lai',
    'Ninh Thuận': 'Khanh Hoa',
    'Khánh Hòa': 'Khanh Hoa',
    'Bình Thuận': 'Lam Dong',
    'Đắk Nông': 'Lam Dong',
    'Lâm Đồng': 'Lam Dong',
    'Phú Yên': 'Dak Lak',
    'Đắk Lắk': 'Dak Lak',

    'Bà Rịa - Vũng Tàu': 'Ho Chi Minh City',
    'Bình Dương': 'Ho Chi Minh City',
    'Hồ Chí Minh': 'Ho Chi Minh City',
    'TP.HCM': 'Ho Chi Minh City',
    'Bình Phước': 'Dong Nai',
    'Đồng Nai': 'Dong Nai',
    'Long An': 'Tay Ninh',
    'Tây Ninh': 'Tay Ninh',
    'Sóc Trăng': 'Can Tho',
    'Hậu Giang': 'Can Tho',
    'Cần Thơ': 'Can Tho',
    'Bến Tre': 'Vinh Long',
    'Trà Vinh': 'Vinh Long',
    'Vĩnh Long': 'Vinh Long',
    'Tiền Giang': 'Dong Thap',
    'Đồng Tháp': 'Dong Thap',
    'Bạc Liêu': 'Ca Mau',
    'Cà Mau': 'Ca Mau',
    'Kiên Giang': 'An Giang',
    'An Giang': 'An Giang'
}


def city_mapping(city_series):
    # clean before mapping
    cleaned_series = city_series.str.replace('Thành phố ', '', regex=False)\
                                .str.replace('TP ', '', regex=False)\
                                .str.replace('TP. ', '', regex=False)\
                                .str.replace('Tỉnh ', '', regex=False)\
                                .str.strip()

    mapped_series = cleaned_series.map(city_map_dict)

    # Entries not found in the mapping are removed by converting them to None.
    return mapped_series.where(mapped_series.notna(), None)


def city_mapping_array(city_series) -> list:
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
            mapped_city = city_map_dict.get(c)

            # Skip entries that are not present in the mapping list.
            if mapped_city is not None and mapped_city not in result:
                result.append(mapped_city)

        return result

    return city_series.apply(clean_and_map)