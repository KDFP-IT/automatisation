from contextlib import asynccontextmanager
from pathlib import Path
from html import escape
from fastapi.staticfiles import StaticFiles

import uvicorn
from fastapi import FastAPI, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from report_builder import build_excel_report, build_word_report
from route_service import OUTPUT_DIR, YandexRouteService

service = YandexRouteService()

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
    try:
        yield
    finally:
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
        <h3>Маршрут по двум адресам</h3>
        <p style="color:#555;font-size:14px;">
          До 200 км — строится только Авто. От 200 км — программа сама подбирает ближайшие станции ЕСР и строит сравнение Авто vs ЖД.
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


@app.post("/build", response_class=HTMLResponse)
async def build_form(address_from: str = Form(...), address_to: str = Form(...)):
    try:
        res = await service.build_combined_route(address_from, address_to)
    except Exception as e:
        return HTMLResponse(f'<!doctype html><html lang="ru"><meta charset="utf-8"><link rel="stylesheet" href="/transport/assets/transport.css"><body><p><a href="/transport/">← К форме</a></p><h2>Маршрут не построен</h2><p>{escape(str(e))}</p></body></html>', status_code=400)

    auto_img_url = f"/transport/files/{escape(str(res['image_file']), quote=True)}"
    rail_block = ""
    if res.get("rail_image_file"):
        rail_img_url = f"/transport/files/{escape(str(res['rail_image_file']), quote=True)}"
        rail_block = f"""
        <div style="flex:1;min-width:340px;">
          <h4>ЖД транспорт (FreiCON) — {escape(str(res.get('rail_distance_km')), quote=True)} км</h4>
          <p style="font-size:13px;">
            Станции: <b>{escape(str(res.get('rail_station_from')), quote=True)}</b> → <b>{escape(str(res.get('rail_station_to')), quote=True)}</b><br>
            <a href="{escape(str(res.get('rail_url')), quote=True)}" target="_blank" rel="noopener noreferrer">Открыть расчёт FreiCON</a> |
            <a href="{rail_img_url}" download="{escape(str(res['rail_image_file']), quote=True)}">Скачать ЖД PNG</a>
          </p>
          <img src="{rail_img_url}" style="max-width:100%;border:1px solid #ccc;">
        </div>
        """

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
        {rail_block}
      </div>
    </body>
    </html>
    """


@app.post("/build-mock-batch", response_class=HTMLResponse)
async def build_mock_batch():
    results = []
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
        res = await service.build_combined_route(req.address_from, req.address_to)
        res["download_url"] = f"/transport/files/{escape(str(res['image_file']), quote=True)}"
        if res.get("rail_image_file"):
            res["rail_download_url"] = f"/transport/files/{escape(str(res['rail_image_file']), quote=True)}"
        return res
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/files/{filename}")
async def download_file(filename: str):
    safe_name = Path(filename).name
    path = OUTPUT_DIR / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Файл не найден")
    return FileResponse(path, filename=safe_name)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)