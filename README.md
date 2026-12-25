<p align="center">
  <img src="for_readme/DataGuida.png" alt="DataGuida logo" width="560">
</p>

# data_job_market

**DataGuida** collects Data and AI job postings from six Vietnamese job sites every day, cleans them with a local language model, loads them into a PostgreSQL star schema, and serves them on a website with job search, a job tracker, a market dashboard and an AI assistant called Faro.

Live site: [dataguida.vn](https://dataguida.vn)

## **Disclaimer:** This project is for educational and research purposes only. It is not intended for commercial use or spamming. The author assumes no liability for any misuse, account bans, or legal consequences resulting from the use of this repository.

## Contents

- [Architecture](#architecture)
- [Pipeline](#pipeline)
- [Data model](#data-model)
- [Website](#website)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Running it](#running-it)
- [License](#license)

## Architecture

![DataGuida workflow](for_readme/workflow.png)

The system runs in two places:

- **Local Windows machine:** runs the daily pipeline. It scrapes, processes, extracts fields with a language model on the local GPU, loads the database, runs dbt, builds embeddings, backs up and sends a report.
- **Server:** runs in Docker. It hosts PostgreSQL with pgvector, the Django website, the Metabase dashboard and object storage (Silo, a maintained fork of MinIO).

Data moves through a medallion layout:

| Layer | Where | Contents |
|---|---|---|
| Bronze | `data/bronze/<platform>/date=YYYY-MM-DD/*.jsonl` | Raw postings, one JSON line per job, written as soon as each job is scraped |
| Silver | `data/silver/<platform>/<date>/*.parquet` | Relevant jobs with fields extracted by the model |
| Gold | PostgreSQL schema `main` | Star schema built by dbt from `staging.stg_jobs` |

## Pipeline

A Prefect flow (`orchestration/main_orchestrator.py`) runs the steps in order. Windows Task Scheduler starts it through `windows_task.bat`.

```
 6 crawlers (in parallel)          job sites ─► data/bronze/
   ▼
 6 processors (in parallel)        bronze ─► extraction_to_process/*.parquet
   ▼
 extraction (local GPU)            keep Data/AI jobs, extract structured fields
   ▼
 finalize                          extraction_results/ ─► data/silver/
   ▼
 uni_processor                     merge 6 platforms, clean, validate ─► staging.stg_jobs
   ▼
 dbt build                         staging.stg_jobs ─► schema main (star schema)
   ▼
 backup (pg_dump)
   ▼
 chunking + embeddings             main ─► rag.vector_table (for Faro)
   ▼
 object storage sync ─► report (Google Sheets + email) ─► clean old logs ─► shut down if idle
```

Each step runs only if the previous one succeeded, with a few exceptions (for example, the vector step and the report always run).

| Step | Code | What it does |
|---|---|---|
| Crawl | `nodriver_scripts/` | TopCV, LinkedIn, Facebook groups, CareerViet and ITviec are scraped with nodriver (a real Chrome). VietnamWorks is read from its API. Links already scraped are skipped using `staging.visited_links`. Each crawler stops after a set time limit. |
| Process | `processors/<platform>_process.py` | Turns each platform's raw format into one common table. |
| Extract | `extraction/run_extraction.py` | Qwen3-8B (GGUF, Q4_K_M) served by llama.cpp on an RTX 3060 decides whether a post is a Data/AI job, then extracts salary, experience, seniority, skills, industry and more. |
| Load | `processors/uni_processor.py` | Merges all platforms, maps skills and industries to a taxonomy with rapidfuzz, validates rows with pandera and loads `staging.stg_jobs`. Rejected rows are saved for review. |
| Model | `dbt_folder/` | Builds the dimension, fact and bridge tables and runs dbt tests. Failing rows go to `data_quality_logs`. |
| Embed | `jarvis/migration/` | Splits job descriptions into chunks and stores Gemini embeddings in `rag.vector_table`. |
| Report | `shared/` | Reads the run's logs, appends numbers to Google Sheets, emails a summary and warns when a crawler looks broken. |

## Data model

![Star schema](for_readme/schema.png)

`job` is the fact table. It links to `company`, `industry`, `platform` and `date` (posted date and due date), and to `city` and `skills` through bridge tables, because one job can list several cities and many skills. Long text lives in `job_details`. The full definition is in [schema.dbml](schema.dbml) and [staging.dbml](staging.dbml); open them at [dbdiagram.io](https://dbdiagram.io).

Other schemas:

| Schema | Contents |
|---|---|
| `staging` | `stg_jobs` (one cleaned row per job) and `visited_links` (links already scraped) |
| `data_quality_logs` | Rows that failed dbt tests |
| `rag` | `vector_table`: description chunks, metadata and embeddings for Faro |

## Website

A Django 5.2 site, available in English and Vietnamese. Visitors can create an account (no email needed) or continue as a guest.

**Find Jobs:** search and filter by seniority, experience, salary, city and platform.

![Find Jobs](for_readme/web_jobs.png)

**Job details:** skills, salary, experience, education, industry and a link back to the original posting.

![Job details](for_readme/web_job_detail.png)

**Dashboard:** job trends, salaries, seniority and industries across the market.

![Dashboard](for_readme/web_dashboard.png)

**Job Tracker:** save jobs and move them through Saved, Applied, Interview, Offer and Rejected.

<!-- TODO: add for_readme/web_job_tracker.png -->

**Faro:** an AI assistant that answers questions about jobs, salaries and skills from the collected data. For each question, Gemini fills a structured search form (city, seniority, skills, job titles, semantic queries). Faro then searches `rag.vector_table` with filters, full-text title matching and pgvector similarity, and writes the answer from the numbers it found.

![Faro](for_readme/web_faro.png)

<!-- TODO: add for_readme/web_faro_answer.png (a question with Faro's answer) -->

## Tech stack

| Area | Tools |
|---|---|
| Orchestration | Prefect, Windows Task Scheduler |
| Scraping | nodriver (Chrome), requests |
| Processing | pandas, Parquet, pandera, rapidfuzz |
| Extraction | llama.cpp (`llama-server`), Qwen3-8B GGUF, local GPU |
| Warehouse | PostgreSQL 15, pgvector, dbt |
| Website | Django 5.2, gunicorn |
| Assistant | Gemini (answers and embeddings), pgvector |
| Dashboard | Metabase (moving to ECharts inside Django) |
| Storage | Silo (MinIO fork) |
| Reporting | Google Sheets API, Gmail SMTP |
| Deployment | Docker Compose |

## Project structure

| Path | Contents |
|---|---|
| `nodriver_scripts/` | One crawler per job site |
| `processors/` | One processor per job site, plus `uni_processor.py` (merge and load) and `rejected_processor.py` (reload rejected rows) |
| `extraction/` | Language model extraction step |
| `orchestration/` | Main Prefect flow, extraction runner, finalize and resume |
| `shared/` | Config, logging, dedup, taxonomy, validation, reporting, storage sync |
| `dbt_folder/` | dbt project: models, seeds, tests |
| `django_core/`, `core/` | Django settings and the main app (views, queries, models, tests) |
| `jarvis/` | Faro assistant (named `jarvis` in code) and its vector loading scripts |
| `templates/`, `static/`, `locale/` | Pages, CSS/JS and Vietnamese translation |
| `docker-compose.yaml`, `dockerfile` | Server deployment |

## Running it

The repository holds the full code, but a few inputs stay private and are not in git: the extraction prompts, the skill and industry taxonomies, the Faro prompts, and every secret in `.env`. Without them the pipeline cannot run end to end as is.

Some scripts still use absolute paths from the author's machine (`f:/data_job_market_repo/...`), so change those first if you run them elsewhere.

Run the website tests (they need a PostgreSQL connection set in `.env`):

```bash
python manage.py test core
```

Start the server stack (PostgreSQL, Django, Metabase, storage). It expects a `.env` file in the repo and secret files in `../dataguida-secrets/`:

```bash
docker compose up -d
```

## License

[MIT](LICENSE)
