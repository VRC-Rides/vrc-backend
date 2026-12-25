from celery import shared_task


@shared_task
def purge_expired_private_files() -> dict:
    """Daily retention sweep; does nothing unless PRIVATE_FILE_RETENTION_DAYS > 0."""
    from vrcrides.retention import purge_expired_private_files as run

    return run()
