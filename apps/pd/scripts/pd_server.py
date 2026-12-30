import subprocess
import shutil
import time
from uuid import uuid4
import tempfile
from pathlib import Path
from threading import Event, Lock, Thread
from zipfile import ZipFile

from flask import Flask, request, send_file
import check_pd as core
import release_pd as gate
import toc_repair
import layout_repairs
import template_specific
import visual_pd
import pd_vision
import pd_geometry
import pd_table_fit
import pd_audit
from release_pd import pdf_checks, render

SOFFICE = shutil.which("soffice")
app = Flask(__name__)
MAX_DOCUMENT_BYTES = 1024 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = MAX_DOCUMENT_BYTES + 1024 * 1024
active_lock = Lock()
active_check = None
completed_checks = {}


class CheckCancelled(Exception):
    pass


@app.get("/pd/api/check/status")
def check_status():
    owner = request.headers.get("X-Auth-User")
    if not owner:
        return {"error": "Войдите в портал."}, 401
    with active_lock:
        finished = completed_checks.get(owner)
        completion = {"completed": finished[0]} if finished and time.monotonic() - finished[1] < retention_seconds else {}
        if active_check is None:
            return {"active": False, **completion}
        own = active_check["owner"] == owner
        return {**completion, "active": True, "own": own, "id": active_check["id"] if own else None,
                "file": active_check["file"] if own else None,
                "notices": active_check.get("notices", []) if own else [],
                "stage": active_check["stage"], "step": active_check["step"],
                "stopping": active_check["cancel"].is_set(),
                "elapsed": int(time.monotonic() - active_check["started"])}


@app.get("/pd/api/check/latest")
def latest_check():
    owner = request.headers.get("X-Auth-User")
    if not owner:
        return {"error": "Войдите в портал."}, 401
    with active_lock:
        completed = completed_checks.get(owner)
        if completed and time.monotonic() - completed[1] < retention_seconds:
            return {"id": completed[0], "result": completed[2]}
    return {"error": "Результат проверки недоступен."}, 404


@app.post("/pd/api/check/<uuid:check_id>/cancel")
def cancel_check(check_id):
    owner = request.headers.get("X-Auth-User")
    if not owner:
        return {"error": "Войдите в портал."}, 401
    with active_lock:
        if active_check is None or active_check["id"] != str(check_id) or active_check["owner"] != owner:
            return {"error": "Активная проверка не найдена."}, 404
        if active_check["stage"] == "Результат подготовлен":
            return {"error": "Проверка уже завершилась."}, 409
        active_check["cancel"].set()
    return {"stopping": True}, 202


jobs = {}
jobs_lock = Lock()
retention_seconds = 1800


def prune_jobs():
    with jobs_lock:
        for expired_id, job in list(jobs.items()):
            if time.monotonic() - job["created"] > retention_seconds:
                jobs.pop(expired_id)["directory"].cleanup()


def get_job(job_id):
    prune_jobs()
    with jobs_lock:
        job = jobs.get(job_id)
        return job if job and job["owner"] == request.headers.get("X-Auth-User") else None


@app.get("/pd/api/vision/history")
def vision_history():
    owner = request.headers.get("X-Auth-User")
    if not owner:
        return {"error": "Войдите в портал."}, 401
    prune_jobs()
    with jobs_lock:
        reports = [job["vision_report"] for job in reversed(jobs.values())
                   if job["owner"] == owner and job.get("vision_report")]
    return {"reports": reports}, 200, {"Cache-Control": "private, no-store"}


@app.get("/pd/api/jobs/<uuid:job_id>/download")
def download(job_id):
    job = get_job(job_id.hex)
    if not job or not job.get("candidate"):
        return {"error": "Проверенный DOCX недоступен."}, 404
    candidate = job["candidate"]
    if not candidate.is_file() or gate.digest(candidate) != job["sha256"]:
        return {"error": "Результат изменился. Запустите проверку снова."}, 422
    return send_file(candidate, as_attachment=True, download_name=job["filename"],
                     max_age=0, conditional=False)


@app.get("/pd/api/jobs/<uuid:job_id>/page/<int:number>")
def preview(job_id, number):
    job = get_job(job_id.hex)
    if not job or not 1 <= number <= job["pages"]:
        return {"error": "Страница недоступна."}, 404
    with visual_pd.PDF_LOCK:
        return preview_image(job, number)


def preview_image(job, number):
    from io import BytesIO
    import pypdfium2
    pdf = pypdfium2.PdfDocument(job["pdf"])
    try:
        page = pdf[number - 1]
        try:
            bitmap = page.render(scale=1.5)
            try:
                output = BytesIO()
                bitmap.to_pil().save(output, format="PNG")
                output.seek(0)
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        pdf.close()
    return send_file(output, mimetype="image/png", max_age=0)


@app.post("/pd/api/jobs/<uuid:job_id>/release")
def release(job_id):
    job = get_job(job_id.hex)
    if not job:
        return {"error": "Проверка устарела. Запустите её снова."}, 404
    if not job.get("candidate"):
        return {"error": "В документе остались обязательные замечания."}, 422
    return {"download": f"/pd/api/jobs/{job_id}/download"}


def compact_separator_spacing(candidate, output):
    with ZipFile(candidate) as source:
        tree = core.read(source, core.MAIN)
        block = core.performer_info(tree)
        if not block:
            return False
        blanks = [p for p in block[1:] if core.empty_p(p) and not core.page_break(p)]
        if not blanks:
            return False
        for paragraph in blanks:
            spacing = core.ET.Element(core.w("spacing"), {
                core.w("before"): "0", core.w("after"): "0",
                core.w("line"): "100", core.w("lineRule"): "exact",
            })
            core.set_property(paragraph, "spacing", spacing)
        core.write_package(source, output, {core.MAIN: core.serialize(tree)})
    return True


@app.get("/pd/api/health")
def health():
    if not SOFFICE:
        return {"error": "Сервис проверки вёрстки недоступен. Сообщите администратору."}, 503
    return {"status": "ready"}


@app.post("/pd/api/check")
def check():
    global active_check
    owner = request.headers.get("X-Auth-User")
    if not owner:
        return {"error": "Войдите в портал."}, 401
    upload = request.files.get("document")
    if upload is None or not (upload.filename or "").lower().endswith(".docx"):
        return {"error": "Выберите файл DOCX."}, 400
    if not SOFFICE:
        return health()
    with active_lock:
        if active_check is not None:
            return {"error": "Уже выполняется проверка документа. Состояние показано рядом с кнопкой."}, 429
        current = {"vision": request.form.get("vision") == "1", "id": str(uuid4()), "owner": owner, "file": upload.filename,
                   "started": time.monotonic(), "stage": "Чтение документа", "step": "template", "cancel": Event()}
        active_check = current
        completed_checks.pop(owner, None)

    directory = None
    try:
        directory = tempfile.TemporaryDirectory(prefix="pd-")
        input_path = Path(directory.name) / "input.docx"
        upload.save(input_path)
        if input_path.stat().st_size > MAX_DOCUMENT_BYTES:
            directory.cleanup()
            with active_lock:
                active_check = None
            return {"error": "Файл превышает лимит 1 ГиБ."}, 413
        if request.args.get("background") == "1":
            Thread(target=run_check, args=(current, directory), daemon=True).start()
            return {"accepted": True, "id": current["id"]}, 202
    except Exception:
        if directory is not None:
            directory.cleanup()
        with active_lock:
            active_check = None
        app.logger.exception("Could not start PD check")
        return {"error": "Не удалось принять документ."}, 500
    return run_check(current, directory)


def run_check(current, directory):
    global active_check
    try:
        response = process_check(current, directory)
        payload = response[0] if isinstance(response, tuple) else response
        return response
    finally:
        with active_lock:
            now = time.monotonic()
            for owner, (_, finished, _) in list(completed_checks.items()):
                if now - finished >= retention_seconds:
                    del completed_checks[owner]
            if "payload" in locals():
                while len(completed_checks) >= 8:
                    completed_checks.pop(next(iter(completed_checks)))
                completed_checks[current["owner"]] = (current["id"], now, payload)
            active_check = None


def live_notices(findings, errors=()):
    """Provisional results only. Final checks can clear these after repair."""
    messages = list(errors)
    for item in findings:
        if item.status in ("ошибка", "нужно решение", "можно исправить") and item.rule != "Продолжение таблицы":
            messages.append(f"{item.rule} · {item.where[:90]} — {item.before[:140]}")
    links = sum(f.rule == "Ссылка" and f.status == "не проверено" for f in findings)
    tables = sum(f.rule == "Продолжение таблицы" and f.status == "нужно решение" for f in findings)
    if links:
        messages.append(f"Ссылок для повторной проверки — {links}.")
    if tables:
        messages.append(f"Проверяем переносы в таблицах — {tables}.")
    return list(dict.fromkeys(messages))[:5]


def process_check(current, directory):
    def check_cancel():
        if current["cancel"].is_set():
            raise CheckCancelled

    def checkpoint(step, stage):
        with active_lock:
            check_cancel()
            current["stage"] = stage
            current["step"] = step
            current["notices"] = live_notices(findings, early_errors)

    retained = False
    findings, early_errors = [], []
    try:
        work = Path(directory.name)

        def render_candidate(document):
            return render(SOFFICE, document, work / "pdf", work / "profile", check_cancel=check_cancel)

        input_path = work / "input.docx"
        checkpoint("template", "Применение шаблона")
        findings, candidate = core.checks(input_path, work, "fix", "before-expertise")
        checkpoint("template", "Сверка структуры и закладок")
        toc_candidate = work / "toc.docx"
        removed = toc_repair.drop_service_rows(candidate, toc_candidate)
        if removed:
            candidate = toc_candidate
            findings = [f for f in findings if f.rule != "Состав содержания" or
                        core.flat(f.where).upper() not in removed]
            findings.append(core.Finding("Состав содержания", "Оглавление", ", ".join(removed),
                                        "Служебные записи убраны, заголовки в документе сохранены.", "исправлено"))
        toc_fixed = work / "toc-bookmarks.docx"
        toc_bookmarks = toc_repair.restore_bookmarks(candidate,toc_fixed)
        if toc_bookmarks:
            candidate = toc_fixed
            findings.append(core.Finding("Ссылки оглавления", "Оглавление",
                                         f"Утрачено закладок: {len(toc_bookmarks)}",
                                         "Восстановлены по однозначно совпадающим заголовкам.", "исправлено"))
        extra, candidate = template_specific.apply(candidate, work / "template-rules.docx", core.TEMPLATE)
        findings.extend(extra)
        compact = work / "executor-spacing.docx"
        if compact_separator_spacing(candidate, compact):
            candidate = compact
            findings.append(core.Finding(
                "Информация об исполнителе", "Служебный лист",
                "Интервалы пустых строк",
                "Уменьшены интервалы, чтобы телефон и E-mail помещались на одном листе.",
                "исправлено",
            ))
        before_title = candidate
        sizes = [16, 16]
        candidate = work / "formatted.docx"
        names, trimmed_headers = layout_repairs.titles_and_refs(before_title, candidate, sizes)
        checkpoint("titles", "Проверка титульных листов")
        pdf = render_candidate(candidate)
        for index, name in enumerate(names):
            if layout_repairs.title_overflows(pdf, candidate, index, name, sizes[index]):
                sizes[index] = 14
                candidate = work / f"title-{index+1}-14.docx"
                names, trimmed_headers = layout_repairs.titles_and_refs(before_title, candidate, sizes)
                pdf = render_candidate(candidate)
        for index, size in enumerate(sizes):
            if index < len(names) and names[index]:
                findings.append(core.Finding("Название объекта",
                                            ("Обложка", "Титульный лист")[index],
                                            "При 16 пт название или нижняя строка титула не помещается" if size == 14 else "Кегль исходника",
                                            f"Название объекта оформлено кеглем {size} пт.", "исправлено"))
        if any(size == 14 for size in sizes):
            early_errors = [f"Лист {i+1} — название не помещается даже при 14 пт."
                            for i, size in enumerate(sizes) if size == 14
                            and layout_repairs.title_overflows(pdf, candidate, i, names[i], size)]
        checkpoint("references", "Проверка перекрёстных ссылок")
        table_numbers = work / "table-numbers.docx"
        fixed_numbers = layout_repairs.fix_restarted_table_numbers(candidate, pdf, table_numbers)
        if fixed_numbers:
            candidate = table_numbers
            pdf = render_candidate(candidate)
            findings.append(core.Finding("Нумерация таблиц", "Подписи таблиц",
                                         "Номера сбрасывались внутри раздела",
                                         f"Восстановлена сквозная нумерация подписей: {fixed_numbers}.", "исправлено"))
        linked = work / "linked.docx"
        references, created, recovered, static = layout_repairs.repair_references(candidate, pdf, linked)
        if references or created:
            candidate = linked
            pdf = render_candidate(candidate)
            findings.append(core.Finding("Перекрёстные ссылки", "Основной текст", f"Исправлено: {references}, добавлено: {created}",
                                        "Номера сверены по подписям. Ссылки ведут к соответствующим таблицам и рисункам.", "исправлено"))
        for name, number in recovered:
            findings.append(core.Finding("Восстановление ссылки", name, "Закладка отсутствовала",
                                         f"Восстановлена ссылка по номеру {number} и подписи.", "исправлено"))
        for name, number in static:
            findings.append(core.Finding("Перекрёстная ссылка", name, "Цель ссылки неоднозначна",
                                         f"Сохранён исходный номер {number} обычным текстом. Сверьте его с документом.", "не проверено"))
        if trimmed_headers:
            findings.append(core.Finding("Продолжение таблицы", "Ранее оформленные таблицы",
                                        f"Повторных коротких шапок: {trimmed_headers}",
                                        "В продолжениях оставлены подпись и номера граф", "исправлено"))
        checkpoint("tables", "Проверка ширины таблиц по полям разделов")
        fitted = work / "fitted.docx"
        resized = pd_table_fit.fit(candidate, fitted)
        # Reflow before splitting tables. If the narrower grid compromises layout,
        # rebuild once from the untouched source, including its original render.
        baseline = candidate, pdf, findings.copy(), early_errors.copy()
        while True:
            try:
                if resized:
                    candidate, pdf = fitted, render_candidate(fitted)
                checkpoint("tables", "Разбивка таблиц по страницам")
                planned = work / "numbered-headers.docx"
                prepared = layout_repairs.split_continuations(candidate, pdf, planned, prepare=True)
                if prepared:
                    candidate = planned
                    pdf = render_candidate(candidate)
                split = work / "continuations.docx"
                continuations = layout_repairs.split_continuations(candidate, pdf, split)
                if continuations:
                    candidate = split
                    pdf = render_candidate(candidate)
                    for label, number, count, anchor in continuations:
                        findings.append(core.Finding("Продолжение таблицы", label, "Разбивка на нескольких листах",
                                                    ("Подпись и номера граф повторяются при переходе. Полная шапка повторяется при наличии более четырёх строк." if count < 0
                                                     else f"Добавлены подписи и номера граф: {count}. Полная шапка повторяется при наличии более четырёх строк."), "исправлено"))
                records = continuations + [(label, number, 0, anchor) for label, number, _, anchor in prepared
                                           if number not in {record[1] for record in continuations}]
                checkpoint("visual", "Проверка заполнения листов и разрывов таблиц")
                def verify_trial(path, doc):
                    return (layout_repairs.verify(path, names, sizes)
                            or layout_repairs.verify_continuations(path, records, doc)
                            or pdf_checks(path, doc, check_cancel=check_cancel)["errors"])

                candidate, pdf, moved, issues = visual_pd.assess(
                    candidate, pdf, work, render_candidate, check_cancel, verify_trial)
                initial_errors = layout_repairs.verify_continuations(pdf, records, candidate) if records else []
                early_errors.extend(initial_errors)
                checkpoint("contents", "Сверка страниц оглавления")
                numbered = work / "numbered.docx"
                changed, unmatched = toc_repair.page_numbers(candidate, pdf, numbered)
                still_changed = 0
                if changed:
                    candidate = numbered
                    pdf = render_candidate(candidate)
                    still_changed, unmatched = toc_repair.page_numbers(candidate, pdf)
                    findings.append(core.Finding("Номера страниц", "Оглавление", f"Устаревших номеров: {changed}",
                                                "Обновлены по фактическому расположению заголовков.", "исправлено"))
                if unmatched:
                    findings.append(core.Finding("Номера страниц", "Оглавление", f"Не удалось подтвердить записей: {len(unmatched)}",
                                                "; ".join(unmatched[:4]), "не проверено"))
                if unmatched:
                    early_errors.append(f"Не подтверждены номера страниц в оглавлении и перечнях — {len(unmatched)}.")
                checkpoint("release", "Проверка итоговой вёрстки")
                geometry, ranked = [], []
                def inspect_pages(pages):
                    geometry.extend(pd_geometry.catalogue(pages, check_cancel))
                    if current.get("vision"):
                        ranked.extend(pd_audit.rank_sheets(pages, check_cancel))

                result = pdf_checks(pdf, candidate, check_cancel=check_cancel, inspect_pages=inspect_pages)
                if still_changed:
                    result["errors"].append("После обновления оглавления изменилась вёрстка.")
                result["errors"].extend(layout_repairs.verify(pdf, names, sizes))
                continuation_errors = (layout_repairs.verify_continuations(pdf, records, candidate)
                                       if changed and records else initial_errors)
                result["errors"].extend(continuation_errors)
                if not resized or not (result["errors"] or early_errors or geometry):
                    break
            except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                if not resized:
                    raise
                app.logger.warning("Table width trial failed, restoring original layout")
            candidate, pdf, findings, early_errors = baseline
            resized = []
            checkpoint("tables", "Повторная проверка с исходной шириной таблиц")
        if not continuation_errors:
            repaired = {label for label, _, _, _ in continuations}
            findings = [f for f in findings if f.rule != "Продолжение таблицы"
                        or f.status == "исправлено" or f.where not in repaired]
        findings = [f for f in findings if f.rule != "Пагинация и внешний вид"]
        if not any("титульн" in error.casefold() or "название объекта" in error.casefold() for error in result["errors"]):
            findings = [f for f in findings if f.rule != "Размещение титульных страниц"]
            findings.append(core.Finding("Обложка и титул", "Листы 1 и 2", "Проверка по PDF",
                                        "Город и год на соответствующих страницах.", "соответствует"))
        pages = visual_pd.scan(pdf, check_cancel)
        if changed:
            with ZipFile(candidate) as z:
                issues = visual_pd.pending(core.read(z, core.MAIN), core.styles(core.read(z, core.STYLES)), pages)
        for change in resized:
            key = layout_repairs.norm(change["label"])
            matches = [i for i, (text, _) in enumerate(pages, 1)
                       if key and key in layout_repairs.norm(text)
                       and "таблица" in layout_repairs.norm(text).partition(key)[0][-30:]]
            widths = f"{change['before_mm']:g} → {change['after_mm']:g}".replace(".", ",")
            message = f"«{change['label']}». Ширина по полям раздела {widths} мм."
            moved.append(dict(kind="width", message=message, page=matches[0] if len(matches) == 1 else None))
            findings.append(core.Finding("Ширина таблицы", change["label"], "Сетка шире рабочей области",
                                         message, "исправлено"))
        issues.extend(geometry)
        issues, local_ok = pd_audit.separate_ends(candidate, pages, issues)
        requests = issues + pd_audit.select(issues, ranked, local_ok)
        if current.get("vision") and requests:
            checkpoint("release", "Проверка спорных мест и сложных листов с ИИ")
        ai = pd_vision.review(pdf, requests, current.get("vision"), check_cancel, result["pages"],
                              filename=current["file"], progress=lambda msg: checkpoint("release", msg))
        issues, model_ok, unchecked = pd_audit.classify(requests)
        if any(i.get("verdict") == "issue" for i in issues) and not (result["errors"] or early_errors):
            checkpoint("release", "Сверка предложений ИИ с документом и проверка переносов")

            def verify_ai(path, doc):
                detected = []
                checked = pdf_checks(path, doc, check_cancel=check_cancel,
                                     inspect_pages=lambda ps: detected.extend(pd_geometry.catalogue(ps, check_cancel)))
                return (checked["errors"] or any(item not in geometry for item in detected)
                        or layout_repairs.verify(path, names, sizes)
                        or layout_repairs.verify_continuations(path, records, doc)
                        or any(toc_repair.page_numbers(doc, path)))

            try:
                candidate, pdf, fixes = pd_audit.repair(
                    candidate, pdf, pages, requests + local_ok, work, render_candidate, check_cancel, verify_ai)
            except (RuntimeError, ValueError, subprocess.TimeoutExpired):
                app.logger.warning("Visual repair trial failed, retaining verified result")
                fixes = []
                ai["message"] += " Пробная вёрстка не завершилась. Сохранена предыдущая версия."
            moved.extend(fixes)
            issues = [item for item in issues if not item.get("repaired")]
        checkpoint("release", "Подготовка результата")
        with ZipFile(candidate) as final_docx:
            still_broken = core.broken_link_names(core.read(final_docx,core.MAIN))
        findings = [f for f in findings if f.rule != "Ссылка" or f.where in still_broken]
        review_data = {}
        if pdf.is_file():
            prune_jobs()
            with ZipFile(candidate) as output, ZipFile(core.TEMPLATE) as template:
                if output.read(core.STYLES) != template.read(core.STYLES):
                    result["errors"].append("Каталог стилей отличается от шаблона.")
            unresolved = [core.asdict(f) for f in findings if f.status in
                          ("нужно решение", "не проверено", "ошибка", "можно исправить")]
            visual_rules = {"Размещение титульных страниц", "Пагинация и внешний вид",
                            "Продолжение таблицы", "Условные требования", "Перекрёстная ссылка", "Скрытый текст", "Особый фрагмент"}
            blocking = [finding for finding in unresolved if
                        finding["rule"] not in visual_rules or finding["status"] in
                        ("ошибка", "можно исправить")]
            ready = not (blocking or result["errors"])
            job_id = uuid4()
            with active_lock, jobs_lock:
                if current["cancel"].is_set():
                    raise CheckCancelled
                current["stage"] = "Результат подготовлен"
                if len(jobs) >= 8:
                    jobs.pop(next(iter(jobs)))["directory"].cleanup()
                jobs[job_id.hex] = {
                    "directory": directory, "owner": current["owner"],
                    "vision_report": ({"file": current["file"], "time": int(time.time()), "ai": ai}
                                      if current.get("vision") else None),
                    "created": time.monotonic(), "pdf": pdf, "pages": result["pages"],
                    "filename": Path(current["file"]).stem + " — оформление КДФП.docx",
                    "candidate": candidate,
                    "sha256": gate.digest(candidate),
                }
            retained = True
            review_data = {"job": str(job_id), "release_blocked": not ready, "ready": ready}
            review_data["download"] = f"/pd/api/jobs/{job_id}/download"
        return {
            **review_data,
            "visual": {"fixed": moved, "issues": issues, "ai": ai,
                       "accepted": local_ok + model_ok, "unchecked": unchecked},
            "file": current["file"], "pages": result["pages"],
            "findings": [core.asdict(f) for f in findings],
            "errors": result["errors"],
        }
    except CheckCancelled:
        return {"cancelled": True}
    except subprocess.TimeoutExpired as error:
        return {"error": f"Рендер документа не завершился за {error.timeout // 60} мин."}, 422
    except (ValueError, KeyError) as error:
        return {"error": str(error)}, 422
    except Exception:
        app.logger.exception("PD preparation failed")
        return {"error": "Не удалось обработать DOCX. Проверьте формат файла."}, 422
    finally:
        if not retained:
            directory.cleanup()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, threaded=True)
