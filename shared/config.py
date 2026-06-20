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


# Industries, grouped under the 12 broad parent categories used for the
# `industry_category` warehouse column. CANONICAL_INDUSTRIES (the flat list used
# for fuzzy-matching LLM-extracted industries) is derived from this map below, so
# this is the single source of truth for both the leaf list and its grouping.
INDUSTRY_CATEGORY_MAP: dict[str, list[str]] = {
    "Information Technology & Telecommunications": [
        "Software Development", "IT Services & Consulting", "Hardware & Networking",
        "Telecommunications", "Cybersecurity", "AI & Machine Learning", "Cloud Computing Services",
    ],
    "Finance & Banking": [
        "Banking", "Insurance", "Fintech", "Investment & Asset Management",
        "Accounting & Auditing", "Consumer Finance",
    ],
    "Retail & Consumer Goods": [
        "E-commerce", "Supermarkets & Convenience Stores", "Fashion & Apparel Retail",
        "Consumer Electronics Retail", "FMCG (Fast-Moving Consumer Goods)", "Wholesale Trade",
    ],
    "Healthcare & Life Sciences": [
        "Hospitals & Clinics", "Pharmaceuticals", "Medical Devices",
        "Biotechnology", "Healthcare Services",
    ],
    "Manufacturing & Production": [
        "Automotive", "Electronics Manufacturing", "Food & Beverage Production",
        "Textiles & Garments", "Heavy Machinery & Equipment", "Chemical Manufacturing",
    ],
    "Logistics & Supply Chain": [
        "Transportation & Freight", "Warehousing", "Express Delivery (Last-mile)",
        "Maritime & Aviation", "Supply Chain Management",
    ],
    "Education & Training": [
        "Edtech", "K-12 Education", "Higher Education",
        "Language Centers", "E-learning & Vocational Training",
    ],
    "Real Estate & Construction": [
        "Property Development", "Construction & Engineering", "Real Estate Brokerage",
        "Facility Management", "Architecture & Planning",
    ],
    "Media, Entertainment & Marketing": [
        "Digital Marketing & Advertising", "Media & Broadcasting", "Gaming & Esports",
        "Event Management", "Public Relations (PR)",
    ],
    "Business Services & Consulting": [
        "Management Consulting", "HR & Recruitment Services", "Legal Services",
        "Outsourcing / BPO (Business Process Outsourcing)", "Market Research",
    ],
    "Energy, Resources & Utilities": [
        "Oil & Gas", "Renewable Energy", "Utilities (Water, Electricity, Gas)", "Mining & Metals",
    ],
    "Hospitality, Travel & Tourism": [
        "Hotels & Resorts", "Travel Agencies & Tour Operators",
        "Food & Beverage (Restaurants/Cafes)", "Airlines & Aviation",
    ],
}