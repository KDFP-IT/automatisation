import os
from pathlib import Path
import shutil
import time
from uuid import uuid4


WORD_TIMEOUT_SECONDS = 240
HEARTBEAT_MAX_AGE_SECONDS = 120


class WordUnavailable(RuntimeError):
    pass


def check_word_worker():
    spool = Path(os.environ.get("PD_WORD_SPOOL", "/word-spool"))
    if not os.access(spool, os.R_OK | os.W_OK | os.X_OK):
        raise WordUnavailable("Сервис ПД не может открыть общую папку для проверки в Word. Сообщите администратору.")
    try:
        last_seen = (spool / "heartbeat").stat().st_mtime
    except OSError as error:
        raise WordUnavailable("Служба проверки в Word не подключена. Сообщите администратору.") from error
    if time.time() - last_seen > HEARTBEAT_MAX_AGE_SECONDS:
        raise WordUnavailable("Служба проверки в Word перестала отвечать. Сообщите администратору.")
    return spool


def render_word(source, output, is_cancelled=None, check_cancel=None):
    work = check_word_worker() / uuid4().hex
    try:
        work.mkdir()
        shutil.copyfile(source, work / "source.docx")
        (work / "ready").touch()
    except OSError as error:
        shutil.rmtree(work, ignore_errors=True)
        raise WordUnavailable("Не удалось передать документ в Word. Сообщите администратору.") from error
    try:
        until = time.monotonic() + WORD_TIMEOUT_SECONDS
        while time.monotonic() < until:
            if is_cancelled is not None and is_cancelled():
                # Word atomically renames ready to running when claiming a job.
                # If we remove ready first, it is safe to cancel immediately.
                try:
                    (work / "ready").unlink()
                except FileNotFoundError:
                    pass
                else:
                    check_cancel()
            done = work / "done"
            if done.exists():
                if check_cancel is not None:
                    check_cancel()
                if done.read_text(encoding="utf-8").strip() == "ok" and (work / "render.pdf").is_file():
                    output.mkdir(parents=True, exist_ok=True)
                    target = output / (source.stem + ".pdf")
                    shutil.copyfile(work / "render.pdf", target)
                    return target
                raise WordUnavailable("Word не смог подготовить предпросмотр этого документа. Сообщите администратору.")
            time.sleep(.5)
        raise WordUnavailable("Word не завершил проверку за отведённое время. Повторите проверку позже.")
    finally:
        shutil.rmtree(work, ignore_errors=True)
