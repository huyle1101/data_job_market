<p align="center">
  <a href="https://dataguida.vn"><img src="for_readme/DataGuida.jpg" alt="DataGuida logo" width="560"></a>
</p>

<h1 align="center">DataGuida</h1>

<p align="center">
  A daily pipeline and website for the Data and AI job market in Vietnam.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white" alt="Python 3.11">
  <img src="https://img.shields.io/badge/Django-5.2-092E20?logo=django&logoColor=white" alt="Django 5.2">
  <img src="https://img.shields.io/badge/PostgreSQL-15-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 15">
  <img src="https://img.shields.io/badge/dbt-1.12-FF694B?logo=dbt&logoColor=white" alt="dbt 1.12">
  <img src="https://img.shields.io/badge/Prefect-3-070E10?logo=prefect&logoColor=white" alt="Prefect 3">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://dataguida.vn"><strong>Live site: dataguida.vn</strong></a>
</p>

DataGuida collects Data and AI job postings from six job sites every day: TopCV, LinkedIn, Facebook groups, CareerViet, ITviec and VietnamWorks. A language model running on a local GPU turns each posting into structured fields, dbt builds a PostgreSQL star schema from them, and a Django website puts the result in front of job seekers. More job sites will be added over time.

> **Important:** This project is for education and research only. Read the [disclaimer](#disclaimer) before using the code.

## Table of contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Data model](#data-model)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Running the code](#running-the-code)
- [Testing](#testing)
- [Roadmap](#roadmap)
- [Disclaimer](#disclaimer)
- [License](#license)
- [System requirements](#system-requirements)

## Features

**Website** (English and Vietnamese)

- **Find Jobs:** search postings from all six sites in one place, filtered by seniority, experience, salary, city and platform.
- **Job details:** skills, salary, experience, education, industry and a link to the original posting.
- **Dashboard:** job trends, salaries, skills information across the market.
- **Job Tracker:** save jobs and track them.
- **Faro:** an AI assistant built on RAG that answers questions about jobs, salaries and skills from the collected data.

**Coming later:** more job sites and new features, such as generating a CV tailored to a specific job. See the [roadmap](#roadmap).

## Screenshots

**Find Jobs**

![Find Jobs page](for_readme/web_jobs.png)

**Job details**

![Job details page](for_readme/web_job_detail.png)

**Dashboard: Overview**

![Dashboard, Overview tab: key numbers and jobs per month](for_readme/web_dashboard_overview.png)
![Dashboard, Overview tab: seniority, work type, industry, city and education](for_readme/web_dashboard_overview_more.png)

**Dashboard: Salary & skills**

![Dashboard, Salary and skills tab: key numbers and salary per month](for_readme/web_dashboard_salary.png)
![Dashboard, Salary and skills tab: salary ranges, industries, seniority and top skills](for_readme/web_dashboard_salary_more.png)
![Dashboard, Salary and skills tab: proficiency by skill group](for_readme/web_dashboard_salary_skills.png)

**Faro**

![Faro assistant page](for_readme/web_faro.png)

## Architecture

![DataGuida workflow](for_readme/workflow.png)

The system runs in two places:

- **Local Windows machine:** runs the whole pipeline, including the language model on its GPU.
- **Server (Docker Compose):** hosts PostgreSQL with pgvector, the Django website and object storage (Silo, a maintained fork of MinIO).

Windows Task Scheduler starts the pipeline three times a day, and the Prefect flow in [`orchestration/main_orchestrator.py`](orchestration/main_orchestrator.py) runs the steps below in order, with nobody at the keyboard.

### 1. Crawl

Six crawlers in [`nodriver_scripts/`](nodriver_scripts) run in parallel, each for up to 60 minutes.

- **Where they look:** TopCV, LinkedIn, CareerViet, ITviec and VietnamWorks are searched with about 30 Data and AI job titles. On Facebook, the crawler reads the posts of the job groups its account has joined.
- **How they read:** five crawlers drive a real Chrome browser with nodriver. VietnamWorks is read through its search API.
- **Only new jobs:** every scraped link is recorded in the table `staging.visited_links`, and a link that is already there is skipped.
- **Nothing lost halfway:** each job is written to the bronze layer as soon as it is scraped, so a crawler that stops early loses at most the job it was reading.

### 2. Extract with a local AI model

The scripts in [`processors/`](processors) first turn each site's raw format into one common table. Then [`extraction/run_extraction.py`](extraction/run_extraction.py) starts **Qwen3-8B** (GGUF, Q4_K_M) on the local GPU with llama.cpp. No posting is sent to an outside AI service in this step. The model works in three passes:

1. **Relevance:** decides whether the posting is a Data or AI job. For Facebook, it also decides whether the post is a job ad at all.
2. **Extraction:** fills in what the site does not provide, such as seniority, experience, work type, skills and industry. Values the site does provide are kept. An unusable answer is retried up to two times, with the output forced into a fixed JSON schema.
3. **Salary check:** reads the salary from the posting again, without seeing the stored value. The stored salary is corrected only if it is clearly wrong and the posting's own words support the new one.

Finally, [`orchestration/finalize.py`](orchestration/finalize.py) maps skills and industries to a shared taxonomy with rapidfuzz and writes the result to the silver layer.

### 3. Validate

[`processors/uni_processor.py`](processors/uni_processor.py) merges the six platforms, keeps only the relevant jobs, cleans salaries and removes duplicates. Every row must then pass a pandera schema:

- required fields are present, and columns have the right type;
- categories such as city, seniority and work type only contain allowed values;
- minimum salary and experience are not above the maximum;
- each skill has a category and a proficiency level.

Rows that fail are saved to `data/staging/rejected/` with the reason. The other rows continue.

### 4. Load and build

1. **Load:** valid rows go into `staging.stg_jobs` in one transaction. Jobs that are already in the table are skipped.
2. **Build:** `dbt build` updates the star schema in the `main` schema with the new jobs.
3. **Test:** in the same command, dbt checks unique and missing keys, links between tables, allowed values and column types. Rows that fail a test are stored in their own schema, and the tables that depend on the failing one are not built.
4. **Back up:** after a successful build, `pg_dump` saves the database. The last two dumps are kept.

### 5. Update the website

There is no separate publishing step:

- **Find Jobs and job details** read the `main` schema directly, so new jobs appear as soon as dbt has finished.
- **Dashboard** reads the same tables and draws them with ECharts. Its numbers are cached for 10 minutes.
- **Faro** needs one more step: the scripts in [`jarvis/migration/`](jarvis/migration) split the new job descriptions into chunks and store their Gemini embeddings in `rag.vector_table`.

### 6. Logs and storage

Every run writes its logs to its own folder, `logs/<date>/<time>/`, with one subfolder each for crawling, processing, extraction, orchestration and backup. At the end of the run, its numbers are added to Google Sheets and a summary is sent by email, with a warning if a crawler looks broken.

Data is stored in three layers:

| Layer | Location | Format | Contents | Second copy |
|---|---|---|---|---|
| Bronze | `data/bronze/<platform>/date=YYYY-MM-DD/` | JSONL | Raw postings, one per line | Silo on the server |
| Silver | `data/silver/<platform>/<date>/` | Parquet | Processed postings with the fields extracted by the model, each marked as relevant or not | Silo on the server |
| Gold | Schema `main` on the server | PostgreSQL tables | Star schema built by dbt | `pg_dump` files |

After every run, new data and log files are copied to Silo, the object storage on the server. The pipeline never deletes anything there. Local logs are deleted after 30 days, and only if Silo has the same file.

### When a step fails

- One failing crawler or processor does not stop the others.
- If the extraction fails, nothing is loaded or built. Embedding, storage and the report still run.
- Files that were not processed or loaded are picked up by the next run, as long as they are from the two newest days of data.

### How Faro answers a question

1. Gemini turns the question into a structured search form: city, seniority, skills, job titles and semantic queries.
2. Faro searches `rag.vector_table` with SQL filters, full-text matching on job titles and pgvector cosine similarity.
3. Gemini writes the answer from the results only, and the matching jobs are listed below it.

## Data model

![Star schema](for_readme/schema.png)

`job` is the fact table. It links to `company`, `industry`, `platform` and `date` (posted date and due date). Because one job can list several cities and many skills, `city` and `skills` are linked through the bridge tables `bridge_job_city` and `bridge_job_skill`. Long text lives in `job_details`.

The full definitions are in [`schema.dbml`](schema.dbml) and [`staging.dbml`](staging.dbml), which can be opened at [dbdiagram.io](https://dbdiagram.io).

| Schema | Contents |
|---|---|
| `staging` | `stg_jobs` (cleaned postings, the input for dbt) and `visited_links` (links already scraped) |
| `main` | The star schema |
| `rag` | `vector_table`: description chunks, metadata and embeddings for Faro |

## Tech stack

| Area | Tools |
|---|---|
| Orchestration | Prefect, Windows Task Scheduler |
| Scraping | nodriver (Chrome), Beautiful Soup, requests |
| Processing | pandas, Parquet, pandera, rapidfuzz |
| Extraction | llama.cpp (`llama-server`), Qwen3-8B GGUF (Q4_K_M) |
| Warehouse | PostgreSQL 15, pgvector, dbt |
| Website | Django 5.2, gunicorn |
| AI assistant | Gemini, pgvector |
| Dashboard | ECharts |
| Object storage | Silo (MinIO fork) |
| Reporting | Google Sheets API, email |
| Deployment | Docker Compose |

## Project structure

```text
.
├── nodriver_scripts/     # One crawler per job site
├── processors/           # One processor per site, plus the merge and load step
├── extraction/           # Language model extraction
├── orchestration/        # Prefect flow, finalize step and resume script
├── shared/               # Config, logging, dedup, taxonomy, validation, backup, reports
├── dbt_folder/           # dbt project: models, seeds and tests
├── jarvis/               # Faro assistant (named "jarvis" in the code)
│   └── migration/        # Chunking and embedding scripts
├── core/                 # Django app: views, queries, models and tests
├── django_core/          # Django settings and root URLs
├── templates/            # HTML pages
├── static/               # CSS, JavaScript and images
├── locale/               # Vietnamese translation
├── for_readme/           # Images used in this README
├── schema.dbml           # Star schema definition
├── staging.dbml          # Staging table definition
├── docker-compose.yaml   # Server stack
├── dockerfile            # Website image
├── requirements.txt      # Website dependencies
└── requirements-pipeline.txt  # Pipeline dependencies
```

## Running the code

This repository is meant for reading and reference. The prompts, taxonomies and credentials are private, so a fresh clone does not run end to end. To see the project in action, visit [dataguida.vn](https://dataguida.vn).

The packages are listed in `requirements.txt` for the website and `requirements-pipeline.txt` for the pipeline.

> **Warning:** After a pipeline run, the computer shuts down once nobody has used it for 15 minutes. Set `AUTO_SHUTDOWN = False` in `shared/config.py` to turn this off.

## Testing

- **Website:** `python manage.py test core`, with a PostgreSQL user that is allowed to create databases.
- **Warehouse:** `dbt test` in `dbt_folder/`. The same tests also run in every `dbt build`.

## Roadmap

Planned, not available yet:

- **More job sources:** add crawlers for more job sites beyond the current six.
- **CV generation:** create a CV tailored to a specific job posting.
- **More website features** for job seekers.

## Disclaimer

This project is for educational and research purposes only. It is not intended for commercial use or spamming. The author assumes no liability for any misuse, account bans, or legal consequences resulting from the use of this repository.

DataGuida is not affiliated with any of the job sites it reads. Job postings belong to their original publishers.

## License

The source code is released under the [MIT License](LICENSE).

The license does not cover job postings, third-party logos and trademarks, or the DataGuida name and logo. Dependencies keep their own licenses; in particular, the crawlers use [nodriver](https://github.com/ultrafunkamsterdam/nodriver), which is licensed under AGPL-3.0.

## System requirements

These are the requirements for the machine that runs the pipeline. It has only been run on the machine in the last column, so weaker hardware is untested.

| Component | Required | Developed on |
|---|---|---|
| Operating system | Windows 10 or 11, 64-bit | Windows 11 Pro, 64-bit |
| Processor | 64-bit x86, 6 cores; AVX-512 is not needed | AMD Ryzen 5 5500, 3.60 GHz |
| Memory | 16 GB | 16 GB, 2400 MT/s |
| Graphics card | NVIDIA with 12 GB of VRAM and a driver that supports CUDA 12.4 | NVIDIA GeForce RTX 3060, 12 GB |
| Storage | 20 GB free, SSD recommended | 477 GB, 134 GB used |
| Network | Stable internet connection for crawling and for reaching the server | |

- **Graphics card:** the model file (4.7 GB) and its cache (about 3.9 GB) must both fit in VRAM. With less VRAM, lower `KV_CACHE_TOKENS` and `N_PARALLEL` in `extraction/run_extraction.py`.
- **Storage:** the model and llama.cpp take about 6 GB. Data, logs and backups take about 3 GB so far and keep growing.
- **Website only:** running just the website does not need a graphics card.
