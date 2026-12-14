from main_orchestrator import (
    log,
    report_run,
    run_finalize_task,
    run_staging_task,
    run_dbt_build,
    run_backup_task,
    run_chunking_and_insert_task,
    run_backfill_embeddings_task,
)
from kaggle_orchestrator import pull_output_task, poll_status_task

KERNEL_SLUG = "quanghuylt/job-market-run-extraction"
def resume():
    pull_output_task.fn(KERNEL_SLUG)

    # 2. finalize + staging
    finalize_result = run_finalize_task.fn()
    log.info(f"Finalize: {finalize_result}")
    if finalize_result["status"] != "success":
        log.error("Finalize failed, stopping")
        return

    staging_result = run_staging_task.fn()
    log.info(f"Staging: {staging_result}")
    if staging_result["status"] != "success":
        log.error("Staging failed, stopping")
        return

    # 3. dbt build
    dbt_result = run_dbt_build.fn()
    log.info(f"dbt: {dbt_result}")

    # 4. backup
    backup_result = run_backup_task.fn()
    log.info(f"Backup: {backup_result}")

    # 5. vector pipeline
    chunking_result = run_chunking_and_insert_task.fn()
    log.info(f"Chunking: {chunking_result}")
    if chunking_result["status"] == "success":
        embedding_result = run_backfill_embeddings_task.fn()
        log.info(f"Embeddings: {embedding_result}")

if __name__ == "__main__":
    try:
        resume()
    except BaseException as e:  # also Ctrl+C
        log.error(f"Resume stopped. Error: {type(e).__name__}: {e}")
        report_run(error=f"{type(e).__name__}: {e}")
        raise
    report_run()