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

> [!IMPORTANT]
> This project is for education and research only. Read the [disclaimer](#disclaimer) before using the code.

## Table of contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Data pipeline](#data-pipeline)
- [Data model](#data-model)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [Testing](#testing)
- [Roadmap](#roadmap)
- [Disclaimer](#disclaimer)
- [License](#license)

## Features

**Website** (English and Vietnamese)

- **Find Jobs:** search postings from all six sites in one place, filtered by seniority, experience, salary, city and platform.
- **Job details:** skills, salary, experience, education, industry and a link to the original posting.
- **Dashboard:** job trends, salaries, skills, seniority and industries across the market.
- **Job Tracker:** save jobs and move them through Saved, Applied, Interview, Offer and Rejected.
- **Faro:** an AI assistant that answers questions about jobs, salaries and skills from the collected data.
- **Accounts without email:** sign up with a username and recover the account with a recovery code, or browse as a guest.

**Pipeline**

- Runs unattended every day, from scraping to the final report.
- Skips links that were already scraped, and picks up files that a failed run left behind.
- Validates rows before loading and tests the warehouse after every build.
- Emails a summary of each run and warns when a crawler looks broken.

**Coming later:** more job sites and new features, such as generating a CV tailored to a specific job. See the [roadmap](#roadmap).

## Screenshots

**Find Jobs**

![Find Jobs page](for_readme/web_jobs.png)

**Job details**

![Job details page](for_readme/web_job_detail.png)

**Dashboard**

<table>
  <tr>
    <th width="50%">Overview</th>
    <th width="50%">Salary Intelligence</th>
  </tr>
  <tr>
    <td valign="top"><img src="for_readme/web_dashboard_01.png" alt="Dashboard, Overview tab"></td>
    <td valign="top"><img src="for_readme/web_dashboard_02.png" alt="Dashboard, Salary Intelligence tab"></td>
  </tr>
</table>

**Faro**

![Faro assistant page](for_readme/web_faro.png)

## Architecture

![DataGuida workflow](for_readme/workflow.png)

The diagram shows ECharts as the dashboard. The live site still uses Metabase; see the [roadmap](#roadmap).

The system runs in two places:

- **Local Windows machine:** runs the whole pipeline, including the language model on its GPU.
- **Server (Docker Compose):** hosts PostgreSQL with pgvector, the Django website, Metabase and object storage (Silo, a maintained fork of MinIO).

Data moves through a medallion layout:

| Layer | Location | Contents |
|---|---|---|
| Bronze | `data/bronze/<platform>/date=YYYY-MM-DD/*.jsonl` | Raw postings, one JSON line per job |
| Silver | `data/silver/<platform>/<date>/*.parquet` | Data and AI jobs with the fields extracted by the model |
| Gold | PostgreSQL schema `main` | Star schema built by dbt from `staging.stg_jobs` |

## Data pipeline

The Prefect flow in [`orchestration/main_orchestrator.py`](orchestration/main_orchestrator.py) runs these steps in order. Windows Task Scheduler starts it.

| # | Step | Code | What it does |
|---|---|---|---|
| 1 | Crawl | `nodriver_scripts/` | Runs six crawlers in parallel, each for up to 60 minutes. Five drive a real Chrome browser with nodriver; VietnamWorks is read from its API. |
| 2 | Process | `processors/<platform>_process.py` | Turns each site's raw format into one common table. |
| 3 | Extract | `extraction/run_extraction.py` | Qwen3-8B, served by llama.cpp, keeps only Data and AI jobs and extracts salary, experience, seniority, skills, industry and more. It then reads each salary again from the posting and corrects values that are clearly wrong. |
| 4 | Finalize | `orchestration/finalize.py` | Writes the extraction results to the silver layer. |
| 5 | Load | `processors/uni_processor.py` | Merges the six platforms, maps skills and industries to a taxonomy with rapidfuzz, validates rows with pandera and loads `staging.stg_jobs`. Rejected rows are saved for review. |
| 6 | Model | `dbt_folder/` | Builds and tests the star schema. Rows that fail a test are kept in their own schema. |
| 7 | Back up | `shared/backup_utils.py` | Dumps the database schemas with `pg_dump`. |
| 8 | Embed | `jarvis/migration/` | Splits job descriptions into chunks and stores their Gemini embeddings in `rag.vector_table`. |
| 9 | Sync and report | `shared/` | Copies data and logs to object storage, adds the run's numbers to Google Sheets, sends the email report and deletes local logs older than 30 days. |

A failure in one crawler or processor does not stop the others. If extraction fails, steps 4 to 7 are skipped; steps 8 and 9 still run. At the end, the machine shuts down if nobody is using it.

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
| Dashboard | Metabase |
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
└── requirements.txt      # Website dependencies
```

## Getting started

### What is not in this repository

The full code is here, but some inputs are private, so a fresh clone does not run end to end. You need to supply your own:

- Extraction prompts: `shared/relevance_prompt.md`, `shared/batch_extract.md` and `shared/salary_check_prompt.md`
- Taxonomies: `shared/skills_taxonomy.json` and `shared/industries_taxonomy.json`
- Faro prompts: `jarvis/retrieval_prompt.md` and `jarvis/augmented_prompt.md`
- SQL that creates the `staging` and `rag` tables
- The script that `windows_task.bat` calls to start the scheduled run
- `.env` and all other credentials

Several scripts also contain absolute paths such as `f:/data_job_market_repo/...`. Change them if your clone is somewhere else.

### Prerequisites

| For | You need |
|---|---|
| Website | Python 3.11, PostgreSQL 15 with pgvector, a Gemini API key |
| Pipeline | All of the above, plus Windows, Google Chrome, the PostgreSQL client tools (`pg_dump`) and an NVIDIA GPU (developed on an RTX 3060 12 GB) |
| Server | Docker with Docker Compose |

### Installation

```powershell
git clone https://github.com/huyle1101/data_job_market.git
cd data_job_market
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

`requirements.txt` covers the website only. For the pipeline, also install:

```powershell
pip install prefect nodriver beautifulsoup4 requests httpx numpy pandas pyarrow pandera rapidfuzz json_repair python-dateutil tiktoken SQLAlchemy dbt-core dbt-postgres minio google-auth certifi
```

For the extraction step, download the Windows CUDA build of [llama.cpp](https://github.com/ggml-org/llama.cpp/releases) and `Qwen3-8B-Q4_K_M.gguf` from [Qwen/Qwen3-8B-GGUF](https://huggingface.co/Qwen/Qwen3-8B-GGUF). Then set `LLAMA_SERVER_DIR` and `MODEL_PATH` in `extraction/run_extraction.py`.

### Configuration

Create a `.env` file in the root folder. Never commit it.

| Variable | Used for |
|---|---|
| `DJANGO_SECRET_KEY` | Django secret key (required) |
| `DB_HOST`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | PostgreSQL connection |
| `DB_PORT`, `PG_PORT` | PostgreSQL port: the website reads `DB_PORT`, the pipeline reads `PG_PORT` |
| `GEMINI_KEY_1` to `GEMINI_KEY_26` | Gemini API keys for Faro; one is enough. The embedding step uses the keys named in `jarvis/migration/backfill_embedding.py`. |
| `RAG_TABLE` | Vector table for Faro: `rag.vector_table` |
| `FACEBOOK_PASSWORD`, `ITVIEC_EMAIL`, `ITVIEC_PASSWORD` | Crawler logins |
| `SCHEMAS_TO_BACKUP`, `BACKUP_DIR` | Schemas to dump (separated by commas) and the folder for the dumps |
| `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY` | Object storage |
| `GOOGLE_SHEETS_ID`, `GOOGLE_SERVICE_ACCOUNT_FILE` | Google Sheets report (optional) |
| `EMAIL_ADDRESS`, `EMAIL_APP_PASSWORD`, `EMAIL_TO` | Email report (optional) |

Pipeline settings such as search keywords, crawl time and automatic shutdown are in [`shared/config.py`](shared/config.py). dbt also needs a profile named `dbt_folder` in `~/.dbt/profiles.yml`.

### Run the website

The job pages and Faro read from the `main` and `rag` schemas, so they need data loaded by the pipeline.

```powershell
$env:DJANGO_INSECURE_COOKIES = "1"   # allows login over plain http://localhost
python manage.py migrate
python manage.py runserver --insecure
```

Open <http://localhost:8000>. The `--insecure` flag makes Django serve the static files while `DEBUG` is off. Use both settings for local development only.

### Run the pipeline

Build the whole warehouse once, including the static tables (`date`, `city`, `platform`) that the daily run skips:

```powershell
cd dbt_folder
dbt deps
dbt build
cd ..
```

Then start the flow:

```powershell
python orchestration/main_orchestrator.py
```

> [!WARNING]
> After the flow finishes, the computer shuts down once nobody has used it for 15 minutes. Set `AUTO_SHUTDOWN = False` in `shared/config.py` to turn this off.

If a run stops after the processing step, continue from extraction without crawling again:

```powershell
python orchestration/resume.py
```

### Deploy the server stack

`docker-compose.yaml` starts PostgreSQL, the website, Metabase and object storage. Besides `.env`, it reads `postgres.env`, `metabase.env` and `minio.env` from `../dataguida-secrets/`, outside the repository. The database roles and databases named in the file must exist.

```bash
docker compose up -d --build
```

## Testing

The website tests need a PostgreSQL user that is allowed to create databases, because Django creates a temporary test database:

```powershell
python manage.py test core
```

The warehouse tests run as part of `dbt build`. To run them alone:

```powershell
cd dbt_folder
dbt test
```

## Roadmap

Planned, not available yet:

- **More job sources:** add crawlers for more job sites beyond the current six.
- **CV generation:** create a CV tailored to a specific job posting.
- **More website features** for job seekers.
- **New dashboard:** replace the embedded Metabase dashboard with ECharts charts inside Django.

## Disclaimer

This project is for educational and research purposes only. It is not intended for commercial use or spamming. The author assumes no liability for any misuse, account bans, or legal consequences resulting from the use of this repository.

DataGuida is not affiliated with any of the job sites it reads. Job postings belong to their original publishers.

## License

The source code is released under the [MIT License](LICENSE).

The license does not cover job postings, third-party logos and trademarks, or the DataGuida name and logo. Dependencies keep their own licenses; in particular, the crawlers use [nodriver](https://github.com/ultrafunkamsterdam/nodriver), which is licensed under AGPL-3.0.
