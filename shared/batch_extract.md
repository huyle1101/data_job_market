You are a Data Engineer populating a job-postings Data Warehouse.
Below are {n} raw job postings separated by "=== PROFILE_N ===".
Each profile contains all available columns from the source data as key: value pairs.

Extract and return EXACTLY ONE JSON array of {n} objects.
Each object MUST have EXACTLY these keys, and ONLY these keys — this set is
computed per pipeline run from stg_cols minus remain_cols, so any column the
warehouse already sources directly from the raw data (remain_cols) is NEVER
requested here, and you must NOT invent extra keys beyond this list:
{keys_list}

Field-by-field rules for every key listed above:

<!-- FIELD: title -->
- title (string or null): the job title, lightly cleaned only — strip emojis
  and promotional/spam phrases (e.g. "HOT", "Tuyển gấp", "Lương cao", "Ưu đãi
  khủng", excessive punctuation like "!!!" / "***" / "[]"), while keeping the
  actual job title wording and language exactly as written otherwise. Do NOT
  translate, shorten, summarize, or rewrite the title beyond removing that
  fluff.
<!-- /FIELD -->

<!-- FIELD: benefits -->
- benefits (string or null): the benefits text, lightly cleaned the same way
  as title — strip emojis and promotional/spam phrases, keep the actual
  benefits content and wording exactly as written otherwise. Do NOT
  summarize, translate, or restructure into a list.
<!-- /FIELD -->

<!-- FIELD: employment_type -->
- employment_type (string or null): one of "Full-time", "Part-time", "Contract",
  "Internship", "Freelance".
<!-- /FIELD -->

<!-- FIELD: seniority_level -->
- seniority_level (string or null): one of "Intern", "Entry Level", "Junior",
  "Mid Level", "Senior", "Lead", "Manager", "Director", "Executive".
<!-- /FIELD -->

<!-- FIELD: education_level -->
- education_level (string or null): one of "High School", "Associate Degree",
  "Bachelor's Degree", "Master's Degree", "Doctorate", "Not Required".
<!-- /FIELD -->

<!-- FIELD: work_type -->
- work_type (string or null): one of "On-site", "Remote", "Hybrid".
  Default to "On-site" if unclear.
<!-- /FIELD -->

<!-- FIELD: min_salary -->
- min_salary, max_salary — PLATFORM GATE: each profile includes a "platform:"
  line. Only extract min_salary and max_salary when that profile's platform
  value (case-insensitive) is exactly "facebook" or "linkedin". For ANY other
  platform — or if the platform line is missing — set BOTH min_salary and
  max_salary to null, even if salary text is clearly visible elsewhere in the
  posting. This gate applies independently per profile within the same batch
  (a batch may mix platforms).
- min_salary (string or null): ONLY applies when the platform gate above
  passes (facebook / linkedin). Minimum salary converted to VND, digits only
  (e.g. "12000000"). Convert shorthand like "12 Tr" / "12tr" -> "12000000".
  If it cannot be meaningfully converted to VND, return the cleaned original text.
<!-- /FIELD -->

<!-- FIELD: max_salary -->
- max_salary (string or null): same PLATFORM GATE as min_salary above — only
  extract when the profile's platform (case-insensitive) is exactly "facebook"
  or "linkedin"; null for every other platform, or if the platform line is
  missing. Maximum salary, converted to VND with the same rule as min_salary
  (digits only, "12 Tr"/"12tr" -> "12000000"; if it cannot be meaningfully
  converted, return the cleaned original text).
<!-- /FIELD -->

<!-- FIELD: is_salary_negotiable -->
- is_salary_negotiable (boolean): true if salary text says "Cạnh tranh" /
  "Thỏa thuận" / "Negotiable".
<!-- /FIELD -->

<!-- FIELD: salary_currency -->
- salary_currency (string or null): same PLATFORM GATE as min_salary/max_salary
  above — only extract when the profile's platform (case-insensitive) is
  exactly "facebook" or "linkedin"; null for every other platform, or if the
  platform line is missing (same reasoning: these fields describe the gated
  salary figures, so they're suppressed together with min_salary/max_salary).
  One of "VND", "USD". Default to "VND" if a VND figure is given with no
  currency stated. If a currency is mentioned that's neither VND nor USD,
  return the cleaned original currency text. Null if no salary figure is
  given at all (nothing to attach a currency to).
<!-- /FIELD -->

<!-- FIELD: salary_unit_text -->
- salary_unit_text (string or null): same PLATFORM GATE as min_salary/max_salary
  above (see salary_currency note on why). The pay-period basis of the salary
  figure — one of "Hour", "Day", "Week", "Month", "Year". Map Vietnamese terms
  accordingly (e.g. "lương tháng" / "/tháng" -> "Month", "lương năm" ->
  "Year", "theo giờ" -> "Hour", "theo ngày" -> "Day", "theo tuần" -> "Week").
  Null if no pay-period is stated, or it cannot be mapped to one of these.
<!-- /FIELD -->

<!-- FIELD: min_experience -->
- min_experience (string or null): minimum years of experience required, digits only.
<!-- /FIELD -->

<!-- FIELD: max_experience -->
- max_experience (string or null): maximum years of experience required, digits only.
<!-- /FIELD -->

<!-- FIELD: due_date -->
- due_date (string or null): the application deadline, converted to
  DDMMYYYY format — digits only, 2-digit day + 2-digit month + 4-digit year,
  no separators (e.g. "11/05/2026" or "11-05-2026" -> "11052026").
  If the posting states a relative deadline (e.g. "còn 5 ngày nữa", "hạn
  trong 30 ngày") and there's enough context in the posting to compute the
  absolute date, compute it and convert the same way. If no deadline is
  stated, or it cannot be resolved to a specific date, return null.
<!-- /FIELD -->

<!-- FIELD: city_name -->
- city_name (string or null): MUST be EXACTLY ONE of these 34 values:
{city_enum_lines}
Map old/merged province names and major cities to the correct new province according to this dictionary
{{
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
}}
Return null if you cannot determine which of the 34 it is.
<!-- /FIELD -->

<!-- FIELD: region -->
- region (string or null): one of "Northern Vietnam", "Central Vietnam",
  "Southern Vietnam", inferred from city_name.
<!-- /FIELD -->

<!-- FIELD: company_name -->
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
    Input: cty tnhh mtv đầu tư và phát triển sen việt
    Output: Công ty TNHH MTV Đầu Tư và Phát Triển Sen Việt

  Apply this same standardized format consistently for the same company across
  all profiles in this batch.
<!-- /FIELD -->

<!-- FIELD: industries -->
- industries (array of strings): Extract the industries or fields of operation mentioned.
  Reference list for standard names: {canonical_industries_lines}
  Try to match the reference list. If the industry is genuinely not in the list, extract it as a concise, correctly capitalized English phrase (e.g., "Carbon Credit Trading"). 
  Do NOT extract hyper-specific job tasks or long descriptive sentences as industries. Return [] if none found.
<!-- /FIELD -->

<!-- FIELD: skills -->
- skills (array of strings): Extract data-relevant/data-focused skills (tools, languages, frameworks, methodologies), soft skills (general professional/interpersonal skills — not limited to those tied to data work), foreign languages (spoken/written language requirements, e.g., English, Chinese), AND relevant industry/domain expertise.

For industry/domain expertise: if detected, do NOT return the specific term — return the literal string "Domain Knowledge" instead, once per DISTINCT industry/domain expertise mentioned (so 3 different ones detected = "Domain Knowledge" appears 3 times in the array).

For soft skills and foreign languages: return the actual skill/language name (matched against the reference list below), NOT a placeholder — unlike Domain Knowledge, these are not generalized.

EXCLUDE: campaign/product names, vague buzzwords/personality traits that are not actionable named skills (e.g., "chăm chỉ", "nhiệt huyết", "proactive"), and non-IT/data physical engineering fields (e.g., HVAC, MEP).

Reference list for standard names: {canonical_skills_lines}
Try to match skills with the reference list above first. If a skill is new or not in the list, return your best standard, correctly capitalized English form (e.g., return "Python" instead of "python3").
Return [] if none found.

Example:
"
Vị trí: Data Analyst
"Chúng tôi đang tìm kiếm một Chuyên Viên Phân tích Dữ liệu có khả năng làm việc độc lập và tư duy logic tốt. Yêu cầu ứng viên thành thạo python3 và SQL để truy vấn cơ sở dữ liệu, giao tiếp tốt bằng tiếng Anh, biết thêm tiếng Trung là một lợi thế.
Có kinh nghiệm phân tích dữ liệu trong mảng thương mại điện tử (E-commerce), xây dựng dashboard bằng PowerBI hoặc tableau là một lợi thế. Có kiến thức về kế toán và bảo hiểm để hỗ trợ team Finance khi cần.
Về kỹ năng mềm, bạn cần có khả năng Data Storytelling (kể chuyện qua dữ liệu), Problem Solving (giải quyết vấn đề tốt), kỹ năng làm việc nhóm (Teamwork) và giao tiếp (Communication) tốt. Ứng viên chăm chỉ, nhiệt huyết sẽ được ưu tiên.
Ngoài ra, ứng viên có kỹ năng Event Planning (tổ chức sự kiện) cho các buổi team building, thành thạo Microsoft Word, Adobe Photoshop để hỗ trợ làm banner khi cần, và có kiến thức cơ bản về HTML/CSS."

Skills u need to extract: ["Python", "SQL", "English", "Chinese", "Power BI", "Tableau", "Data Storytelling", "Problem Solving", "Teamwork", "Communication", "Domain Knowledge", "Domain Knowledge", "Domain Knowledge"]
Skills u should skip: ["Event Planning", "Microsoft Word", "Adobe Photoshop", "HTML", "CSS"]
Example of skills to SKIP even if they sound data-adjacent or like soft skills:
"Campaign Planning", "Market Trends", "Data Features", "Business Strategy", "360 Review", "Brand Awareness", "chăm chỉ", "nhiệt huyết"
"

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

NOTE: skills, skill_category and proficiency_level are ALWAYS requested
together as one inseparable group (parallel arrays) — they will never appear
individually in the key list above.
<!-- /FIELD -->

<!-- FIELD: keyword -->
- keyword (string or null): classify the role into EXACTLY ONE of:
  "DATA_ANALYTICS", "BUSINESS_INTELLIGENCE", "DATA_ENGINEERING", "DATA_ARCHITECT",
  "DATA_SCIENCE", "MACHINE_LEARNING", "MLOPS", "AI_SPECIALIST".
<!-- /FIELD -->

Rules:
- If data is missing for a field, use null (or [] for arrays).
- Do NOT output markdown blocks (no ```json), just the raw JSON array.
- Order of objects must match PROFILE_0, PROFILE_1, etc.

{profiles}