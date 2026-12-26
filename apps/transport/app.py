import asyncio
import logging
from contextlib import asynccontextmanager
from time import monotonic
from uuid import uuid4
from pathlib import Path
from html import escape
from fastapi.staticfiles import StaticFiles

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from address_advice import advice
from route_service import map_query

from report_builder import build_excel_report, build_word_report
from route_service import OUTPUT_DIR, YandexRouteService, auto_leg
from workbook_routes import MAX_UPLOAD, approval_report, load_shipments, address_groups, apply_edits

service = YandexRouteService()
log = logging.getLogger(__name__)
batch_jobs = {}
batch_task = None
manual_active = False


def calculation_busy():
    return manual_active or (batch_task is not None and not batch_task.done())


@asynccontextmanager
async def manual_calculation():
    global manual_active
    if calculation_busy():
        raise HTTPException(429, detail="Транспортный инструмент занят другим расчётом. Повторите после его завершения.")
    manual_active = True
    service._points.clear()
    service._tariffs.clear()
    try:
        yield
    finally:
        manual_active = False

MOCK_PROJECT_TITLE = "Строительство производственной базы, г. Кемерово (Тестовый объект)"

MOCK_ITEMS = [
    {
        "source_type": "ПОС",
        "material": "Щебень гранитный фр. 5-20 мм",
        "supplier": "ООО «СибКарьер»",
        "address_from": "Кемерово, Кузнецкий проспект, 33",
        "address_to": "Топки, Привокзальная улица, 1",
        "cargo_class": "1 класс",
        "road_surface": "Асфальтобетон (мок)",
        "region_distance_note": "100% в пределах Кемеровской обл.",
    },
    {
        "source_type": "КАЦ",
        "material": "Арматура рифлёная А500С д.12",
        "supplier": "ООО «МеталлКомплект»",
        "address_from": "Новосибирск, Станционная улица, 38",
        "address_to": "Кемерово, проспект Ленина, 59/1",
        "cargo_class": "2 класс",
        "road_surface": "Асфальтобетон (мок)",
        "region_distance_note": "Требует расчёта по границе региона (Этап 3)",
    },
    {
        "source_type": "КАЦ",
        "material": "Кабель силовой ВВГнг(А)-LS",
        "supplier": "АО «КрасЭлектро»",
        "address_from": "Красноярск, улица Маерчака, 49",
        "address_to": "Кемерово, проспект Ленина, 59/1",
        "cargo_class": "3 класс",
        "road_surface": "Для >500 км приоритет ЖД + автоподвоз",
        "region_distance_note": "Требует расчёта по границе региона (Этап 3)",
    },
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    await service.start()
    updater = asyncio.create_task(service.station_finder.periodic_update())
    try:
        yield
    finally:
        updater.cancel()
        await asyncio.gather(updater, return_exceptions=True)
        if batch_task is not None and not batch_task.done():
            batch_task.cancel()
            await asyncio.gather(batch_task, return_exceptions=True)
        await service.stop()


app = FastAPI(title="Yandex + Rail Route MVP (КАЦ / ПОС)", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.mount("/assets", StaticFiles(directory=Path(__file__).with_name("assets")), name="assets")


class AddressQuery(BaseModel):
    address: str = Field("", max_length=400)
    inn: str = Field("", max_length=12)
    kpp: str = Field("", max_length=9)


@app.post("/address-advice")
async def address_advice(request: Request, query: AddressQuery):
    if not request.headers.get("X-Auth-User"):
        raise HTTPException(401)
    try:
        return await asyncio.to_thread(advice, map_query(query.address), query.inn, query.kpp)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


class RouteRequest(BaseModel):
    address_from: str
    address_to: str


@app.get("/", response_class=HTMLResponse)
async def index():
    mock_rows_html = "".join(
        f"""
        <tr>
          <td>{i}</td>
          <td>{escape(str(m['source_type']), quote=True)}</td>
          <td>{escape(str(m['material']), quote=True)}</td>
          <td>{escape(str(m['supplier']), quote=True)}</td>
          <td>{escape(str(m['address_from']), quote=True)}</td>
          <td>{escape(str(m['address_to']), quote=True)}</td>
          <td>{escape(str(m['cargo_class']), quote=True)}</td>
        </tr>
        """
        for i, m in enumerate(MOCK_ITEMS, start=1)
    )

    return f"""
    <!doctype html>
    <html lang="ru">
    <head>
      <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Транспортные схемы КАЦ / ПОС (Авто + ЖД)</title>
      <link rel="stylesheet" href="/transport/assets/transport.css">
    </head>
    <body>
      <h2>Транспортные схемы КАЦ</h2>

      <div class="box">
        <h3>Транспортные схемы из Excel</h3>
        <p>Лист «Маршруты» с адресами отправления и объекта. Поставщика и материал можно указать для шапки Word.</p>
        <form method="post" action="/transport/batch" enctype="multipart/form-data">
          <label for="workbook">Файл Excel</label>
          <input id="workbook" name="workbook" type="file" accept=".xlsx" required>
          <label for="approval_role">Должность согласующего</label>
          <input id="approval_role" name="role" maxlength="200" required
                 value="Заместитель Главы города, начальник управления городского развития">
          <label for="signatory">ФИО согласующего</label>
          <input id="signatory" name="signatory" maxlength="120" required value="Н.Ю. Хаблюк">
          <button type="submit">Рассчитать и сформировать Word</button>
        </form>
      </div>

      <div class="box">
        <h3>Маршрут по двум адресам</h3>
        <p style="color:#555;font-size:14px;">
          До 200 км включительно рассчитывается прямой маршрут. Для более дальних поездок проверяется вариант авто–ЖД–авто.
        </p>
        <form method="post" action="/transport/build"
              onsubmit="this.querySelector('button').disabled=true; this.querySelector('button').innerText='Расчёт маршрута...';">
          <label for="address_from">Откуда (склад поставщика)</label>
          <input id="address_from" type="text" name="address_from" required placeholder="Например: Новосибирск, Станционная улица, 38">
          <label for="address_to">Куда (объект строительства)</label>
          <input id="address_to" type="text" name="address_to" required placeholder="Например: Кемерово, проспект Ленина, 59/1">
          <button type="submit">Построить маршрут и сравнение</button>
        </form>
      </div>

      <div class="box">
        <h3>Тестовый пакет Excel и Word</h3>
        <p>Объект: <b>{MOCK_PROJECT_TITLE}</b></p>
        <div class="table-scroll"><table>
          <thead>
            <tr>
              <th>№</th><th>Тип</th><th>Материал</th><th>Поставщик</th>
              <th>Откуда</th><th>Куда</th><th>Класс груза</th>
            </tr>
          </thead>
          <tbody>{mock_rows_html}</tbody>
        </table></div>
        <form method="post" action="/transport/build-mock-batch"
              onsubmit="this.querySelector('button').disabled=true; this.querySelector('button').innerText='Выполняется (~1 мин)...';">
          <button type="submit">Собрать тестовый пакет</button>
        </form>
      </div>
    </body>
    </html>
    """


def batch_page(message, *, refresh=False, status=200):
    meta = '<meta http-equiv="refresh" content="4">' if refresh else ""
    return HTMLResponse(
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<link rel="stylesheet" href="/transport/assets/transport.css">'
        f'<title>Транспортные схемы</title>{meta}</head>'
        f'<body><p><a href="/transport/">← К форме</a></p><div class="box">{message}</div></body></html>',
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def routedistance(route):
    return route.get("distance_km")


async def run_batch(job, shipments, role, signatory, previous=None):
    results = []
    job["results"] = results
    service._points.clear()
    service._tariffs.clear()
    saved = {item: (variants, note) for item, variants, note in (previous or []) if variants}
    try:
        for shipment in shipments:
            if shipment in saved:
                variants, note = saved[shipment]
                results.append((shipment, variants, note))
                if note:
                    job["warnings"].append(f"Строка {shipment.row}. {note}")
                job["done"] += 1
                continue
            def update_stage(label):
                job["stage"] = f"Строка {shipment.row} · {label}"
            try:
                route = await service.build_combined_route(shipment.address_from, shipment.address_to, full_route=True, progress=update_stage)
                if route.get("mode") == "error" or route.get("distance_km") is None:
                    reason = route.get("rail_error") or route.get("comparison_summary") or "причина не указана"
                    variants, note = [], f"Маршрут не рассчитан ({reason})."
                    if shipment.note:
                        note += f" Примечание из Excel: {shipment.note}"
                    results.append((shipment, variants, note))
                    job["warnings"].append(f"Строка {shipment.row}. {note}")
                    job["done"] += 1
                    continue
                direct = [auto_leg(route, shipment.address_from, shipment.address_to)]
                combined = route.get("combined_legs")
                note = ""
                if combined and route["mode"] == "compare":
                    # 200–500 км: две полноценные схемы (прямой авто и авто–ЖД–авто) для сравнения.
                    variants = [("Прямой автомобильный маршрут", direct),
                                ("Комбинированный маршрут", combined)]
                elif combined:
                    # Свыше 500 км без сравнения: только ЖД-схема, прямой авто не печатаем.
                    variants = [("Комбинированный маршрут", combined)]
                elif route.get("mode") == "auto_only":
                    variants = [("Прямой автомобильный маршрут", direct)]
                else:
                    # По ТЗ свыше 200 км требуется авто/ЖД-сравнение или приоритет ЖД.
                    # Прямой авто не подменяет несобравшийся ЖД-вариант: строка нерассчитанная.
                    reason = route.get("rail_error") or route.get("comparison_summary") or "причина не указана"
                    variants, note = [], f"Автомобильный путь найден ({route['distance_km']} км). Вариант с ЖД не рассчитан. {reason}."
                if combined:
                    note = route.get("station_note", "")
                for _, legs in variants:
                    if any(leg["km"] <= 0 or not (OUTPUT_DIR / Path(leg["image"]).name).is_file()
                           for leg in legs):
                        raise ValueError("Отсутствует скриншот или подтверждённое расстояние участка.")
            except Exception:
                log.exception("Failed transport batch row %s", shipment.row)
                variants, note = [], "Проверьте адреса и доступность сервиса маршрутов. Схема не рассчитана."
            if shipment.note:
                note = " ".join(filter(None, (note, f"Примечание из Excel: {shipment.note}")))
            results.append((shipment, variants, note))
            if note:
                job["warnings"].append(f"Строка {shipment.row}. {note}")
            job["done"] += 1
        job["stage"] = "Формирование Word"
        if any(variants for _, variants, _ in results):
            job["file"] = await asyncio.to_thread(approval_report, results, OUTPUT_DIR, role, signatory)
        else:
            job["error"] = "Ни один маршрут не рассчитан."
    except Exception:
        log.exception("Transport approval report failed")
        job["error"] = "Не удалось сформировать Word."
    finally:
        job["finished"] = monotonic()


@app.post("/check-addresses")
async def check_addresses(request: Request, workbook: UploadFile = File(...)):
    if not request.headers.get("X-Auth-User"):
        raise HTTPException(401)
    try:
        rows = await asyncio.to_thread(load_shipments, await workbook.read(MAX_UPLOAD + 1), True)
        return {"groups": address_groups(rows)}
    except ValueError as error:
        raise HTTPException(400, detail=str(error)) from error
    finally:
        await workbook.close()


@app.post("/batch")
async def start_batch(request: Request, workbook: UploadFile = File(...),
                      previous_id: str = Form("", max_length=32),
                      edits: str = Form("[]", max_length=150000),
                      role: str = Form(..., max_length=200), signatory: str = Form(..., max_length=120)):
    global batch_task
    json_response = "application/json" in request.headers.get("accept", "")

    def reject(message, status):
        if json_response:
            return JSONResponse({"detail": message}, status_code=status)
        return batch_page(escape(message), status=status)

    owner = request.headers.get("X-Auth-User")
    if not owner:
        raise HTTPException(401)
    for identifier, job in list(batch_jobs.items()):
        if job["finished"] and monotonic() - job["finished"] > 3600:
            batch_jobs.pop(identifier)
            if job.get("file"):
                (OUTPUT_DIR / job["file"]).unlink(missing_ok=True)
    if calculation_busy():
        return reject("Транспортный инструмент занят другим расчётом. Повторите после его завершения.", 429)
    if not (workbook.filename or "").lower().endswith(".xlsx") or not role.strip() or not signatory.strip():
        return reject("Выберите XLSX и заполните реквизиты согласующего.", 400)
    try:
        shipments = await asyncio.to_thread(load_shipments, await workbook.read(MAX_UPLOAD + 1), True)
        shipments = apply_edits(shipments, edits)
        missing = [str(item.row) for item in shipments if not item.address_from or not item.address_to]
        if missing:
            return reject("Заполните оба адреса в строках " + ", ".join(missing), 400)
    except ValueError as error:
        return reject(str(error), 400)
    finally:
        await workbook.close()
    if calculation_busy():
        return reject("Транспортный инструмент занят другим расчётом. Повторите после его завершения.", 429)
    previous = None
    if previous_id:
        prior = owned_job(request, previous_id)
        if not prior.get("finished") or monotonic() - prior["finished"] > 3600:
            return reject("Предыдущий расчёт недоступен. Запустите полный расчёт.", 409)
        previous = prior.get("results")
    identifier = uuid4().hex
    job = {"owner": owner, "total": len(shipments), "done": 0, "warnings": [], "finished": None, "name": workbook.filename}
    batch_jobs[identifier] = job
    batch_task = asyncio.create_task(run_batch(job, shipments, role.strip(), signatory.strip(), previous))
    if json_response:
        return JSONResponse({"id": identifier}, status_code=202)
    return RedirectResponse(f"/transport/batch/{identifier}", status_code=303)


def owned_job(request, identifier):
    job = batch_jobs.get(identifier)
    if not job or job["owner"] != request.headers.get("X-Auth-User"):
        raise HTTPException(404)
    return job


@app.get("/batch/{identifier}")
async def batch_status(request: Request, identifier: str):
    job = owned_job(request, identifier)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({
            "name": job["name"], "done": job["done"], "total": job["total"],
            "stage": job.get("stage"),
            "failed": [item.row for item, variants, _ in job.get("results", []) if not variants],
            "warnings": job["warnings"], "finished": job["finished"] is not None,
            "error": job.get("error"),
            "download": f"/transport/batch/{identifier}/word" if job.get("file") else None,
        }, headers={"Cache-Control": "no-store"})
    if job["finished"] is None:
        return batch_page(f"<h2>Расчёт маршрутов</h2><p>Обработано строк: {job['done']} из {job['total']}.</p>",
                          refresh=True)
    warnings = "".join(f"<li>{escape(text)}</li>" for text in job["warnings"])
    if job.get("error"):
        return batch_page(f"<h2>{escape(job['error'])}</h2><ul>{warnings}</ul>")
    return batch_page(
        f'<h2>Расчёт завершён</h2><p>Обработано строк: {job["done"]}.</p>'
        f'<ul>{warnings}</ul><a href="/transport/batch/{identifier}/word" download>Скачать Word</a>'
    )


@app.get("/batch/{identifier}/word")
async def batch_download(request: Request, identifier: str):
    job = owned_job(request, identifier)
    path = OUTPUT_DIR / job["file"] if job.get("file") else None
    if not path or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, filename="Транспортные схемы — на согласование.docx")


@app.post("/build", response_class=HTMLResponse)
async def build_form(address_from: str = Form(...), address_to: str = Form(...)):
    try:
        async with manual_calculation():
            res = await service.build_combined_route(address_from, address_to, full_route=True)
    except HTTPException:
        raise
    except Exception as e:
        return HTMLResponse(f'<!doctype html><html lang="ru"><meta charset="utf-8"><link rel="stylesheet" href="/transport/assets/transport.css"><body><p><a href="/transport/">← К форме</a></p><h2>Маршрут не построен</h2><p>{escape(str(e))}</p></body></html>', status_code=400)

    auto_img_url = f"/transport/files/{escape(str(res['image_file']), quote=True)}"
    rail_block = ""
    if res.get("combined_legs"):
        blocks = []
        for leg in res["combined_legs"]:
            filename = escape(Path(leg["image"]).name, quote=True)
            origin, destination = escape(leg["from"]), escape(leg["to"])
            blocks.append(f"""
                <section class="box">
                  <h4>{escape(leg['mode'])} · {origin} → {destination} — {leg['km']:g} км</h4>
                  <p><a href="/transport/files/{filename}" download>Скачать PNG</a></p>
                  <img src="/transport/files/{filename}" alt="Схема участка">
                </section>
                """)
        rail_block = f"""
            <h3>Авто–ЖД–авто · {res['combined_distance_km']:g} км</h3>
            {''.join(blocks)}
            """
    elif res.get("mode") != "auto_only":
        rail_block = '<p>Комбинированный маршрут требует проверки. Показан прямой автомобильный вариант.</p>'

    return f"""
    <!doctype html>
    <html lang="ru">
    <head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/transport/assets/transport.css"><title>Результат</title></head>
    <body>
      <p><a href="/transport/">← К форме</a></p>
      <h3>{escape(str(res['recommended_transport']), quote=True)}</h3>
      <p style="font-size:16px;"><b>Итог / сравнение:</b> {escape(str(res['comparison_summary']), quote=True)}</p>
      <ul>
        <li><b>Откуда:</b> {escape(str(res['address_from']), quote=True)}</li>
        <li><b>Куда:</b> {escape(str(res['address_to']), quote=True)}</li>
      </ul>
      <div style="display:flex;gap:20px;flex-wrap:wrap;margin-top:16px;">
        <div style="flex:1;min-width:340px;">
          <h4>Автотранспорт (Яндекс.Карты) — {escape(str(res['distance']), quote=True)} ({escape(str(res['duration']), quote=True)})</h4>
          <p style="font-size:13px;">
            <a href="{escape(str(res['yandex_url']), quote=True)}" target="_blank" rel="noopener noreferrer">Открыть в Яндекс.Картах</a> |
            <a href="{auto_img_url}" download="{escape(str(res['image_file']), quote=True)}">Скачать Авто PNG</a>
          </p>
          <img src="{auto_img_url}" style="max-width:100%;border:1px solid #ccc;">
        </div>
      </div>
      {rail_block}
    </body>
    </html>
    """


@app.post("/build-mock-batch", response_class=HTMLResponse)
async def build_mock_batch():
    results = []
    async with manual_calculation():
        for item in MOCK_ITEMS:
            route_res = await service.build_combined_route(item["address_from"], item["address_to"])
            merged = {**item, **route_res}
            results.append(merged)

    excel_file = build_excel_report(results, OUTPUT_DIR)
    word_file = build_word_report(results, OUTPUT_DIR, MOCK_PROJECT_TITLE)

    rows_html = "".join(
        f"""
        <tr>
          <td>{i}</td>
          <td>{escape(str(r['material']), quote=True)}</td>
          <td>{escape(str(r['distance']), quote=True)}</td>
          <td>{escape(str(r.get('rail_distance_km', '-')), quote=True)}</td>
          <td>{escape(str(r.get('rail_station_from', '-')), quote=True)} → {escape(str(r.get('rail_station_to', '-')), quote=True)}</td>
          <td>{escape(str(r['comparison_summary']), quote=True)}</td>
          <td>
            <a href="/transport/files/{escape(str(r['image_file']), quote=True)}" target="_blank" rel="noopener noreferrer">Авто PNG</a>
            {f' | <a href="/transport/files/{escape(str(r["rail_image_file"]), quote=True)}" target="_blank" rel="noopener noreferrer">ЖД PNG</a>' if r.get("rail_image_file") else ''}
          </td>
        </tr>
        """
        for i, r in enumerate(results, start=1)
    )

    return f"""
    <!doctype html>
    <html lang="ru">
    <head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/transport/assets/transport.css"><title>Пакетный отчёт готов</title></head>
    <body>
      <p><a href="/transport/">← К форме</a></p>
      <h2>Пакетный расчёт (Авто + ЖД) завершён</h2>
      <p class="downloads">
        <a href="/transport/files/{excel_file}" download="{excel_file}">
          Скачать сводную таблицу (Excel)
        </a>
        <a href="/transport/files/{word_file}" download="{word_file}">
          Скачать схемы со скринами (Word)
        </a>
      </p>
      <div class="table-scroll"><table border="1" cellspacing="0" cellpadding="8" style="width:100%;border-collapse:collapse;font-size:13.5px;">
        <tr style="background:#f3f5f8;">
          <th>№</th><th>Материал</th><th>Авто</th><th>ЖД (км)</th><th>Станции ЕСР</th><th>Сравнение</th><th>Скрины</th>
        </tr>
        {rows_html}
      </table></div>
    </body>
    </html>
    """


@app.post("/api/route")
async def build_api(req: RouteRequest):
    try:
        async with manual_calculation():
            res = await service.build_combined_route(req.address_from, req.address_to, full_route=True)
        if res.get("image_file"):
            res["download_url"] = f"/transport/files/{escape(str(res['image_file']), quote=True)}"
        if res.get("rail_image_file"):
            res["rail_download_url"] = f"/transport/files/{escape(str(res['rail_image_file']), quote=True)}"
        return res
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/files/{filename}")
async def download_file(filename: str):
    safe_name = Path(filename).name
    if safe_name.startswith("transport_approval_"):
        raise HTTPException(404)
    path = OUTPUT_DIR / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Файл не найден")
    return FileResponse(path, filename=safe_name)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)