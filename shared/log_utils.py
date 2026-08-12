import os
import logging
from datetime import datetime


def setup_crawler_log(source_name: str) -> logging.Logger:

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%Hh%M")

    archive_dir = os.path.join(base_dir, "logs", "crawling", date_str)
    os.makedirs(archive_dir, exist_ok=True)

    # logs/crawling/2026-06-07/topcv_08h52.log
    log_file = os.path.join(archive_dir, f"{source_name}_{time_str}.log")
    
    log = logging.getLogger(source_name)
    log.setLevel(logging.INFO)
    log.propagate = False

    if not log.handlers:
        formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
        # 2026-06-07 09:35:14,256 - INFO - Browser started successfully
        
        
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)

    return log

def setup_process_log(source_name: str) -> logging.Logger:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    date_str = datetime.now().strftime("%Y-%m-%d")
    time_str = datetime.now().strftime("%Hh%M")
    archive_dir = os.path.join(base_dir, "logs", "process", date_str)
    os.makedirs(archive_dir, exist_ok=True)

    # logs/process/2026-06-25/topcv.log
    log_file = os.path.join(archive_dir, f"{source_name}_{time_str}.log")
    
    log = logging.getLogger(source_name)
    log.setLevel(logging.INFO)
    log.propagate = False
    
    if not log.handlers:
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] -> %(message)s", 
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
        
        # stream_handler = logging.StreamHandler()
        # stream_handler.setFormatter(formatter)
        # log.addHandler(stream_handler)
        
    return log


def setup_orchestration_log(source_name='orchestration') -> logging.Logger:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    date_str = datetime.now().strftime("%Y-%m-%d")
    time_str = datetime.now().strftime("%Hh%M")
    archive_dir = os.path.join(base_dir, "logs", "orchestration", date_str)
    os.makedirs(archive_dir, exist_ok=True)

    # logs/orchestration/2026-06-25/orchestration.log
    log_file = os.path.join(archive_dir, f"{source_name}_{time_str}.log")
    
    log = logging.getLogger(source_name)
    log.setLevel(logging.INFO)
    
    if not log.handlers:
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] -> %(message)s", 
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
        
        # stream_handler = logging.StreamHandler()
        # stream_handler.setFormatter(formatter)
        # log.addHandler(stream_handler)
        
    return log


def setup_testing_log(source_name='testing') -> logging.Logger:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    date_str = datetime.now().strftime("%Y-%m-%d")
    time_str = datetime.now().strftime("%Hh%M")
    archive_dir = os.path.join(base_dir, "logs", "testing", date_str)
    os.makedirs(archive_dir, exist_ok=True)

    # logs/testing/2026-06-25/testing.log
    log_file = os.path.join(archive_dir, f"{source_name}_{time_str}.log")
    
    log = logging.getLogger(source_name)
    log.setLevel(logging.INFO)
    
    if not log.handlers:
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] -> %(message)s", 
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
        
        # stream_handler = logging.StreamHandler()
        # stream_handler.setFormatter(formatter)
        # log.addHandler(stream_handler)
        
    return log

def setup_backup_log(source_name='backup') -> logging.Logger:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    date_str = datetime.now().strftime("%Y-%m-%d")
    time_str = datetime.now().strftime("%Hh%M")
    archive_dir = os.path.join(base_dir, "logs", "backup", date_str)
    os.makedirs(archive_dir, exist_ok=True)

    # logs/backup/2026-06-25/backup.log
    log_file = os.path.join(archive_dir, f"{source_name}_{time_str}.log")
    
    log = logging.getLogger(source_name)
    log.setLevel(logging.INFO)
    
    if not log.handlers:
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] -> %(message)s", 
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        log.addHandler(file_handler)
        
        # stream_handler = logging.StreamHandler()
        # stream_handler.setFormatter(formatter)
        # log.addHandler(stream_handler)
        
    return log