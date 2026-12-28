"""Accept a Word template and a tree of offers from the KAC portal tool."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import offer_cache
import csv
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import subprocess
import sys
from threading import Event, Lock, Thread, Timer
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from email.header import decode_header, make_header

from flask import Flask, Response, jsonify, request, send_file, send_from_directory, session
from uploads import Upload, upload_path, parse_edits

ROOT = Path(__file__).resolve().parent
UI = ROOT / "static" / "ui"
DOWNLOADS = {"pdf": ("result.pdf", "КАЦ — готовый комплект.pdf"),
             "xlsx": ("prepared.xlsx", "КАЦ — сводная таблица.xlsx")}
TTL = 3600


def auth_display_name(value):
    """Decode the RFC 2047 X-Auth-Name header set by portal auth.

    Plain ASCII values (old auth) pass through unchanged; decoding never
    raises — display-only data for audit events.
    """
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


AUDIT_URL = os.environ.get("AUDIT_URL", "http://audit:8080")


def audit_event(action, user, logger=None, **fields):
    """Fire-and-forget audit event; never breaks the request on failure."""
    if not user:
        return
    try:
        payload = json.dumps({"tool": "kac", "action": action, "user": user, **fields}).encode()
        urlopen(Request(AUDIT_URL + "/audit/event", data=payload,
                        headers={"Content-Type": "application/json"}, method="POST"),
                timeout=2).close()
    except Exception:
        if logger is not None:
            logger.exception("KAC audit event %s lost", action)


def create_kac_app():
    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=secrets.token_hex(32), SESSION_COOKIE_NAME="portal_kac",
                      SESSION_COOKIE_PATH="/kac/", SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=os.getenv("PDF_WEB_HTTPS") == "1",
                      MAX_FORM_PARTS=None)
    available = os.name == "nt" or (
        os.getenv("KAC_LOCAL_EXPORT") == "1" and shutil.which("soffice") is not None
    )
    worker_url = os.getenv("KAC_WORKER_URL") if not available else None
    upstream = urlsplit(worker_url) if worker_url else None
    if upstream and (not upstream.hostname or upstream.scheme not in {"http", "https"}
            or upstream.username is not None or upstream.path not in {"", "/"}
            or upstream.query or upstream.fragment):
        raise ValueError("KAC_WORKER_URL must be a Windows worker HTTP(S) origin")
    configured_template = os.getenv("KAC_TEMPLATE_DOCX")
    template = Path(configured_template).resolve() if configured_template else None
    root = Path(os.getenv("PDF_WEB_DATA_DIR", str(ROOT / "data"))).resolve() / "kac-jobs"
    cache = root.parent / "kac-offer-cache"
    jobs = {}
    uploads = {}
    lock = Lock()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kac")
    stop = Event()
    app.extensions["kac_jobs"] = {"stop": stop, "pool": pool}

    def janitor():
        while not stop.wait(60):
            offer_cache.prune(cache)
            with lock:
                for folder in root.iterdir():
                    job = jobs.get(folder.name)
                    upload = uploads.get(folder.name)
                    touched = (upload.touched if upload else
                               job.get("finished", time.time()) if job else folder.stat().st_mtime)
                    if (folder.is_dir() and re.fullmatch(r"[a-f0-9]{32}", folder.name)
                            and time.time() - touched > TTL):
                        shutil.rmtree(folder, ignore_errors=True)
                        if not folder.exists():
                            jobs.pop(folder.name, None)
                            uploads.pop(folder.name, None)

    if available:
        root.mkdir(parents=True, exist_ok=True)
        Thread(target=janitor, daemon=True, name="kac-cleanup").start()

    processes = {}

    def terminate(process):
        if process.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass

    @app.post("/api/jobs/<key>/stop")
    def cancel_job(key):
        with lock:
            job = jobs.get(key)
            if not job or job["owner"] != session.get("owner"):
                return jsonify(error="Задание недоступно."), 404
            if job["status"] in ("queued", "processing"):
                job["cancelled"] = True
                if key in processes:
                    terminate(processes[key])
            return jsonify(ok=True)

    def run_job(key, sections, original=False):
        folder = root / key
        covered = len(sections)
        with lock:
            jobs[key].update(status="processing", stage="preparing", progress=0.1,
                             sections_done=0, sections_total=covered)
        try:
            if jobs[key].get("cancelled"):
                raise ValueError("Сборка остановлена.")
            worker = ROOT / "assemble.py"
            result = folder / "result"
            offers = folder / "offers"
            if len(sections) == 1:
                offers /= next(iter(sections.values()))
            workbook = folder / "summary.xlsx"
            count = sum(1 for path in offers.rglob("*") if path.suffix.lower() == ".pdf")
            with lock:
                jobs[key].update(offers_total=count, offers_done=0, cached=0, offer_pages=0,
                                 estimate=round(8 + 1.8 * count), measured=time.time())
            workbook_args = ["--xlsx", str(workbook)] if workbook.is_file() else []
            if workbook_args and original:
                workbook_args.append("--original-xlsx")
            process = subprocess.Popen(
                [sys.executable, "-u", str(worker), str(folder / "source.docx"), str(offers),
                 "-o", str(result), "--yes", *workbook_args],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "KAC_PDF_ONLY": "1",
                     "KAC_CACHE": str(cache / jobs[key]["owner"])},
                start_new_session=os.name == "posix",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            with lock:
                processes[key] = process
                if jobs[key].get("cancelled"):
                    terminate(process)
            remaining = 8 + 1.8 * count
            render_start = time.monotonic()
            tail = deque(maxlen=40)
            expired = []

            def stop():
                expired.append(True)
                terminate(process)

            watchdog = Timer(900, stop)
            watchdog.start()
            try:
                for line in process.stdout:
                    line = line.rstrip()
                    if line:
                        tail.append(line)
                    if line in {"KAC:preflight", "KAC:spreadsheet", "KAC:rendering"}:
                        with lock:
                            jobs[key].update(stage=line.split(":")[1])
                            if line == "KAC:rendering":
                                render_start = time.monotonic()
                    elif line.startswith("KAC:item "):
                        n, total, section, label, hit, pages = json.loads(line[9:])
                        # Initial timings are calibrated on the 38-offer portal fixture.
                        # Refine the estimate using observed speed and page density.
                        current = jobs[key]
                        hits = current["cached"] + int(hit)
                        rendered = current["offer_pages"] + pages
                        expected_pages = max(total, rendered * total / n)
                        export_seconds = 6 + .56 * expected_pages
                        fit_seconds = expected_pages * (.44 - .40 * hits / n)
                        rate = (time.monotonic() - render_start) / n
                        remaining = export_seconds + fit_seconds + rate * (total - n)
                        with lock:
                            jobs[key].update(offers_done=n, offers_total=total, section=section,
                                             cached=hits, offer_pages=rendered, estimate=round(remaining),
                                             measured=time.time(), offer=label, progress=.25 + .4*n/total)
                    elif line in {"KAC:writing", "KAC:checking"}:
                        with lock:
                            jobs[key].update(stage=line[4:], estimate=3 if line.endswith("checking") else round(remaining),
                                             measured=time.time(), progress=.7 if line.endswith("writing") else .96)
                    elif line.startswith(("KAC:notice ", "KAC:remark ")):
                        with lock:
                            category = "remarks" if line.startswith("KAC:remark ") else "warnings"
                            jobs[key].setdefault(category, []).append(line.split(" ", 1)[1])
                    elif re.match(r"^Раздел\s+\d+\s+—", line):
                        with lock:
                            job = jobs[key]
                            done = job.get("sections_done", 0) + 1
                            job.update(sections_done=done, stage="rendering",
                                       progress=job["progress"])
                    elif "Обновление оглавления" in line:
                        with lock:
                            jobs[key].update(stage="exporting", progress=0.82, measured=time.time(),
                                             estimate=round(6 + .56 * jobs[key]["offer_pages"]))
            finally:
                watchdog.cancel()
                with lock:
                    processes.pop(key, None)
                process.stdout.close()
                code = process.wait()
            if jobs[key].get("cancelled"):
                raise ValueError("Сборка остановлена.")
            if expired:
                raise subprocess.TimeoutExpired("assemble.py", 900)
            if code:
                app.logger.error("KAC job %s failed: %s", key, "\n".join(tail))
                detail = tail[-1] if tail else ""
                if detail.startswith("Ошибка: ") and str(folder) not in detail:
                    raise ValueError(detail.removeprefix("Ошибка: "))
                raise RuntimeError("KAC export failed")
            next(result.glob("*.pdf")).replace(folder / "result.pdf")
            prepared = result / "summary.xlsx"
            if prepared.is_file():
                prepared.replace(folder / "prepared.xlsx")
            with (result / "Страницы КП.csv").open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream, delimiter=";"))[1:]
            messages = {}
            for category in ("warnings", "remarks"):
                notices = result / f"{category}.json"
                messages[category] = json.loads(notices.read_text(encoding="utf-8")) if notices.exists() else []
            status = {**messages,
                      "status": "done", "stage": "done", "progress": 1.0,
                      "pages": len(rows), "sections": len(sections),
                      "has_xlsx": (folder / "prepared.xlsx").is_file()}
        except ValueError as error:
            status = {"status": "error", "error": str(error)}
        except subprocess.TimeoutExpired:
            status = {"status": "error", "error": "За 15 минут не удалось собрать комплект. Проверьте размер PDF и область печати Excel. Для замены нескольких листов выберите «Изменить существующий КАЦ»."}
        except Exception:
            app.logger.exception("Failed to assemble KAC job %s", key)
            status = {"status": "error", "error": f"Не удалось собрать документ. Проверьте, открываются ли исходные файлы. Если ошибка повторится, сообщите администратору номер задания {key}."}
        finally:
            try:
                (folder / "source.docx").unlink(missing_ok=True)
                (folder / "summary.xlsx").unlink(missing_ok=True)
            except OSError:
                app.logger.exception("Could not remove KAC source")
            offer_cache.prune(cache)
            for name in ("offers", "result"):
                shutil.rmtree(folder / name, ignore_errors=True)
            with lock:
                if jobs[key].get("cancelled"):
                    status = dict(status="error", error="Обработка остановлена.")
                jobs[key].update(status, finished=time.time())
                info = dict(jobs[key])
            audit_event("build", info.get("audit_user"), app.logger,
                        user_name=info.get("audit_name"),
                        status=status["status"], pages=status.get("pages"),
                        duration_ms=int((time.time() - info.get("started", time.time())) * 1000),
                        error=status.get("error"),
                        details={"sections": status.get("sections")} if status.get("sections") else None)

    def edit_job(key, action, pages, label, insertion, edits):
        folder = root / key
        with lock:
            jobs[key].update(status="processing", stage="editing", progress=0.2,
                             estimate=10 + 3 * len(edits or []), measured=time.time())
        try:
            if jobs[key].get("cancelled"):
                raise ValueError("Изменения отменены.")
            if action == "inspect":
                from revision import inspect_book
                status = dict(status="done", stage="done", progress=1, inspected=True, **inspect_book(folder))
                (folder / "book.pdf").replace(folder / "result.pdf")
            else:
                from assemble import edit_pdf
                from revision import split_notices
                warnings = []
                edit_start = time.monotonic()
                def report(stage, progress):
                    with lock:
                        if jobs[key].get("cancelled"):
                            raise ValueError("Изменения отменены.")
                        spent = time.monotonic() - edit_start
                        jobs[key].update(stage=stage, progress=progress, measured=time.time(),
                                         estimate=round(max(3, spent * (1-progress) / progress,
                                                            (10 + 3 * len(edits or [])) * (1-progress))))
                count, removed, added = edit_pdf(folder, action, pages, label=label, notices=warnings, insertion=insertion, edits=edits, report=report)
                status = dict(status="done", stage="done", progress=1, pages=count,
                              removed=removed, added=added, has_xlsx=False, **split_notices(warnings))
        except ValueError as error:
            status = dict(status="error", error=str(error))
        except Exception:
            app.logger.exception("Failed to edit KAC PDF %s", key)
            status = dict(status="error", error="Не удалось сохранить PDF. Проверьте, что файлы открываются и доступны для изменения.")
        finally:
            with lock:
                if jobs[key].get("cancelled"):
                    status = dict(status="error", error="Обработка остановлена.")
                jobs[key].update(status, finished=time.time())
                info = dict(jobs[key])
            audit_event("build", info.get("audit_user"), app.logger, user_name=info.get("audit_name"),
                        status=status["status"], pages=status.get("pages"), details={"action": action})
            for part in folder.glob("replacement-*.pdf"):
                part.unlink(missing_ok=True)
            for name in ("book.docx", "book.pdf", "replacement.pdf", "summary.xlsx"):
                (folder / name).unlink(missing_ok=True)

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable"
            if request.path.startswith("/ui/assets/")
            else "no-store"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'self'; base-uri 'none'"
        )
        return response

    @app.errorhandler(413)
    def too_large(_):
        return jsonify(error="Сервер отклонил размер запроса загрузки."), 413

    @app.get("/")
    def index():
        return send_file(UI / "index.html")

    @app.get("/ui/<path:filename>")
    def ui_assets(filename):
        return send_from_directory(UI, filename)

    @app.before_request
    def forward_to_worker():
        if not upstream or not upstream.hostname:
            return None
        if not re.fullmatch(r"/api/(?:health|jobs(?:/[a-f0-9]{32}(?:/pdf|/xlsx|/stop)?)?|uploads(?:/[a-f0-9]{32}/(?:chunk|finish))?)", request.path):
            return None
        connection_type = HTTPSConnection if upstream.scheme == "https" else HTTPConnection
        connection = connection_type(upstream.hostname, upstream.port, timeout=60)
        headers = {key: request.headers[key] for key in ("Content-Type", "Content-Length", "Cookie")
                   if key in request.headers}
        try:
            connection.request(request.method, "/kac" + request.path,
                               body=request.stream if request.method == "POST" else None,
                               headers=headers)
            remote = connection.getresponse()
        except (OSError, HTTPException):
            connection.close()
            app.logger.exception("Could not reach the Windows KAC worker")
            return jsonify(error="Windows-обработчик КАЦ недоступен."), 502
        response_headers = [(key, value) for key, value in remote.getheaders()
                            if key.lower() in {"content-type", "content-length",
                                               "content-disposition", "set-cookie"}]

        def chunks():
            try:
                yield from iter(lambda: remote.read(64 * 1024), b"")
            finally:
                connection.close()

        response = Response(chunks(), status=remote.status, headers=response_headers)
        response.call_on_close(connection.close)
        return response

    @app.get("/api/health")
    def health():
        return {"available": available, "template": template.name if template and template.is_file() else None}

    def register_job(key, owner):
        jobs[key] = {"owner": owner, "status": "queued", "stage": "queued", "progress": 0.05,
                     "audit_user": request.headers.get("X-Auth-User", ""),
                     "audit_name": auth_display_name(request.headers.get("X-Auth-Name", "")),
                     "started": time.time()}

    @app.post("/api/sheet-caption")
    def sheet_caption():
        from assemble import DEFAULT_CAPTION, sheet_branding, BadZipFile, xml
        try:
            title, _ = sheet_branding(request.files["file"].stream, preview=True)
        except (BadZipFile, KeyError, ValueError, StopIteration, IndexError, xml.XMLSyntaxError):
            return jsonify(error="Не удалось прочитать колонтитул Excel."), 400
        return jsonify(title=title or DEFAULT_CAPTION, fallback=not title)

    @app.post("/api/uploads")
    def begin_upload():
        if not available:
            return jsonify(error="Обработчик КАЦ недоступен."), 503
        request.max_content_length = 65536
        data = request.get_json(silent=True)
        count = data.get("files") if isinstance(data, dict) else None
        if type(count) is not int or count < 0:
            return jsonify(error="Выберите файлы для загрузки."), 400
        section_numbers = data.get("sections", [])
        if (not isinstance(section_numbers, list) or len(section_numbers) > 5000 or
                any(type(n) is not int or n < 0 for n in section_numbers)):
            return jsonify(error="Проверьте номера папок разделов."), 400
        action = data.get("action", "assemble")
        insertion = data.get("insertion", "auto")
        if insertion not in ("new","continue","auto"):
            return jsonify(error="Укажите, добавляется новое КП или продолжение."), 400
        pages = data.get("pages", "")
        revision = data.get("revision")
        owner = session.setdefault("owner", secrets.token_hex(16))
        if action not in ("assemble", "replace", "delete", "insert", "inspect", "batch"):
            return jsonify(error="Выберите способ правки PDF."), 400
        if revision is not None and (not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{32}", revision)
                                     or action in ("assemble", "inspect")):
            return jsonify(error="Выберите готовый КАЦ заново."), 400
        if action in ("assemble", "inspect"):
            if not count or (action == "inspect" and count != 1):
                return jsonify(error="Выберите документы КАЦ."), 400
        elif action == "batch":
            if not revision:
                return jsonify(error="Загрузите исходную книгу для проверки."), 400
        else:
            if count != int(revision is None) + int(action != "delete"):
                return jsonify(error="Для вставки или замены выберите новый PDF. Для удаления достаточно КАЦ."), 400
            if not isinstance(pages, str) or not re.fullmatch(r"[1-9][0-9]{0,5}(?:-[1-9][0-9]{0,5})?", pages):
                return jsonify(error="Укажите номер страницы или диапазон, например 41 или 41-43."), 400
        key = secrets.token_hex(16)
        with lock:
            if revision:
                source_job = jobs.get(revision)
                if (not source_job or not source_job.get("inspected") or source_job["owner"] != owner
                        or not (root / revision / "result.pdf").is_file()):
                    return jsonify(error="Срок хранения истёк. Загрузите КАЦ ещё раз."), 404
            edits, files = None, []
            if action == "batch":
                try:
                    edits, files = parse_edits(data.get("edits"), source_job["pages"])
                    from revision import validate_summary
                    validate_summary(edits, source_job)
                except ValueError as exc:
                    return jsonify(error=str(exc)), 400
                if count != len(files):
                    return jsonify(error="Для каждой вставки и замены нужен отдельный файл."), 400
            folder = root / key
            folder.mkdir()
            caption = data.get("caption")
            if isinstance(caption, str) and caption.strip():
                (folder / "kac-caption.txt").write_text(" ".join(caption.split())[:255], encoding="utf8")
            uploads[key] = Upload(folder, owner, count, action=action, pages=pages,
                                  original=data.get("original") is True)
            uploads[key].edits = edits
            uploads[key].batch = files
            uploads[key].insertion = insertion
            uploads[key].check_sections = section_numbers
            uploads[key].includes_excel = data.get("workbook") is True
            if revision:
                os.link(root / revision / "result.pdf", folder / "book.pdf")
                uploads[key].revision = revision
        return jsonify(id=key), 201

    @app.post("/api/uploads/<key>/chunk")
    def upload_chunk(key):
        # Browser sends at most 512 KiB of file data plus multipart metadata.
        request.max_content_length = 1024 * 1024
        chunk = request.files.get("chunk")
        if chunk is None:
            return jsonify(error="Отсутствует часть файла."), 400
        with lock:
            transfer = uploads.get(key)
            if not transfer or transfer.owner != session.get("owner"):
                return jsonify(error="Загрузка недоступна. Выберите папку заново."), 404
            try:
                transfer.append(int(request.form["index"]), int(request.form["offset"]),
                                int(request.form["total"]), request.form["kind"],
                                chunk.filename or "", chunk.stream)
            except (KeyError, ValueError) as error:
                return jsonify(error=str(error)), 400
            transfer.touched = time.time()
            finished = transfer.next_file > int(request.form["index"])
            kind = request.form["kind"]
            index, offset = transfer.next_file, transfer.offset
        # The client waits for this acknowledgement before sending the next file.
        # Do not hold the global job lock while parsing a document.
        if finished and (kind == "xlsx" or
                         (transfer.action == "assemble" and transfer.check_sections and kind == "docx")):
            from assemble import check_office
            titles = {n: str(n) for n in transfer.check_sections}
            try:
                if kind == "docx":
                    notices = check_office(transfer.folder / "source.docx", titles, len(titles) == 1,
                                           summary=transfer.includes_excel)
                else:
                    notices = check_office(transfer.folder / "summary.xlsx")
            except ValueError as error:
                return jsonify(error=f"«{chunk.filename}». {error} Передача остальных файлов остановлена."), 400
            return jsonify(index=index, offset=offset, warnings=notices)
        return jsonify(index=index, offset=offset)

    @app.post("/api/uploads/<key>/finish")
    def finish_upload(key):
        owner = session.get("owner")
        with lock:
            if key in jobs and jobs[key]["owner"] == owner:
                return jsonify(id=key), 202
            transfer = uploads.get(key)
            if not transfer or transfer.owner != owner:
                return jsonify(error="Загрузка недоступна. Выберите папку заново."), 404
            if transfer.next_file != transfer.count or (transfer.action == "assemble" and not transfer.sections):
                return jsonify(error="Комплект ещё не загружен полностью."), 400
            if sum("finished" not in job for job in jobs.values()) >= 4:
                return jsonify(error="Очередь заполнена. Повторите после завершения сборки."), 429
            source = transfer.folder / "source.docx"
            if transfer.action == "assemble" and not source.is_file():
                if not template or not template.is_file():
                    return jsonify(error="Выберите основной DOCX."), 400
                shutil.copyfile(template, source)
            register_job(key, owner)
            try:
                if transfer.action == "assemble":
                    pool.submit(run_job, key, transfer.sections, transfer.original)
                else:
                    pool.submit(edit_job, key, transfer.action, transfer.pages, transfer.label, transfer.insertion, transfer.edits)
            except RuntimeError:
                jobs.pop(key)
                raise
            del uploads[key]
        return jsonify(id=key), 202

    @app.post("/api/jobs")
    def upload():
        if not available:
            return jsonify(error="Обработчик КАЦ недоступен."), 503
        document = request.files.get("docx")
        workbook = request.files.get("xlsx")
        if workbook and not workbook.filename.lower().endswith(".xlsx"):
            return jsonify(error="Выберите сводную таблицу в формате XLSX."), 400
        offers = request.files.getlist("offer")
        template_exists = template is not None and template.is_file()
        if not offers or (document and not document.filename.lower().endswith(".docx")) or (
            not document and not template_exists
        ):
            return jsonify(error="Выберите основной DOCX и папки с PDF."), 400
        sections = {}
        section_paths = {}
        files = {}
        try:
            for offer in offers:
                section, directory, name, relative_folder = upload_path(offer.filename)
                if section_paths.setdefault(section, relative_folder) != relative_folder:
                    raise ValueError(f"Загружены две папки для раздела {section}.")
                sections[section] = directory
                if (section, name.casefold()) in files:
                    raise ValueError(f"В разделе {section} повторяется файл «{name}».")
                files[section, name.casefold()] = (name, offer)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        owner = session.setdefault("owner", secrets.token_hex(16))
        key = secrets.token_hex(16)
        folder = root / key
        with lock:
            if sum("finished" not in job for job in jobs.values()) >= 4:
                return jsonify(error="Очередь заполнена. Повторите после завершения сборки."), 429
            register_job(key, owner)
        try:
            folder.mkdir()
            source = folder / "source.docx"
            if document:
                document.save(source)
            else:
                shutil.copyfile(template, source)
            if workbook:
                workbook.save(folder / "summary.xlsx")
            for (section, _), (name, offer) in files.items():
                directory = folder / "offers" / sections[section]
                directory.mkdir(parents=True, exist_ok=True)
                offer.save(directory / name)
            pool.submit(run_job, key, sections, request.form.get("original") == "true")
        except Exception:
            with lock:
                jobs.pop(key, None)
            shutil.rmtree(folder, ignore_errors=True)
            app.logger.exception("Could not stage KAC inputs")
            return jsonify(error="Не удалось сохранить загруженные файлы."), 500
        return jsonify(id=key), 202

    @app.get("/api/jobs/<key>")
    @app.get("/api/jobs/<key>/<kind>")
    def job_result(key, kind=None):
        with lock:
            job = jobs.get(key)
            if job and job["owner"] == session.get("owner"):
                if kind is None:
                    data = {k: v for k, v in job.items() if k not in {"owner", "finished", "audit_user", "audit_name", "started", "measured"}}
                    if "estimate" in data:
                        data["estimate"] = max(0, round(data["estimate"] - (time.time() - job["measured"])))
                    return data
                if job["status"] == "done" and kind in DOWNLOADS:
                    file, name = DOWNLOADS[kind]
                    if not (root / key / file).is_file():
                        return jsonify(error="Файл отсутствует в этом комплекте."), 404
                    audit_event("download", job.get("audit_user") or request.headers.get("X-Auth-User", ""),
                                app.logger, user_name=job.get("audit_name") or auth_display_name(request.headers.get("X-Auth-Name", "")),
                                details={"kind": kind})
                    inline = kind == "pdf" and request.args.get("inline") == "1"
                    return send_file(root / key / file, as_attachment=not inline, download_name=name)
        return jsonify(error="Задание недоступно. Загрузите файлы заново."), 404

    return app
