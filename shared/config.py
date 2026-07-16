SEARCH_KEYWORDS = [
    # 1. DATA CORE
    # Data Analyst
    "data-analyst",
    "data-operations-analyst",
    "intern-data-analyst",
    
    # Data Engineer
    "data-engineer",
    "data-pipeline-engineer",
    "intern-data-engineer",
    
    # Data Scientist
    "data-scientist",
    "data-science-specialist",
    "intern-data-scientist",
    "intern-data-science-specialist",
    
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

    'scraped_at', 'extracted_at'
]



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