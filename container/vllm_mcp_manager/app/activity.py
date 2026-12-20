from pathlib import Path


def reset_activity(handler):
    handler.acquire()
    try:
        handler.flush()
        handler.stream.seek(0)
        handler.stream.truncate()
        handler.flush()
        for index in range(1, handler.backupCount + 1):
            Path(f"{handler.baseFilename}.{index}").unlink(missing_ok=True)
    finally:
        handler.release()
