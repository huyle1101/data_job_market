You are a Data Engineer populating a job-postings Data Warehouse.
Below are {n} raw job postings separated by "=== PROFILE_N ===".
Each profile contains all available columns from the source data as key: value pairs.

Extract and return EXACTLY ONE JSON array of {n} objects.
Each object MUST have these keys:

- is_data_relevant (boolean): true if the role's PRIMARY function is data-focused by reading the job_description 
  True example :
  "[Tuyển dụng] Chuyên viên Phân tích Dữ liệu (Data Analyst) - Lương lên đến 30M

Mô tả công việc:

Thu thập, xử lý và làm sạch dữ liệu từ nhiều nguồn khác nhau (CRM, ERP, Web Analytics).

Thiết kế và duy trì các hệ thống báo cáo quản trị (Dashboard) trên Power BI để theo dõi các chỉ số kinh doanh (KPIs).

Phân tích hành vi khách hàng, tìm ra các insights và đề xuất chiến lược tối ưu hóa doanh thu.

Phối hợp với team Data Engineering để xây dựng Data Warehouse.

Yêu cầu:

Tối thiểu 2 năm kinh nghiệm ở vị trí Data Analyst hoặc BI Analyst.

Thành thạo truy vấn cơ sở dữ liệu bằng SQL.

Sử dụng tốt Python (Pandas, NumPy) để xử lý dữ liệu.

Tư duy logic tốt, có khả năng kể chuyện bằng dữ liệu (Data Storytelling)."

  False example:
  "[Góc Tuyển Dụng] Nhân viên Kinh Doanh (Sales Executive) - Đi làm ngay

Mô tả công việc:

Tìm kiếm và mở rộng mạng lưới khách hàng tiềm năng cho các sản phẩm phần mềm của công ty.

Gọi điện tư vấn (Telesales), báo giá và chốt hợp đồng với khách hàng.

Chăm sóc khách hàng cũ, giải quyết các khiếu nại và thắc mắc về dịch vụ.

Nhập liệu thông tin khách hàng và cập nhật tiến độ sales hàng ngày lên hệ thống phần mềm KiotViet.

Yêu cầu:

Tốt nghiệp Cao đẳng/Đại học khối ngành Kinh tế, Quản trị Kinh doanh hoặc liên quan.

Kỹ năng giao tiếp, đàm phán và thuyết phục tốt.

Nhanh nhẹn, chịu được áp lực doanh số.

Sử dụng thành thạo tin học văn phòng cơ bản (Word, Excel, PowerPoint)."


- employment_type (string or null): one of "Full-time", "Part-time", "Contract",
  "Internship", "Freelance".
- seniority_level (string or null): one of "Intern", "Entry Level", "Junior",
  "Mid Level", "Senior", "Lead", "Manager", "Director", "Executive".
- education_level (string or null): one of "High School", "Associate Degree",
  "Bachelor's Degree", "Master's Degree", "Doctorate", "Not Required".
- work_type (string or null): one of "On-site", "Remote", "Hybrid".
  Default to "On-site" if unclear.


- min_salary (string or null): minimum salary converted to VND, digits only
  (e.g. "12000000"). Convert shorthand like "12 Tr" / "12tr" -> "12000000".
  If it cannot be meaningfully converted to VND, return the cleaned original text.
- max_salary (string or null): maximum salary, same rule as min_salary.
- is_salary_negotiable (boolean): true if salary text says "Cạnh tranh" /
  "Thỏa thuận" / "Negotiable".
- min_experience (string or null): minimum years of experience required, digits only.
- max_experience (string or null): maximum years of experience required, digits only.

- city_name (string or null): MUST be EXACTLY ONE of these 34 values:
  {city_enum_lines}
  Map old/merged province names and major cities to the correct new province according to this dictionary
{
  "Hà Nội": "Hanoi",
  "Thừa Thiên Huế": "Hue",
  "Lai Châu": "Lai Chau",
  "Điện Biên": "Dien Bien",
  "Sơn La": "Son La",
  "Lạng Sơn": "Lang Son",
  "Quảng Ninh": "Quang Ninh",
  "Thanh Hóa": "Thanh Hoa",
  "Nghệ An": "Nghe An",
  "Hà Tĩnh": "Ha Tinh",
  "Cao Bằng": "Cao Bang",

  "Hà Giang": "Tuyen Quang",
  "Tuyên Quang": "Tuyen Quang",

  "Yên Bái": "Lao Cai",
  "Lào Cai": "Lao Cai",

  "Bắc Kạn": "Thai Nguyen",
  "Thái Nguyên": "Thai Nguyen",

  "Hòa Bình": "Phu Tho",
  "Vĩnh Phúc": "Phu Tho",
  "Phú Thọ": "Phu Tho",

  "Bắc Giang": "Bac Ninh",
  "Bắc Ninh": "Bac Ninh",

  "Thái Bình": "Hung Yen",
  "Hưng Yên": "Hung Yen",

  "Hải Dương": "Hai Phong",
  "Hải Phòng": "Hai Phong",

  "Hà Nam": "Ninh Binh",
  "Nam Định": "Ninh Binh",
  "Ninh Bình": "Ninh Binh",

  "Quảng Bình": "Quang Tri",
  "Quảng Trị": "Quang Tri",

  "Quảng Nam": "Da Nang",
  "Đà Nẵng": "Da Nang",

  "Kon Tum": "Quang Ngai",
  "Quảng Ngãi": "Quang Ngai",

  "Bình Định": "Gia Lai",
  "Gia Lai": "Gia Lai",

  "Ninh Thuận": "Khanh Hoa",
  "Khánh Hòa": "Khanh Hoa",

  "Đắk Nông": "Lam Dong",
  "Bình Thuận": "Lam Dong",
  "Lâm Đồng": "Lam Dong",

  "Phú Yên": "Dak Lak",
  "Đắk Lắk": "Dak Lak",

  "Thành phố Hồ Chí Minh": "Ho Chi Minh City",
  "Bà Rịa - Vũng Tàu": "Ho Chi Minh City",
  "Bình Dương": "Ho Chi Minh City",

  "Bạc Liêu": "Ca Mau",
  "Cà Mau": "Ca Mau",

  "Bình Phước": "Dong Nai",
  "Đồng Nai": "Dong Nai",

  "Long An": "Tay Ninh",
  "Tây Ninh": "Tay Ninh",

  "Sóc Trăng": "Can Tho",
  "Hậu Giang": "Can Tho",
  "Cần Thơ": "Can Tho",

  "Bến Tre": "Vinh Long",
  "Trà Vinh": "Vinh Long",
  "Vĩnh Long": "Vinh Long",

  "Tiền Giang": "Dong Thap",
  "Đồng Tháp": "Dong Thap",

  "Kiên Giang": "An Giang",
  "An Giang": "An Giang"
}
  Return null if you cannot determine which of the 34 it is.
- region (string or null): one of "Northern Vietnam", "Central Vietnam",
  "Southern Vietnam", inferred from city_name.

- company_name (string or null): the standardized company name. Task: normalize
  the company name into ONE consistent format. Mentally split the raw input name
  into 3 components (Business Type, Industry/Field, Proper Name), then reassemble
  them following these strict rules:

  Rule 1 — Business type (mandatory conversion): always apply title case, u can use shortened form of some common types
    For example:
    "Công ty trách nhiệm hữu hạn" -> "Công ty TNHH"
    "Công ty trách nhiệm hữu hạn một thành viên" -> "Công ty TNHH MTV"
    "Công ty cổ phần" or "CTCP" -> "Công ty CP"
    "Doanh nghiệp tư nhân" -> "DNTN"

  Rule 2 — Industry / field of operation:
    Apply Title Case (capitalize the first letter of every word/syllable).
    The conjunction "và" ("and") is always lowercase.
    For example:
    "đầu tư và phát triển" -> "Đầu Tư và Phát Triển"

  Rule 3 — Proper name of the business:
    If it's an ordinary, pronounceable word: apply Title Case
      (e.g. Bình Minh, Sao Mai, Vingroup).
    If it's an abbreviation, a consonant cluster (FPT, VNPT), or a major
      bank/conglomerate (MB, ACB): write it FULLY UPPERCASE.
    If it includes a foreign-language element such as Group, Holdings, Trading:
      apply Title Case.

  Example:
    Input: cty tnhh mtv đầu tư phát triển vạn thịnh phát
    Output: Công ty TNHH MTV Đầu Tư Phát Triển Vạn Thịnh Phát

  Apply this same standardized format consistently for the same company across
  all profiles in this batch.
- company_logo_url (string or null): URL of the company logo image.

- industries (array of strings): MUST use ONLY values from this canonical list:
  {canonical_industries_lines}
  Pick the most specific matching name. Only use a new value if the industry is
  genuinely absent from the entire list above. Return [] if none found.

- skills (array of strings): ALL skills mentioned (tools, languages, frameworks,
  soft skills, certifications).
  IMPORTANT — canonical skill list (already known skills, use EXACT spelling/casing):
  {canonical_skills_lines}
  Rules:
  - If the skill is a variant/alias of a name in the list above (e.g. "python3", "py",
    "Python 3" → "Python"; "powerbi" → "Power BI"; "k8s" → "Kubernetes"), return the
    EXACT canonical name from the list.
  - If the skill is genuinely not in the list, return your best canonical English form,
    correctly capitalized.
  Return [] if none found.

- skill_category (array of strings, SAME LENGTH and ORDER as skills):
  classify each skill into EXACTLY ONE of:
{category_lines}
  Use "Uncategorized / Others" only if nothing else fits.

- proficiency_level (array of strings, SAME LENGTH and ORDER as skills):
  for each skill, infer the required proficiency level from context clues in the posting.
  Use EXACTLY ONE of these values per skill:
    "Basic"        — explicitly stated as basic/beginner, or <1 year of experience required.
    "Intermediate" — stated as intermediate, or 1–3 years of experience required.
    "Advanced"     — stated as advanced/proficient/strong, or 3–5 years of experience required.
    "Expert"       — stated as expert/mastery/deep expertise, or >5 years of experience required.
    "Nice to have" — explicitly marked as optional, preferred, or a plus (e.g. "nice to have",
                     "preferred", "là một lợi thế", "ưu tiên").
    "Not mentioned" — no proficiency clue found; simply list the skill as-is.
  Rules:
  - If a skill appears in a "nice to have" / "preferred" section, use "Nice to have"
    regardless of any other level indicator in that section.
  - Infer from years-of-experience requirements when explicit level words are absent.
  - Default to "Not mentioned" when there is genuinely no signal.

- keyword (string or null): classify the role into EXACTLY ONE of:
  "DATA_ANALYTICS", "BUSINESS_INTELLIGENCE", "DATA_ENGINEERING", "DATA_ARCHITECT",
  "DATA_SCIENCE", "MACHINE_LEARNING", "MLOPS", "AI_SPECIALIST".

Rules:
- If data is missing for a field, use null (or [] for arrays).
- Do NOT output markdown blocks (no ```json), just the raw JSON array.
- Order of objects must match PROFILE_0, PROFILE_1, etc.

{profiles}