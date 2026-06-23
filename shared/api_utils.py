import os
os.chdir("f:/data_job_market_repo/shared")
from log_utils import setup_process_log
from google import genai
from google.genai import types
import pandas as pd

class GeminiJobExtractor():
    def __init__(self, df, output_parquet, config_list):
        self.df = df
        self.output_parquet = output_parquet
        self.config_list = config_list
        self.helper_cols = ['is_job_relevant', 'is_data_relevant', 'is_processed', 'error_log']
        self.platform = df.loc[0, 'platform']
        self.log = setup_process_log(self.platform.lower())
        
        # genai config
        self.relevance_check_batch_size = 5
        self.extract_batch_size = 5
        
        self.relevance_check_config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json", # force return json only
            thinking_config=types.ThinkingConfig(thinking_budget=2048),
        )
        
        self.extract_config = types.GenerateContentConfig(
            temperature=0.1,
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=1024),
        )
    
    def has_checkpoint(self) -> bool:
        if os.path.exists(self.output_parquet):
            self.log.info(f"Found checkpoint at {self.output_parquet}, continuing")
            return True
        self.log.info("No checkpoint found, starting refresh")
        return False
    
    # convert a chunk to csv text as inputs for genai
    def convert(self, chunk: pd.DataFrame) -> int | str:
        n = len(chunk)
        profiles = chunk.to_csv(index=False)
        return n, profiles
        
    
    def load_prompt(self):
        pass
    
    
