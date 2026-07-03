import json
import pandas as pd
from pathlib import Path
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from shared.processor_utils import parse_date
from shared.log_utils import setup_process_log
from shared.api_utils import GeminiJobExtractor
import hashlib


def run():
    pd.set_option('display.max_colwidth', None)

    log = setup_process_log("linkedin") 

    input_base_dir = Path("/data_job_market_repo/data/bronze/linkedin")
    target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
    log.info(f"Date found: {target_date}")
    input_dir = input_base_dir / f"date={target_date}"
    output_dir = Path("/data_job_market_repo/data/silver/linkedin")
    output_file = output_dir / f"data_{target_date}.parquet"
    output_file.parent.mkdir(parents=True, exist_ok=True)

    records = []
    for input_file in input_dir.glob("*.jsonl"):
        with open(input_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))

    df = pd.json_normalize(records)

    df.rename(columns={
        'job_title':'title',
        'company_avt_url':'company_logo_url',
        'work_type': 'work_type_context'
    }, inplace=True)

    df['posted_date_key'] = df['posted_date'].apply(parse_date).astype(int)
    df['external_id'] = df["job_url"].str.extract(r'(\d+)/?$')

    df = df[['platform', 'job_description', 'company_name', 'posted_date_key', 'job_url', 'external_id', 'company_logo_url', 'location', 'title', 'work_type_context', 'salary_range']]

    UNTOUCH_COLS = [
        'platform',
        'posted_date_key',
        'job_url',
        'external_id',
        'company_name',
        'company_logo_url',
    ]

    extractor = GeminiJobExtractor(
        df=df,
        output_parquet=str(output_file),
        config={
            'untouch': UNTOUCH_COLS,
            'context': ['job_description', 'title', 'location', 'work_type_context', 'salary_range'],
        },
        api_key_list=[os.getenv(f"API_KEY_{i:02d}") for i in range(31, 37)],
        model_list=[os.getenv(f"MODEL_{i:02d}") for i in range(1, 5)],
    )
    df_final, status = extractor.run()

    log.info(f"{target_date}: Extracted {len(df_final)} rows -> {output_file}")
    log.info(status)


if __name__ == "__main__":
    run()
