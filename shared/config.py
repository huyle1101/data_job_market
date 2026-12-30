# How long each crawler may run, in seconds. It then stops by itself and keeps what it has saved.
CRAWL_RUNTIME = 60 * 60

# Shutting down the computer after the pipeline. False: never.
AUTO_SHUTDOWN = True
# Only if the mouse and keyboard were not used for this long, in seconds.
SHUTDOWN_IDLE_SECONDS = 15 * 60
# A message then announces the shutdown for this long. Using the mouse or keyboard cancels it.
SHUTDOWN_WAIT_SECONDS = 5 * 60
# If the computer is in use, the shutdown waits until it is not. It stops waiting this long
# before the next scheduled run. Keep the times the same as in the Windows task.
PIPELINE_START_TIMES = ("11:30", "18:00", "22:30")
SHUTDOWN_STOP_BEFORE_SECONDS = 30 * 60

# How long a step waits for the database, MinIO or the internet to come back.
NETWORK_WAIT_SECONDS = 10 * 60

# How many of the newest date folders the processors and the staging load look at.
# Files already handled are skipped, so a day whose run failed is caught up by the next run.
PROCESS_RECENT_DAYS = 2

# Fields that shared/crawl_health.py should no longer warn about, because the website removed them.
FIELD_ALERT_IGNORE = {
    "careerviet": ["applicantLocationRequirements"],  # gone from job-posting-schema since 2026-12-11, not used
}

SEARCH_KEYWORDS = [
    # 1. DATA CORE
    # Data Analyst
    "data-analyst",
    "intern-data-analyst",
    
    # Data Engineer
    "data-engineer",
    "intern-data-engineer",
    
    # Data Scientist
    "data-scientist",
    "intern-data-scientist",
    
    # Data Architect
    "data-architect",
    "data-infrastructure-architect",
    "intern-data-architect",

    # 2. BUSINESS INTELLIGENCE & ANALYTICS
    # BI Analyst
    "bi-analyst",
    "intern-bi-analyst",
    
    # BI Developer / Engineer
    "bi-developer",
    "bi-engineer",
    "intern-bi-developer",
    "intern-bi-engineer",
    
    # Analytics Engineer
    "analytics-engineer",
    "intern-analytics-engineer",

    # 3. MACHINE LEARNING / AI CLASSIC
    # ML / AI Engineer
    "ml-engineer",
    "ai-engineer",
    "intern-ml-engineer",
    "intern-ai-engineer",
    
    # MLOps
    "mlops-engineer",
    "intern-mlops-engineer",
    
    # Specialized AI Roles
    "computer-vision-engineer",
    "nlp-engineer",
    "ai-researcher",
    "research-scientist",
    "intern-computer-vision-engineer",
    "intern-nlp-engineer",
    "intern-ai-researcher",

    # 4. GENERATIVE AI
    "llm-engineer",
    "intern-llm-engineer"
]

STG_COLS = [
    'platform', 'keyword', 'external_id', 'job_url',

    'title', 'job_description', 'benefits',
    'employment_type', 'seniority_level', 'education_level', 'work_type',

    'posted_date_key', 'due_date_key',

    'min_salary', 'max_salary', 'is_salary_disclosed',
    'salary_currency', 'salary_unit_text',

    'min_experience', 'max_experience',

    'city_name',

    'company_name', 'company_logo_url', 'company_external_id',

    'industry', 'industry_category',
    'skills', 'skill_category', 'proficiency_level',

    'scraped_at', 'extracted_at']
# inserted_at



PLATFORM_NAMES = ["LinkedIn", "Facebook", "CareerViet", "ITviec", "TopCV", "VietnamWorks"]
 
KEYWORDS = [
    "Data Analytics", "Business Intelligence", "Data Engineering",
    "Data Architect", "Data Science", "Machine Learning", "MLOps", "AI Specialist", "Others"
]
 
EMPLOYMENT_TYPES = ["Full-time", "Part-time", "Contract", "Internship", "Freelance"] 
SENIORITY_LEVELS = ["Intern", "Junior", "Mid Level", "Senior", "Manager"] 
EDUCATION_LEVELS = [
    "High School", "Associate Degree", "Bachelor's Degree",
    "Master's Degree", "Doctorate", "Not Required",
]
WORK_TYPES = ["On-site", "Remote", "Hybrid"]
 
SALARY_CURRENCIES = ["VND", "USD"]
SALARY_UNITS = ["Hour", "Day", "Week", "Month", "Year", "Project"]
 
CITY_NAMES = [
    "Hanoi", "Hue", "Lai Chau", "Dien Bien", "Son La", "Lang Son", "Quang Ninh",
    "Thanh Hoa", "Nghe An", "Ha Tinh", "Cao Bang", "Tuyen Quang", "Lao Cai",
    "Thai Nguyen", "Phu Tho", "Bac Ninh", "Hung Yen", "Hai Phong", "Ninh Binh",
    "Quang Tri", "Da Nang", "Quang Ngai", "Gia Lai", "Khanh Hoa", "Lam Dong",
    "Dak Lak", "Ho Chi Minh City", "Dong Nai", "Tay Ninh", "Can Tho", "Vinh Long",
    "Dong Thap", "Ca Mau", "An Giang", 
]
 
INDUSTRY_CATEGORIES = [
    "Information Technology & Telecommunications", "Finance & Banking",
    "Retail & Consumer Goods", "Healthcare & Life Sciences",
    "Manufacturing & Production", "Logistics & Supply Chain",
    "Education & Training", "Real Estate & Construction",
    "Media, Entertainment & Marketing", "Business Services & Consulting",
    "Energy, Resources & Utilities", "Hospitality, Travel & Tourism", "Uncategorized / Others",
]
 
SKILL_CATEGORIES = [
    "Programming Language", "Database & Storage", "Data Integration & Orchestration",
    "BI and Visualization", "Data Storytelling", "Machine Learning, AI & Data Science",
    "Mathematics & Statistics", "Software Engineering Principles", "Cloud Platform",
    "DevOps & SysAdmin", "Data Governance & Management", "Domain Knowledge",
    "Soft Skill", "Foreign Language", "Uncategorized / Others",
]
 
PROFICIENCY_LEVELS = ["Basic", "Intermediate", "Advanced", "Expert", "Nice to have", "Not Mentioned"]


WARD_DISTRICT_TO_CITY = {'cu chi': 'Ho Chi Minh City',
 'hoc mon': 'Ho Chi Minh City',
 'binh chanh': 'Ho Chi Minh City',
 'nha be': 'Ho Chi Minh City',
 'can gio': 'Ho Chi Minh City',
 'thu duc': 'Ho Chi Minh City',
 'ben cat': 'Ho Chi Minh City',
 'thu dau mot': 'Ho Chi Minh City',
 'di an': 'Ho Chi Minh City',
 'thuan an': 'Ho Chi Minh City',
 'tan uyen': 'Ho Chi Minh City',
 'vung tau': 'Ho Chi Minh City',
 'ba ria': 'Ho Chi Minh City',
 'con dao': 'Ho Chi Minh City',
 'bien hoa': 'Dong Nai',
 'long khanh': 'Dong Nai',
 'long thanh': 'Dong Nai',
 'nhon trach': 'Dong Nai',
 'dong xoai': 'Dong Nai',
 'phuoc long': 'Dong Nai',
 'binh long': 'Dong Nai',
 'tan an': 'Tay Ninh',
 'kien tuong': 'Tay Ninh',
 'ben luc': 'Tay Ninh',
 'duc hoa': 'Tay Ninh',
 'hoa thanh': 'Tay Ninh',
 'trang bang': 'Tay Ninh',
 'ninh kieu': 'Can Tho',
 'cai rang': 'Can Tho',
 'soc trang city': 'Can Tho',
 'vinh chau': 'Can Tho',
 'nga nam': 'Can Tho',
 'vi thanh': 'Can Tho',
 'nga bay': 'Can Tho',
 'ben tre city': 'Vinh Long',
 'ba tri': 'Vinh Long',
 'vinh long city': 'Vinh Long',
 'binh minh': 'Vinh Long',
 'tra vinh city': 'Vinh Long',
 'duyen hai': 'Vinh Long',
 'my tho': 'Dong Thap',
 'go cong': 'Dong Thap',
 'cai be': 'Dong Thap',
 'cao lanh': 'Dong Thap',
 'sa dec': 'Dong Thap',
 'hong ngu': 'Dong Thap',
 'bac lieu city': 'Ca Mau',
 'gia rai': 'Ca Mau',
 'ca mau city': 'Ca Mau',
 'nam can': 'Ca Mau',
 'long xuyen': 'An Giang',
 'chau doc': 'An Giang',
 'rach gia': 'An Giang',
 'ha tien': 'An Giang',
 'phu quoc': 'An Giang',
 'nha trang': 'Khanh Hoa',
 'cam ranh': 'Khanh Hoa',
 'ninh hoa': 'Khanh Hoa',
 'phan rang thap cham': 'Khanh Hoa',
 'phan rang': 'Khanh Hoa',
 'phan thiet': 'Lam Dong',
 'la gi': 'Lam Dong',
 'da lat': 'Lam Dong',
 'bao loc': 'Lam Dong',
 'gia nghia': 'Lam Dong',
 'buon ma thuot': 'Dak Lak',
 'buon ho': 'Dak Lak',
 'tuy hoa': 'Dak Lak',
 'song cau': 'Dak Lak',
 'pleiku': 'Gia Lai',
 'an khe': 'Gia Lai',
 'ayun pa': 'Gia Lai',
 'quy nhon': 'Gia Lai',
 'an nhon': 'Gia Lai',
 'kon tum city': 'Quang Ngai',
 'quang ngai city': 'Quang Ngai',
 'duc pho': 'Quang Ngai',
 'tam ky': 'Da Nang',
 'hoi an': 'Da Nang',
 'lien chieu': 'Da Nang',
 'hai chau': 'Da Nang',
 'son tra': 'Da Nang',
 'dong hoi': 'Quang Tri',
 'dong ha': 'Quang Tri',
 'quang tri city': 'Quang Tri',
 'phu ly': 'Ninh Binh',
 'ninh binh city': 'Ninh Binh',
 'tam diep': 'Ninh Binh',
 'nam dinh city': 'Ninh Binh',
 'hai duong city': 'Hai Phong',
 'chi linh': 'Hai Phong',
 'hong bang': 'Hai Phong',
 'le chan': 'Hai Phong',
 'do son': 'Hai Phong',
 'hung yen city': 'Hung Yen',
 'thai binh city': 'Hung Yen',
 'bac ninh city': 'Bac Ninh',
 'bac giang city': 'Bac Ninh',
 'viet yen': 'Bac Ninh',
 'viet tri': 'Phu Tho',
 'vinh yen': 'Phu Tho',
 'phuc yen': 'Phu Tho',
 'hoa binh city': 'Phu Tho',
 'bac kan city': 'Thai Nguyen',
 'thai nguyen city': 'Thai Nguyen',
 'song cong': 'Thai Nguyen',
 'lao cai city': 'Lao Cai',
 'sa pa': 'Lao Cai',
 'yen bai city': 'Lao Cai',
 'nghia lo': 'Lao Cai',
 'tuyen quang city': 'Tuyen Quang',
 'ha giang city': 'Tuyen Quang'}