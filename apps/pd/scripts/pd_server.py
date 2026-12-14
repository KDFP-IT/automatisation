import time
from uuid import uuid4
import tempfile
from pathlib import Path
from threading import Event, Lock
from zipfile import ZipFile

import pypdfium2 as pdfium
from flask import Flask, request, send_file
import check_pd as core
import release_pd as gate
import toc_repair
import layout_repairs
import template_specific
from word_render import WordUnavailable, check_word_worker, render_word
from release_pd import pdf_checks, render

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024
active_lock = Lock()
active_check = None


class CheckCancelled(Exception):
    pass


@app.get("/pd/api/check/status")
def check_status():
    owner = request.headers.get("X-Auth-User")
    if not owner:
        return {"error": "Войдите в портал."}, 401
    with active_lock:
        if active_check is None:
            return {"active": False}
        own = active_check["owner"] == owner
        return {"active": True, "own": own, "id": active_check["id"] if own else None,
                "file": active_check["file"] if own else None,
                "stage": active_check["stage"], "step": active_check["step"],
                "stopping": active_check["cancel"].is_set(),
                "elapsed": int(time.monotonic() - active_check["started"])}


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


def get_job(job_id):
    with jobs_lock:
        for expired_id, job in list(jobs.items()):
            if time.monotonic() - job["created"] > retention_seconds:
                jobs.pop(expired_id)["directory"].cleanup()
        job = jobs.get(job_id)
        return job if job and job["owner"] == request.headers.get("X-Auth-User") else None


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
        if len(blanks) < 2:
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
    try:
        check_word_worker()
    except WordUnavailable as error:
        return {"error": str(error)}, 503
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
    with active_lock:
        if active_check is not None:
            return {"error": "Уже выполняется проверка документа. Состояние показано рядом с кнопкой."}, 429
        current = {"id": str(uuid4()), "owner": owner, "file": upload.filename,
                   "started": time.monotonic(), "stage": "Чтение документа", "step": "template", "cancel": Event()}
        active_check = current

    def check_cancel():
        if current["cancel"].is_set():
            raise CheckCancelled

    def checkpoint(step, stage):
        with active_lock:
            check_cancel()
            current["stage"] = stage
            current["step"] = step

    directory = None
    retained = False
    try:
        check_word_worker()
        directory = tempfile.TemporaryDirectory(prefix="pd-")
        work = Path(directory.name)
        input_path = work / "input.docx"
        upload.save(input_path)
        checkpoint("template", "Применение шаблона")
        findings, candidate = core.checks(input_path, work, "fix", "before-expertise")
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
        before_title = candidate
        sizes = [16, 16]
        candidate = work / "formatted.docx"
        names, trimmed_headers = layout_repairs.titles_and_refs(before_title, candidate, sizes)
        checkpoint("titles", "Проверка титульных листов в Word")
        word_proof = render_word(candidate, work / "word-title", current["cancel"].is_set, check_cancel)
        for index, name in enumerate(names):
            if layout_repairs.title_overflows(word_proof, candidate, index, name, sizes[index]):
                sizes[index] = 14
                candidate = work / f"title-{index+1}-14.docx"
                names, trimmed_headers = layout_repairs.titles_and_refs(before_title, candidate, sizes)
                word_proof = render_word(candidate, work / "word-title", current["cancel"].is_set, check_cancel)
        checkpoint("titles", "Подготовка страниц в LibreOffice")
        pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
        for index, size in enumerate(sizes):
            if index < len(names) and names[index]:
                findings.append(core.Finding("Название объекта",
                                            ("Обложка", "Титульный лист")[index],
                                            "При 16 пт название или нижняя строка титула не помещается" if size == 14 else "Кегль исходника",
                                            f"Название объекта оформлено кеглем {size} пт.", "исправлено"))
        result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
        with pdfium.PdfDocument(word_proof) as proof:
            endpoints = [set(), set()]
            for i, page in enumerate(proof):
                text = layout_repairs.norm(page.get_textpage().get_text_range())
                for pages, marker in zip(endpoints, ("настоящийпроектразработан", "e-mail:mail@kdfp.ru")):
                    if marker in text:
                        pages.add(i)
                if all(endpoints):
                    break
            word_executor_split = endpoints[0] != endpoints[1]
        if word_executor_split or any("исполнителе" in error for error in result["errors"]):
            retry = work / "compact.docx"
            if compact_separator_spacing(candidate, retry):
                retry_pdf = render("/usr/bin/soffice", retry, work / "pdf", work / "profile", check_cancel=check_cancel)
                checked = pdf_checks(retry_pdf, retry, check_cancel=check_cancel)
                if not any("исполнителе" in error for error in checked["errors"]):
                    result, candidate, pdf = checked, retry, retry_pdf
                    findings.append(core.Finding(
                        "Информация об исполнителе", "Служебный лист",
                        "E-mail на отдельной странице",
                        "Уменьшены интервалы пустых строк. Весь блок помещается на одном листе.",
                        "исправлено",
                    ))
        checkpoint("references", "Сверка номеров таблиц")
        aligned = work / "table-numbers.docx"
        aligned_count = layout_repairs.align_table_numbers(candidate, word_proof, pdf, aligned)
        if aligned_count:
            candidate = aligned
            pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
            result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
            findings.append(core.Finding("Нумерация таблиц", "Подписи таблиц",
                                         "Word и LibreOffice по-разному пересчитывали список",
                                         f"Сохранены номера из Word для {aligned_count} подписей.", "исправлено"))
        checkpoint("references", "Проверка перекрёстных ссылок")
        linked = work / "linked.docx"
        references, created, recovered, static = layout_repairs.repair_references(candidate, pdf, linked)
        if references or created:
            candidate = linked
            pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
            result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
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
        checkpoint("tables", "Разбивка таблиц по страницам")
        planned = work / "numbered-headers.docx"
        prepared = layout_repairs.split_continuations(candidate, pdf, planned, prepare=True)
        if prepared:
            candidate = planned
            pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
            result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
        split = work / "continuations.docx"
        continuations = layout_repairs.split_continuations(candidate, pdf, split)
        if continuations:
            candidate = split
            pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
            result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
            for label, number, count, anchor in continuations:
                findings.append(core.Finding("Продолжение таблицы", label, "Разбивка на нескольких листах",
                                            ("Подпись и номера граф повторяются при переходе. Полная шапка повторяется при наличии более четырёх строк." if count < 0
                                             else f"Добавлены подписи и номера граф: {count}. Полная шапка повторяется при наличии более четырёх строк."), "исправлено"))
        checkpoint("tables", "Проверка продолжений в Word")
        pending = {label for label, _, _, _ in prepared} - {label for label, _, _, _ in continuations}
        if pending:
            word_tables = render_word(candidate, work / "word-tables", current["cancel"].is_set, check_cancel)
            word_split = work / "word-continuations.docx"
            extra_continuations = layout_repairs.split_continuations(candidate, word_tables, word_split,
                                                                     only_labels=pending)
            if extra_continuations:
                candidate = word_split
                continuations.extend(extra_continuations)
                pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
                result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
                for label, number, _, _ in extra_continuations:
                    findings.append(core.Finding("Продолжение таблицы", label, f"Таблица {number}",
                                                "Добавлены подпись и номера граф по вёрстке Word.", "исправлено"))
        checkpoint("contents", "Сверка страниц оглавления")
        numbered = work / "numbered.docx"
        changed, unmatched = toc_repair.page_numbers(candidate, pdf, numbered)
        if changed:
            candidate = numbered
            pdf = render("/usr/bin/soffice", candidate, work / "pdf", work / "profile", check_cancel=check_cancel)
            result = pdf_checks(pdf, candidate, check_cancel=check_cancel)
            still_changed, unmatched = toc_repair.page_numbers(candidate, pdf)
            if still_changed:
                result["errors"].append("После обновления оглавления изменилась вёрстка.")
            findings.append(core.Finding("Номера страниц", "Оглавление", f"Устаревших номеров: {changed}",
                                        "Обновлены по рендеру LibreOffice.", "исправлено"))
        if unmatched:
            findings.append(core.Finding("Номера страниц", "Оглавление", f"Не удалось подтвердить записей: {len(unmatched)}",
                                        "; ".join(unmatched[:4]), "не проверено"))
        checkpoint("release", "Итоговый рендер в Word")
        word_final = render_word(candidate, work / "word-final", current["cancel"].is_set, check_cancel)
        checkpoint("release", "Проверка итогового документа")
        word_result = pdf_checks(word_final, candidate, check_cancel=check_cancel)
        result["errors"].extend("Word: " + error for error in word_result["errors"])
        result["errors"].extend("Word: " + error for error in layout_repairs.verify(word_final, names, sizes))
        result["errors"].extend("Word: " + error for error in layout_repairs.verify_continuations(word_final, continuations, candidate))
        result["errors"].extend(layout_repairs.verify(pdf, names, sizes))
        continuation_errors = layout_repairs.verify_continuations(pdf, continuations, candidate)
        result["errors"].extend(continuation_errors)
        completed = {number for _, number, _, _ in continuations}
        for label, number, _, anchor in prepared:
            if number not in completed:
                result["errors"].extend(layout_repairs.verify_continuations(
                    word_final, [(label, number, 0, anchor)], candidate))
        if not continuation_errors:
            repaired = {label for label, _, _, _ in continuations}
            findings = [f for f in findings if f.rule != "Продолжение таблицы"
                        or f.status == "исправлено" or f.where not in repaired]
        findings = [f for f in findings if f.rule != "Пагинация и внешний вид"]
        if not any("титульн" in error.casefold() or "название объекта" in error.casefold() for error in result["errors"]):
            findings = [f for f in findings if f.rule != "Размещение титульных страниц"]
            findings.append(core.Finding("Обложка и титул", "Листы 1 и 2", "Проверка по PDF",
                                        "Город и год на соответствующих страницах.", "соответствует"))
        checkpoint("release", "Подготовка результата")
        with ZipFile(candidate) as final_docx:
            still_broken = core.broken_link_names(core.read(final_docx,core.MAIN))
        findings = [f for f in findings if f.rule != "Ссылка" or f.where in still_broken]
        review_data = {}
        if pdf.is_file():
            get_job("")
            with ZipFile(candidate) as output, ZipFile(core.TEMPLATE) as template:
                if output.read(core.STYLES) != template.read(core.STYLES):
                    result["errors"].append("Каталог стилей отличается от шаблона.")
            unresolved = [core.asdict(f) for f in findings if f.status in
                          ("нужно решение", "не проверено", "ошибка", "можно исправить")]
            visual_rules = {"Размещение титульных страниц", "Пагинация и внешний вид",
                            "Продолжение таблицы", "Условные требования", "Перекрёстная ссылка"}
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
                    "directory": directory, "owner": request.headers["X-Auth-User"],
                    "created": time.monotonic(), "pdf": word_final, "pages": word_result["pages"],
                    "filename": Path(upload.filename).stem + " — оформление КДФП.docx",
                    "candidate": candidate if ready else None,
                    "sha256": gate.digest(candidate) if ready else None,
                }
            retained = True
            review_data = {"job": str(job_id), "release_blocked": not ready, "ready": ready}
            if ready:
                review_data["download"] = f"/pd/api/jobs/{job_id}/download"
        return {
            **review_data,
            "file": upload.filename, "pages": word_result["pages"],
            "findings": [core.asdict(f) for f in findings],
            "errors": result["errors"],
        }
    except CheckCancelled:
        return {"cancelled": True}
    except WordUnavailable as error:
        app.logger.warning("Word validation unavailable: %s", error)
        return {"error": str(error)}, 503
    except (ValueError, KeyError) as error:
        return {"error": str(error)}, 422
    except Exception:
        app.logger.exception("PD preparation failed")
        return {"error": "Не удалось обработать DOCX. Проверьте формат файла."}, 422
    finally:
        try:
            if directory is not None and not retained:
                directory.cleanup()
        finally:
            with active_lock:
                active_check = None


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, threaded=True)
