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

    log = setup_process_log("facebook") 

    input_base_dir = Path("/data_job_market_repo/data/bronze/facebook")
    target_date = max([d.name.split("=")[1] for d in input_base_dir.glob("date=*")])
    log.info(f"Date found: {target_date}")
    input_dir = input_base_dir / f"date={target_date}"
    output_dir = Path("/data_job_market_repo/data/silver/facebook")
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

    # drop duplicated posts across platforms
    df = df.drop_duplicates(subset=['job_post_detail'], keep='first')

    # calculate posted_at based on scraped_at and relative_posted_time
    def parse_relative_time(time_str):
        if pd.isna(time_str):
            return pd.Timedelta(0)
        
        value = int(''.join(filter(str.isdigit, time_str)))
        unit = ''.join(filter(str.isalpha, time_str)).lower()
        
        if unit == 'h':
            return pd.Timedelta(hours=value)
        elif unit == 'd':
            return pd.Timedelta(days=value)
        elif unit == 'm':
            return pd.Timedelta(minutes=value)
        return pd.Timedelta(0)

    df['scraped_at'] = pd.to_datetime(df['scraped_at'])

    # only apply above function on null cells of posted_at
    df['posted_at'] = df['posted_at'].fillna(
        df['scraped_at'] - df['relative_posted_time'].apply(parse_relative_time)
    )

    df['posted_date_key'] = df['posted_at'].apply(parse_date).astype(int)

    # filter comments that are potentially job description (more than 50 words)
    df['comments'] = df['comments'].apply(
        lambda x: next((c for c in x if len(c.split()) > 50), None) if isinstance(x, list) else None
    )

    # construct job_url
    df['job_url'] = 'https://www.facebook.com/' + df['post_id']

    df['external_id'] = df['job_url'].apply(
        lambda x: hashlib.md5(x.encode()).hexdigest()[:10]
    )

    df.rename(columns={
        'job_post_detail':'job_description'
    }, inplace=True)

    df = df[['platform', 'job_description', 'comments', 'posted_date_key', 'job_url', 'external_id']]

    UNTOUCH_COLS = [
        'platform',
        'posted_date_key',
        'job_url',
        'external_id',
    ]

    extractor = GeminiJobExtractor(
        df=df,
        output_parquet=str(output_file),
        config={
            'untouch': UNTOUCH_COLS,
            'context': ['job_description', 'comments'],
        },
        api_key_list=[os.getenv(f"API_KEY_{i:02d}") for i in range(25, 31)],
        model_list=[os.getenv(f"MODEL_{i:02d}") for i in range(1, 5)],
    )
    df_final, status = extractor.run()

    log.info(f"{target_date}: Extracted {len(df_final)} rows -> {output_file}")
    log.info(status)


if __name__ == "__main__":
    run()
