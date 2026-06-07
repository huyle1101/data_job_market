import os
import logging
from datetime import datetime


def setup_crawler_log(source_name: str) -> logging:
    
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    archive_dir = os.path.join(base_dir, "logs", source_name, "crawling")
    os.makedirs(archive_dir, exist_ok=True)
    
    # topcv_2026-06-07_08h52.log
    timestamp = datetime.now().strftime("%Y-%m-%d_%Hh%M")
    log_file = os.path.join(archive_dir, f"{source_name}_{timestamp}.log")
    
    log = logging.getLogger(source_name)
    log.setLevel(logging.INFO)

    if not log.handlers:
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
        # 2026-06-07 09:35:14,256 - INFO - Browser started successfully
        
        
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)

    return log