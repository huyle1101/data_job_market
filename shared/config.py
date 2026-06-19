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

# NOTE: CANONICAL_SKILLS is a SET (not a list). It is matched against by key/fuzzy
# lookup, never indexed positionally, so de-duplication and O(1) membership checks
# matter more than ordering here.
CANONICAL_SKILLS = {
    # --- BỔ SUNG: General Concepts & Macro Skills (Kỹ năng chung & Khái niệm bao quát) ---
    "Data Modeling", "Data Architecture", "Data Engineering", "Data Analysis", 
    "Data Science", "Business Intelligence", "BI", "Machine Learning", 
    "Artificial Intelligence", "AI", "Data Visualization", "Data Warehousing", 
    "Data Integration", "ETL", "ELT", "Big Data", "Cloud Computing", 
    "Data Strategy", "Data Management", "Database Administration", "DBA",

    # Programming & Scripting
    "Python", "SQL", "R", "Scala", "Java", "C++", "Julia", "Bash/Shell Scripting", 
    "PowerShell", "Go", "Golang", "Rust", "JavaScript", "TypeScript", "HTML", 
    "CSS", "PHP", "Ruby", "JSON", "XML", "YAML", "CSV", "Parquet", "ORC", "Avro",
    
    # Databases
    "MySQL", "PostgreSQL", "Oracle DB", "SQL Server", "MSSQL", "SQLite", 
    "MariaDB", "IBM DB2", "MongoDB", "Cassandra", "Redis", "DynamoDB", 
    "Couchbase", "Neo4j", "ArangoDB", "Elasticsearch", "ELK", "Firebase", 
    "CockroachDB", "TiDB", "YugabyteDB",
    
    # Data Warehousing & Lakes
    "Snowflake", "Google BigQuery", "Amazon Redshift", "Azure Synapse Analytics", 
    "Databricks", "Lakehouse", "ClickHouse", "Teradata", "Vertica", "HDFS", 
    "Hive", "Impala", "HBase", "Pig", "Sqoop", "Apache Iceberg", "Apache Hudi", "Delta Lake",
    
    # Big Data & Distributed Processing
    "Apache Spark", "Apache Flink", "MapReduce", "AWS EMR", "Google Cloud Dataproc", 
    "Apache Kafka", "RabbitMQ", "Apache Pulsar", "AWS Kinesis", "Google Pub/Sub", 
    "Spark Streaming", "Faust",
    
    # ETL/ELT & Orchestration
    "Apache Airflow", "Prefect", "Dagster", "Mage", "Luigi", "Apache NiFi", 
    "dbt", "Dataform", "Fivetran", "Airbyte", "Stitch", "Matillion", "Talend", 
    "Pentaho", "Informatica", "IBM DataStage", "AWS Glue", "Azure Data Factory", "GCP Dataflow",
    
    # BI & Visualization
    "Tableau", "Power BI", "Looker", "Metabase", "Superset", "QlikView", 
    "Qlik Sense", "Redash", "Mode Analytics", "Quicksight", "Google Data Studio", 
    "Looker Studio", "IBM Cognos", "Matplotlib", "Seaborn", "Plotly", "Dash", 
    "Bokeh", "Streamlit", "ggplot2", "Shiny",
    
    # Cloud Computing
    "AWS", "Amazon S3", "Amazon EC2", "AWS Lambda", "AWS IAM", "Amazon Athena", "CloudWatch", 
    "GCP", "Google Cloud Storage", "Compute Engine", "Cloud Functions", "Cloud Run", 
    "Microsoft Azure", "Azure Blob Storage", "Azure Functions", "Azure Active Directory",
    
    # Data Modeling Specifics (Kỹ thuật chi tiết)
    "Dimensional Modeling", "Kimball Methodology", "Inmon Methodology", "Data Vault", 
    "Star Schema", "Snowflake Schema", "ERD", "Entity-Relationship Diagram", "OLAP", 
    "OLTP", "CDC", "Change Data Capture", "SCD", "Slowly Changing Dimensions", 
    "Erwin Data Modeler", "Hackolade", "Lucidchart", "dbdiagram",
    
    # Data Governance & Quality
    "Data Lineage", "Data Catalog", "Data Quality", "Master Data Management", "MDM", 
    "Data Privacy", "GDPR", "CCPA", "Alation", "Collibra", "Monte Carlo", 
    "Great Expectations", "Amundsen", "DataHub", "Atlan",
    
    # Machine Learning & AI Specifics
    "Supervised Learning", "Unsupervised Learning", "Reinforcement Learning", "Deep Learning", 
    "NLP", "Natural Language Processing", "Computer Vision", "Time Series Analysis", 
    "A/B Testing", "Recommendation Systems", "Linear Regression", "Logistic Regression", 
    "Decision Trees", "Random Forest", "XGBoost", "LightGBM", "K-Means", "SVM", "PCA", 
    "Neural Networks", "Scikit-Learn", "TensorFlow", "Keras", "PyTorch", "Hugging Face", 
    "OpenCV", "NLTK", "spaCy", "Prophet", "statsmodels", "SciPy", "NumPy", "Pandas", "Polars", 
    "OpenAI API", "LangChain", "LlamaIndex", "Prompt Engineering", "RAG", "Retrieval-Augmented Generation", 
    "Vector Databases", "Pinecone", "Milvus", "Weaviate", "Chroma",
    
    # MLOps & Deployment
    "MLflow", "Kubeflow", "Seldon", "BentoML", "Weights & Biases", "Feature Store", 
    "Feast", "Model Registry", "Data Drift Tracking", "FastAPI", "Flask", "Django",
    
    # DevOps & CI/CD
    "Git", "GitHub", "GitLab", "Bitbucket", "Docker", "Kubernetes", "K8s", "Helm", 
    "GitHub Actions", "GitLab CI", "Jenkins", "CircleCI", "Terraform", "Ansible", 
    "AWS CloudFormation",
    
    # Mathematics & Statistics
    "Probability", "Descriptive Statistics", "Inferential Statistics", "Hypothesis Testing", 
    "p-value", "Linear Algebra", "Calculus", "Optimization",
    
    # Domain Knowledge & Soft Skills
    "Problem Solving", "Critical Thinking", "Storytelling with Data", "Communication", 
    "Presentation", "Project Management", "Agile", "Scrum", "Kanban", 
    "E-commerce Analytics", "Financial Analytics", "Fintech", "Marketing Analytics", 
    "Supply Chain Analytics", "Healthcare Analytics", "Customer Segmentation", 
    "Churn Prediction", "LTV Calculation", "CAC Calculation"
}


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

CANONICAL_INDUSTRIES: list[str] = [
    leaf for leaves in INDUSTRY_CATEGORY_MAP.values() for leaf in leaves
]