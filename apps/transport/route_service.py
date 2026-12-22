import asyncio
import os
import random
import re
import time
import uuid
from pathlib import Path
from typing import Optional

from playwright.async_api import Browser, BrowserContext, Page, Playwright, TimeoutError as PlaywrightTimeout, async_playwright

from station_finder import StationFinder, StationLookupError, extract_coords_from_yandex_url

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", str(BASE_DIR / "output")))
MIN_DELAY_SEC = float(os.getenv("MIN_DELAY_SEC", "4"))
PROXY_URL = os.getenv("PROXY_URL", "").strip() or None

HEADLESS = os.getenv("HEADLESS", "true").lower() == "true"
BROWSER_CHANNEL = os.getenv("BROWSER_CHANNEL", "").strip() or None


# Maps display long distances with ordinary or non-breaking thousands separators.
DISTANCE_NUMBER = r"\d+(?:[ \xa0\u202f\u2009]\d{3})*(?:[.,]\d+)?"
AUTO_DISTANCE = re.compile(rf"\b({DISTANCE_NUMBER})\s*(км|м)\b", re.I)
RAIL_DISTANCE = re.compile(rf"\b({DISTANCE_NUMBER})\s*км\b", re.I)


def distance_number(value: str) -> float:
    return float("".join(value.split()).replace(",", "."))


def parse_distance_km(dist_str: str) -> float:
    match = AUTO_DISTANCE.search(dist_str)
    if not match:
        raise ValueError(f"Не удалось прочитать расстояние: {dist_str!r}")
    value = distance_number(match[1])
    return round(value / 1000, 2) if match[2].lower() == "м" else value


def auto_leg(result, origin, destination):
    distance = result["distance_km"]
    if distance <= 0 or not result.get("image_file"):
        raise ValueError("Автомобильный участок не подтверждён картой.")
    return {"mode": "Авто", "from": origin, "to": destination, "km": distance,
            "image": result["image_file"]}


def recommend_transport_by_rule(distance_km: float) -> str:
    if distance_km <= 200:
        return "Авто (до 200 км)"
    if distance_km <= 500:
        return "Сравнение: Авто и ЖД (200–500 км)"
    return "ЖД транспорт (> 500 км)"


class YandexRouteService:
    def __init__(self) -> None:
        self._pw: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._lock = asyncio.Lock()
        self._last_request_ts = 0.0
        self.station_finder = StationFinder()
        self._auto_cache: dict = {}
        self._rail_cache: dict = {}

    async def start(self) -> None:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        if not self._pw:
            self._pw = await async_playwright().start()

        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--window-size=1440,900",
        ]
        if os.name != "nt":
            launch_args.extend(["--no-sandbox", "--disable-dev-shm-usage"])

        proxy_cfg = {"server": PROXY_URL} if PROXY_URL else None
        launch_kwargs = {
            "headless": HEADLESS,
            "args": launch_args,
            "proxy": proxy_cfg,
        }
        if BROWSER_CHANNEL:
            launch_kwargs["channel"] = BROWSER_CHANNEL
        elif HEADLESS:
            launch_kwargs["channel"] = "chromium"

        self._browser = await self._pw.chromium.launch(**launch_kwargs)

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._pw:
            await self._pw.stop()
            self._pw = None

    async def _ensure_browser(self) -> None:
        if not self._browser or not self._browser.is_connected():
            await self.start()

    async def _new_stealth_context(self) -> BrowserContext:
        ua_platform = "Windows NT 10.0; Win64; x64" if os.name == "nt" else "X11; Linux x86_64"
        user_agent = (
            f"Mozilla/5.0 ({ua_platform}) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{self._browser.version} Safari/537.36"
        )
        context = await self._browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="ru-RU",
            timezone_id="Europe/Moscow",
            user_agent=user_agent,
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        return context

    async def _dump_debug(self, page: Page, name: str = "debug_error.png") -> None:
        try:
            debug_path = OUTPUT_DIR / name
            await page.screenshot(path=str(debug_path), full_page=False)
            print(f"[DEBUG] Скрин ошибки: {debug_path}, URL: {page.url}")
        except Exception:
            pass

    async def _fill_route_point(self, page: Page, placeholder_part: str, index: int, address: str) -> None:
        locator = page.locator(f'input[placeholder*="{placeholder_part}"]:visible').first
        if await locator.count() == 0:
            locator = page.locator("input:visible").nth(index)

        await locator.wait_for(state="visible", timeout=10000)
        try:
            await locator.click(timeout=6500)
        except PlaywrightTimeout:
            # The address is supplied explicitly. Decline the map's optional location prompt.
            dialog = page.locator(".dialog").filter(has_text="Карты не знают, где вы находитесь")
            later = dialog.get_by_text("Не сейчас", exact=True).first
            if not await later.is_visible():
                raise
            await later.click(timeout=3500)
            await locator.click(timeout=6500)
        await locator.fill("")
        await locator.type(address, delay=random.randint(35, 70))
        await asyncio.sleep(1.2)

        suggest = page.locator(
            '[class*="suggest-item"]:visible, [role="option"]:visible, [class*="suggest"] li:visible'
        ).first
        try:
            await suggest.wait_for(state="visible", timeout=6000)
            await asyncio.sleep(0.3)
            await suggest.click()
        except Exception:
            await locator.press("ArrowDown")
            await asyncio.sleep(0.3)
            await locator.press("Enter")

    async def _build_auto_unlocked(self, address_from: str, address_to: str) -> dict:
        await self._ensure_browser()

        cache_key = (address_from, address_to)
        cached = self._auto_cache.get(cache_key)
        if cached and (OUTPUT_DIR / Path(cached["image_file"]).name).is_file():
            return dict(cached)

        last_exc = None
        for attempt_no in range(2):
            try:
                result = await self._build_auto_once(address_from, address_to)
                self._auto_cache[cache_key] = dict(result)
                return result
            except RuntimeError as e:
                last_exc = e
                msg = str(e).lower()
                retryable = ("километраж" in msg or "не удалось распознать" in msg
                             or "подтверждён картой" in msg or "не подтвержд" in msg)
                if not retryable or attempt_no == 1:
                    raise
                print(f"[Авто] Повтор после незагруженной карты: {address_from} -> {address_to}")
                await asyncio.sleep(2.0)
        raise last_exc  # pragma: no cover

    async def _build_auto_once(self, address_from: str, address_to: str) -> dict:
        await self._ensure_browser()

        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < MIN_DELAY_SEC:
            await asyncio.sleep(MIN_DELAY_SEC - elapsed + random.uniform(0.5, 1.5))

        context = await self._new_stealth_context()
        page = await context.new_page()

        try:
            print(f"[Авто] Строю маршрут: {address_from} -> {address_to}")
            await page.goto(
                "https://yandex.ru/maps/?mode=routes&rtt=auto",
                wait_until="domcontentloaded",
                timeout=30000,
            )

            try:
                await page.locator("input:visible").first.wait_for(state="visible", timeout=15000)
            except Exception:
                pass
            await asyncio.sleep(1.5)

            if "showcaptcha" in page.url or await page.locator('[class*="CheckboxCaptcha"]').count() > 0:
                await self._dump_debug(page)
                raise RuntimeError("Яндекс показал SmartCaptcha (см. output/debug_error.png).")

            await self._fill_route_point(page, "Откуда", 0, address_from)
            await asyncio.sleep(random.uniform(0.8, 1.3))
            await self._fill_route_point(page, "Куда", 1, address_to)

            distance = None
            duration = None
            route_url = page.url

            def _parse_snippet(text_blob):
                dm = AUTO_DISTANCE.search(text_blob)
                tm = re.search(r"\b((?:\d+\s*дн\.?\s*)?(?:\d+\s*ч\s*)?\d+\s*мин|\d+\s*ч)\b", text_blob)
                if dm and tm:
                    return " ".join(dm.group().split()), tm.group(1).replace("\xa0", " ")
                return None, None

            def _duration_minutes(tstr):
                # Время из карточки Яндекса в минуты: «2 дн. 9 ч 26 мин», «4 ч 35 мин», «29 мин».
                if not tstr:
                    return 10 ** 9
                s = str(tstr).replace("\xa0", " ")
                days = int(m.group(1)) if (m := re.search(r"(\d+)\s*дн", s)) else 0
                hours = int(m.group(1)) if (m := re.search(r"(\d+)\s*ч(?![а-яА-Я])", s)) else 0
                mins = int(m.group(1)) if (m := re.search(r"(\d+)\s*мин", s)) else 0
                return days * 1440 + hours * 60 + mins

            for attempt in range(2):
                found = None
                for _ in range(25):
                    await asyncio.sleep(0.5)
                    if "showcaptcha" in page.url:
                        await self._dump_debug(page)
                        raise RuntimeError("Яндекс показал SmartCaptcha при построении маршрута.")
                    # Выбираем КРАТЧАЙШИЙ по расстоянию вариант из ВСЕХ карточек Яндекса,
                    # а не первый (самый быстрый): для ТС время неважно, важен минимум км.
                    # Яндекс сначала показывает 3 карточки и кнопку «Ещё N вариантов» — её раскрываем,
                    # иначе кратчайший может оказаться среди скрытых (как 8,0 км в ТС8).
                    for _expand in range(4):
                        more = page.locator("button:visible, [role='button']:visible").filter(has_text=re.compile(r"Ещё\s*\d+\s*вариант", re.I)).first
                        if await more.count() > 0:
                            try:
                                await more.click(timeout=3000)
                                await asyncio.sleep(1.2)
                                continue
                            except Exception:
                                break
                        break
                    # Список вариантов прокручиваем ВНИЗ только для чтения скрытых карточек;
                    # перед съёмкой ниже вернём панель наверх, иначе в кадр попадает реклама.
                    try:
                        await page.evaluate("""() => {
                            const sc = document.querySelector('.route-list-view__list, [class*=\"scroll__container\"]');
                            if (sc) sc.scrollTop = sc.scrollHeight;
                        }""")
                        await asyncio.sleep(0.6)
                    except Exception:
                        pass
                    snippets = page.locator('[class*="route-snippet-view"]')
                    candidates = []
                    if await snippets.count() > 0:
                        for si in range(await snippets.count()):
                            el = snippets.nth(si)
                            try:
                                if not await el.is_visible():
                                    continue
                                txt = await el.inner_text()
                            except Exception:
                                continue
                            dstr, tstr = _parse_snippet(txt)
                            if dstr:
                                try:
                                    candidates.append((parse_distance_km(dstr), si, dstr, tstr))
                                except Exception:
                                    pass
                    elif await page.locator('[class*="sidebar"]').count() > 0:
                        txt = await page.locator('[class*="sidebar"]').first.inner_text()
                        dstr, tstr = _parse_snippet(txt)
                        if dstr:
                            candidates.append((parse_distance_km(dstr), 0, dstr, tstr))
                    if candidates:
                        # Сначала минимум километров; при равном километраже — меньшее время в пути.
                        candidates.sort(key=lambda x: (x[0], _duration_minutes(x[3]), x[1]))
                        found = candidates[0]
                        break
                if found:
                    dist_km_pick, pick_idx, distance, duration = found
                    if pick_idx > 0:
                        try:
                            await snippets.nth(pick_idx).click(timeout=4000)
                            await asyncio.sleep(1.5)
                            # После клика активная карточка должна показать тот же километраж:
                            # перечитываем активный snippet, если клик не применился — оставляем выбранный.
                            active = page.locator('[class*="route-snippet-view"][class*="_active"]').first
                            if await active.count() > 0:
                                ad, at = _parse_snippet(await active.inner_text())
                                if ad:
                                    distance, duration = ad, at
                        except Exception:
                            pass
                    route_url = page.url
                    break
                if attempt:
                    break
                origin, destination = extract_coords_from_yandex_url(page.url)
                if origin and destination:
                    break
                if not origin:
                    await self._fill_route_point(page, "Откуда", 0, address_from)
                if not destination:
                    await self._fill_route_point(page, "Куда", 1, address_to)

            if not distance:
                await self._dump_debug(page)
                raise RuntimeError("Не удалось распознать километраж (см. output/debug_error.png).")

            # Дожидаемся прорисовки плиток карты после появления текста маршрута:
            # иначе слева остаётся пустой спиннер, а попап может перекрыть центр.
            await asyncio.sleep(2.0)
            for _ in range(12):
                tiles = await page.evaluate("""() => {
                    const imgs = [...document.querySelectorAll('img')]
                        .filter(i => i.complete && i.naturalWidth > 0);
                    const canvases = [...document.querySelectorAll('canvas')]
                        .filter(c => c.width > 100 && c.height > 100);
                    return imgs.length + canvases.length;
                }""")
                if tiles and tiles >= 3:
                    break
                await asyncio.sleep(0.7)
            else:
                print("[Авто] Карта ещё не прорисовалась полностью; повторяю ожидание коротко.")
            await asyncio.sleep(1.0)

            # Add map padding when the map provides its zoom-out control.
            zoom_out = page.get_by_role("button", name=re.compile(r"уменьшить|zoom out", re.I))
            if await zoom_out.count() and await zoom_out.first.is_visible():
                await zoom_out.first.click()
            else:
                # The map takes the right part of this desktop viewport.
                await page.mouse.move(930, 450)
                await page.mouse.wheel(0, 120)
            await asyncio.sleep(1.0)

            await page.evaluate(
                """() => {
                    const hide = (el) => { el.style.setProperty('display', 'none', 'important'); };
                    // Панель маршрутов возвращаем НАВЕРХ: после чтения скрытых вариантов
                    // список мог остаться прокрученным вниз (в кадр попадала реклама).
                    for (const sc of document.querySelectorAll('.scroll__container, .route-list-view__list, [class*=\"scroll\"]')) {
                        try { sc.scrollTop = 0; } catch(e) {}
                    }
                    window.scrollTo(0, 0);
                    // «Поедете позже?» — попап поверх карты
                    for (const el of document.querySelectorAll('div, section, aside')) {
                        const txt = (el.innerText || '').trim();
                        if (txt.startsWith('Поедете позже') && txt.length < 320) hide(el);
                    }
                    // Реклама и видео внутри панели маршрута: прячем небольшие блоки
                    // в левой колонке, чтобы не задеть саму карту (класс может совпасть у карты).
                    for (const el of document.querySelectorAll('*')) {
                        const cls = String(el.className || '');
                        if (!/adv|advert|banner/i.test(cls) && !/реклам/i.test(String(el.innerText||'').slice(0,60))) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width > 120 && r.width < 480 && r.height > 40 && r.height < 340 && r.left < 480) hide(el);
                    }
                    // Close floating video widgets in the lower-left area of the map.
                    for (const button of document.querySelectorAll('[aria-label], [title], [class*="close"]')) {
                        const r = button.getBoundingClientRect();
                        const label = [button.getAttribute('aria-label'), button.getAttribute('title'), String(button.className || '')].join(' ');
                        if (r.left > 420 && r.left < 780 && r.top > 620 && r.width >= 10 && r.width <= 40 && r.height >= 10 && r.height <= 40 && /close|закрыть/i.test(label)) {
                            button.click();
                        }
                    }
                    for (const video of document.querySelectorAll('video, iframe, [class*="video-player"], [class*="videoPlayer"], [class*="dashcam"], [class*="video-preview"]')) {
                        const initial = video.getBoundingClientRect();
                        if (video.tagName === 'IFRAME' && !(initial.width > 100 && initial.width < 450 && initial.height > 50 && initial.height < 320)) continue;
                        let box = video;
                        let overlay = null;
                        for (let i = 0; i < 6 && box; i++) {
                            const rect = box.getBoundingClientRect();
                            if (rect.width > 150 && rect.width < 450 && rect.height < 320) {
                                // First button may start video instead of closing it. Hide the overlay.
                                overlay = box;
                            } else if (rect.width >= 450 || rect.height >= 320) {
                                break;
                            }
                            box = box.parentElement;
                        }
                        hide(overlay || video);
                    }
                }"""
            )
            await asyncio.sleep(0.6)

            # Capture the route and the selected distance together.
            filename = f"auto_{uuid.uuid4().hex[:10]}.png"
            filepath = OUTPUT_DIR / filename
            await page.screenshot(path=str(filepath), full_page=False)

            dist_km = parse_distance_km(distance)
            print(f"[Авто] Готово: {distance} ({duration}) -> {filename}")

            return {
                "address_from": address_from,
                "address_to": address_to,
                "distance": distance,
                "distance_km": dist_km,
                "recommended_transport": recommend_transport_by_rule(dist_km),
                "duration": duration,
                "yandex_url": route_url,
                "image_file": filename,
            }
        except Exception:
            await self._dump_debug(page)
            raise
        finally:
            self._last_request_ts = time.monotonic()
            await context.close()

    async def _build_rail_unlocked(self, station_from: dict, station_to: dict) -> dict:
        await self._ensure_browser()
        rail_cache_key = (station_from["code"], station_to["code"])
        cached_rail = self._rail_cache.get(rail_cache_key)
        if cached_rail and (OUTPUT_DIR / Path(cached_rail["rail_image_file"]).name).is_file():
            return dict(cached_rail)
        result_rail = await self._build_rail_once(station_from, station_to)
        self._rail_cache[rail_cache_key] = dict(result_rail)
        return result_rail

    async def _build_rail_once(self, station_from: dict, station_to: dict) -> dict:
        await self._ensure_browser()
        context = await self._new_stealth_context()
        page = await context.new_page()

        from_code = station_from["code"]
        to_code = station_to["code"]
        rail_url = (
            f"https://online.freicon.ru/info/tariff-distance-calculation"
            f"?fromCode={from_code}&toCode={to_code}&dataType=allPoints"
        )

        try:
            print(f"[ЖД] Строю маршрут на FreiCON: {station_from['name']} ({from_code}) -> {station_to['name']} ({to_code})")
            await page.goto(rail_url, wait_until="domcontentloaded", timeout=35000)
            try:
                await page.wait_for_load_state("networkidle", timeout=12000)
            except Exception:
                pass
            await asyncio.sleep(2.5)

            # Если расчёт не запустился сам по query-параметрам — нажимаем кнопку Выполнить / Рассчитать
            body_text = await page.locator("body").inner_text()
            if not RAIL_DISTANCE.search(body_text):
                calc_btn = page.locator("button:visible").filter(
                    has_text=re.compile(r"Выполнить|Рассчитать", re.I)
                ).first
                if await calc_btn.count() > 0:
                    await calc_btn.click()

            rail_km = None
            for _ in range(25):
                await asyncio.sleep(0.6)
                body_text = await page.locator("body").inner_text()

                # Ищем итоговое расстояние в тексте результата
                m_total = re.search(
                    rf"(?:Всего|Итого|Общее\s+расстояние|Тарифное\s+расстояние)[^\d\n]{{0,40}}({DISTANCE_NUMBER})\s*км",
                    body_text,
                    re.I,
                )
                if m_total:
                    rail_km = distance_number(m_total[1])
                    break

                # Запасной поиск по всем числам с "км" (кроме нулей)
                nums = [distance_number(x) for x in RAIL_DISTANCE.findall(body_text)]
                if nums and max(nums) > 5 and ("маршрут" in body_text.lower() or "станц" in body_text.lower()):
                    rail_km = max(nums)
                    break

            if rail_km is None:
                await self._dump_debug(page, "debug_rail_error.png")
                print(f"[DEBUG ЖД] Текст страницы:\n{body_text[:600]}")
                raise RuntimeError("Не удалось получить ЖД-расстояние на FreiCON (см. output/debug_rail_error.png).")

            # Ждём прорисовку ЖД-карты: карта строится ниже таблицы и может ещё грузиться.
            # Снимаем расширенный кадр: заголовок + таблица + карта целиком (как в ручной редакции).
            await asyncio.sleep(2.0)
            try:
                show_btn = page.locator("button:visible").filter(has_text=re.compile(r"^Показать$", re.I)).first
                if await show_btn.count() > 0:
                    await show_btn.click(timeout=3000)
            except Exception:
                pass
            for _ in range(16):
                ready = await page.evaluate("""() => {
                    const mapEl = document.querySelector('.leaflet-container, [class*=\"leaflet\"]');
                    if (!mapEl) return false;
                    const tiles = mapEl.querySelectorAll('img.leaflet-tile, .leaflet-tile');
                    const paths = mapEl.querySelectorAll('path, polyline');
                    return (tiles.length >= 2 || paths.length >= 1);
                }""")
                if ready:
                    break
                await asyncio.sleep(0.8)
            await asyncio.sleep(1.2)
            # Обрезаем кадр как в эталоне: без верхней шапки сайта и без бокового меню,
            # только основное содержание (заголовок расчёта, таблица станций и карта маршрута).
            # Основной блок — MAIN.content / SECTION с заголовком; карту расширяем на всю ширину обрезки.
            clip = await page.evaluate("""() => {
                const h1 = [...document.querySelectorAll('h1,h2,h3')].find(e => (e.innerText||'').includes('Расчет тарифного'));
                const main = document.querySelector('main.content, main') || document.querySelector('.layout-wrapper');
                const mapEl = document.querySelector('.leaflet-container');
                let x = 0, y = 0, w = window.innerWidth;
                if (h1) { const r = h1.getBoundingClientRect(); x = Math.max(0, r.x - 8); y = Math.max(0, r.y + window.scrollY - 10); }
                if (main) { const r = main.getBoundingClientRect(); if (!h1) y = Math.max(0, r.y + window.scrollY); w = r.width; }
                // карта может быть уже основного блока — обрезку не сужаем уже карты
                let bottom = document.body.scrollHeight;
                if (mapEl) { const r = mapEl.getBoundingClientRect(); bottom = r.y + window.scrollY + r.height + 90; }
                return {x: Math.round(x), y: Math.round(y), width: Math.round(w), height: Math.round(Math.max(300, bottom - y))};
            }""")
            # Широкое окно на время съёмки: карта FreiCON в эталоне идёт во всю ширину содержания.
            try:
                await page.set_viewport_size({"width": 1920, "height": 1100})
                await asyncio.sleep(1.5)
                clip = await page.evaluate("""() => {
                    const h1 = [...document.querySelectorAll('h1,h2,h3')].find(e => (e.innerText||'').includes('Расчет тарифного'));
                    const main = document.querySelector('main.content, main') || document.querySelector('.layout-wrapper');
                    const mapEl = document.querySelector('.leaflet-container');
                    let x = 0, y = 0, w = window.innerWidth;
                    if (h1) { const r = h1.getBoundingClientRect(); x = Math.max(0, r.x - 8); y = Math.max(0, r.y + window.scrollY - 10); }
                    if (main) { const r = main.getBoundingClientRect(); w = r.width; }
                    let bottom = document.body.scrollHeight;
                    if (mapEl) { const r = mapEl.getBoundingClientRect(); bottom = r.y + window.scrollY + r.height + 90; }
                    return {x: Math.round(x), y: Math.round(y), width: Math.round(w), height: Math.round(Math.max(300, bottom - y))};
                }""")
            except Exception:
                pass
            rail_filename = f"rail_{uuid.uuid4().hex[:10]}.png"
            rail_path = OUTPUT_DIR / rail_filename
            try:
                await page.screenshot(path=str(rail_path), full_page=True, clip=clip)
            except Exception:
                await page.screenshot(path=str(rail_path), full_page=True)
            print(f"[ЖД] Готово: {rail_km} км -> {rail_filename}")

            return {
                "rail_station_from": f"{station_from['name']} ({from_code})",
                "rail_station_to": f"{station_to['name']} ({to_code})",
                "rail_pickup_from_km": station_from.get("distance_to_point_km"),
                "rail_pickup_to_km": station_to.get("distance_to_point_km"),
                "rail_distance_km": round(rail_km, 1),
                "rail_url": page.url,
                "rail_image_file": rail_filename,
            }
        except Exception:
            await self._dump_debug(page, "debug_rail_error.png")
            raise
        finally:
            await context.close()

    async def build_auto_route(self, address_from: str, address_to: str) -> dict:
        async with self._lock:
            return await self._build_auto_unlocked(address_from, address_to)

    async def build_combined_route(self, address_from: str, address_to: str, *, full_route=False) -> dict:
        async with self._lock:
            try:
                auto_res = await self._build_auto_unlocked(address_from, address_to)
            except Exception as e:
                # Прямой участок нужен для правила 200/500 и для сравнения: без него строку
                # нельзя классифицировать. Но не роняем весь батч одной строкой — возвращаем
                # явную ошибку строки, батч пометит её как нерассчитанную и продолжит дальше.
                result = {
                    "address_from": address_from, "address_to": address_to,
                    "distance": None, "distance_km": None, "duration": None,
                    "recommended_transport": None, "yandex_url": "", "image_file": None,
                    "mode": "error", "rail_error": f"Прямой авто не построен: {e}",
                    "comparison_summary": f"Прямой авто не построен: {e}",
                    "combined_legs": None,
                }
                return result
            dist_km = auto_res["distance_km"]

            result = {
                **auto_res,
                "mode": "auto_only",
                "rail_error": None,
                "combined_legs": None,
                "comparison_summary": f"Только автотранспорт ({dist_km} км <= 200 км)",
            }

            if dist_km > 200:
                result["mode"] = "compare" if dist_km <= 500 else "rail_priority"

                c1, c2 = extract_coords_from_yandex_url(auto_res["yandex_url"])
                if not c1:
                    c1 = await self.station_finder.geocode_fallback(address_from)
                if not c2:
                    c2 = await self.station_finder.geocode_fallback(address_to)

                if c1 and c2:
                    errors: list[str] = []
                    candidates = []
                    for point, label in ((c1, "отправления"), (c2, "назначения")):
                        try:
                            stations = await self.station_finder.regional_candidates(*point, limit=3)
                            if not stations:
                                errors.append(f"В районе {label} нет подтверждённых грузовых станций в радиусе 80 км")
                        except StationLookupError as error:
                            stations = []
                            errors.append(f"Район {label}: {error}")
                        candidates.append(stations)
                    from_candidates, to_candidates = candidates
                    rail_options = []  # (rail_km, st_from, st_to, rail_res)
                    for st_from in from_candidates:
                        for st_to in to_candidates:
                            if st_from["code"] == st_to["code"]:
                                continue
                            try:
                                rail_res = await self._build_rail_unlocked(st_from, st_to)
                                rail_options.append((rail_res["rail_distance_km"], st_from, st_to, rail_res))
                            except Exception as e:
                                errors.append(f"{st_from['name']} ({st_from['code']}) → {st_to['name']} ({st_to['code']}): {e}")
                    best = None  # (total_km, st_from, st_to, rail_res, legs)
                    if rail_options:
                        rail_options.sort(key=lambda x: x[0])
                        tried = 0
                        for rail_km0, st_from, st_to, rail_res in rail_options:
                            if not full_route:
                                best = (rail_km0, st_from, st_to, rail_res, None)
                                break
                            if tried >= 3:
                                break  # автоучастки строим не более чем для трёх лучших пар
                            tried += 1
                            try:
                                origin_station = f"{st_from['lat']}, {st_from['lon']}"
                                destination_station = f"{st_to['lat']}, {st_to['lon']}"
                                first = await self._build_auto_unlocked(address_from, origin_station)
                                last = await self._build_auto_unlocked(destination_station, address_to)
                                legs = [
                                    auto_leg(first, address_from, rail_res["rail_station_from"]),
                                    {"mode": "ЖД", "from": rail_res["rail_station_from"],
                                     "to": rail_res["rail_station_to"], "km": rail_km0,
                                     "image": rail_res["rail_image_file"]},
                                    auto_leg(last, rail_res["rail_station_to"], address_to),
                                ]
                                total_km = round(sum(leg["km"] for leg in legs), 2)
                                if best is None or total_km < best[0]:
                                    best = (total_km, st_from, st_to, rail_res, legs)
                            except Exception as e:
                                errors.append(f"автоучастки {st_from['name']} ({st_from['code']}) → {st_to['name']} ({st_to['code']}): {e}")
                    if best is not None:
                        total_km, st_from, st_to, rail_res, legs = best
                        result.update(rail_res)
                        if full_route:
                            result["combined_legs"] = legs
                            result["combined_distance_km"] = total_km
                            if any(station.get("source") in ("OSM", "directory") for station in (st_from, st_to)):
                                result["station_note"] = "Грузовые признаки станций получены из справочников; возможность конкретной перевозки требует подтверждения."
                            rail_km = total_km
                        else:
                            rail_km = rail_res["rail_distance_km"]
                        transport_name = "Авто–ЖД–авто" if full_route else "ЖД"
                        diff = round(rail_km - dist_km, 1)
                        sign = "+" if diff > 0 else ""
                        if dist_km <= 500:
                            result["comparison_summary"] = (
                                f"Авто: {dist_km} км | {transport_name}: {rail_km} км (разница {sign}{diff} км)"
                            )
                        else:
                            result["comparison_summary"] = (
                                f"Приоритет {transport_name}: {rail_km} км (для справки Авто: {dist_km} км)"
                            )
                    else:
                        detail = "; ".join(errors) if errors else "нет грузовых станций в радиусе 80 км"
                        result["rail_error"] = detail
                        result["comparison_summary"] = f"Авто: {dist_km} км | ЖД не собран: {detail}"
                else:
                    result["rail_error"] = "Не удалось определить координаты для подбора ЖД-станции"
                    result["comparison_summary"] = (
                        f"Авто: {dist_km} км | Не удалось определить координаты для подбора ЖД-станции"
                    )

            return result