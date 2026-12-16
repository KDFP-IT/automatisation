import asyncio
import os
import random
import re
import time
import uuid
from pathlib import Path
from typing import Optional

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from station_finder import StationFinder, extract_coords_from_yandex_url

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", str(BASE_DIR / "output")))
MIN_DELAY_SEC = float(os.getenv("MIN_DELAY_SEC", "4"))
PROXY_URL = os.getenv("PROXY_URL", "").strip() or None

HEADLESS = os.getenv("HEADLESS", "true").lower() == "true"
BROWSER_CHANNEL = os.getenv("BROWSER_CHANNEL", "").strip() or None


def parse_distance_km(dist_str: str) -> float:
    clean = dist_str.replace("\xa0", " ").replace(",", ".").strip().lower()
    num_match = re.search(r"(\d+(?:\.\d+)?)", clean)
    if not num_match:
        return 0.0
    val = float(num_match.group(1))
    if "км" not in clean and clean.endswith("м"):
        return round(val / 1000.0, 2)
    return round(val, 2)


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
        await locator.click()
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

            for _ in range(25):
                await asyncio.sleep(0.5)
                if "showcaptcha" in page.url:
                    await self._dump_debug(page)
                    raise RuntimeError("Яндекс показал SmartCaptcha при построении маршрута.")

                snippet = page.locator('[class*="route-snippet"], [class*="auto-route-snippet"]').first
                text_blob = ""
                if await snippet.count() > 0:
                    text_blob = await snippet.inner_text()
                else:
                    sidebar = page.locator('[class*="sidebar"]').first
                    if await sidebar.count() > 0:
                        text_blob = await sidebar.inner_text()

                dist_match = re.search(r"\b(\d+(?:[.,]\d+)?\s*(?:км|м))\b", text_blob)
                time_match = re.search(
                    r"\b((?:\d+\s*дн\.?\s*)?(?:\d+\s*ч\s*)?\d+\s*мин|\d+\s*ч)\b",
                    text_blob,
                )
                if dist_match and time_match:
                    distance = dist_match.group(1).replace("\xa0", " ")
                    duration = time_match.group(1).replace("\xa0", " ")
                    route_url = page.url
                    break

            if not distance:
                await self._dump_debug(page)
                raise RuntimeError("Не удалось распознать километраж (см. output/debug_error.png).")

            await asyncio.sleep(3.5)

            await page.evaluate(
                """() => {
                    for (const el of document.querySelectorAll('div, section, aside')) {
                        const txt = (el.innerText || '').trim();
                        if (txt.startsWith('Поедете позже') && txt.length < 250) {
                            const btn = el.querySelector('button, [role="button"], [aria-label*="Закрыть"]');
                            if (btn) btn.click();
                            else el.style.display = 'none';
                        }
                    }
                    for (const video of document.querySelectorAll('video')) {
                        let box = video.parentElement;
                        for (let i = 0; i < 6 && box; i++) {
                            const rect = box.getBoundingClientRect();
                            if (rect.width > 150 && rect.width < 450 && rect.height < 320) {
                                const closeBtn = box.querySelector('button, [role="button"], [class*="close"]');
                                if (closeBtn) closeBtn.click();
                                else box.style.display = 'none';
                                break;
                            }
                            box = box.parentElement;
                        }
                    }
                }"""
            )
            await asyncio.sleep(0.5)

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
        context = await self._new_stealth_context()
        page = await context.new_page()

        from_code = station_from["code"]
        to_code = station_to["code"]
        rail_url = (
            f"https://online.freicon.ru/info/tariff-distance-calculation"
            f"?fromCode={from_code}&toCode={to_code}&dataType=transitPointsOnly"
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
            if not re.search(r"\b\d+\s*км\b", body_text):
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
                    r"(?:Всего|Итого|Общее\s+расстояние|Тарифное\s+расстояние)[^\d\n]{0,40}(\d+(?:[.,]\d+)?)\s*км",
                    body_text,
                    re.I,
                )
                if m_total:
                    rail_km = float(m_total.group(1).replace(",", "."))
                    break

                # Запасной поиск по всем числам с "км" (кроме нулей)
                nums = [
                    float(x.replace(",", "."))
                    for x in re.findall(r"\b(\d+(?:[.,]\d+)?)\s*км\b", body_text)
                    if float(x.replace(",", ".")) > 5
                ]
                if nums and ("маршрут" in body_text.lower() or "станц" in body_text.lower()):
                    rail_km = max(nums)
                    break

            if rail_km is None:
                await self._dump_debug(page, "debug_rail_error.png")
                print(f"[DEBUG ЖД] Текст страницы:\n{body_text[:600]}")
                raise RuntimeError("Не удалось получить ЖД-расстояние на FreiCON (см. output/debug_rail_error.png).")

            # Ждём прорисовку ЖД-карты и прокручиваем к ней при необходимости
            await asyncio.sleep(3.5)
            await page.evaluate(
                """() => {
                    const mapEl = document.querySelector('.leaflet-container, canvas, [class*="map"]');
                    if (mapEl) mapEl.scrollIntoView({behavior: 'instant', block: 'center'});
                }"""
            )
            await asyncio.sleep(1.5)

            rail_filename = f"rail_{uuid.uuid4().hex[:10]}.png"
            await page.screenshot(path=str(OUTPUT_DIR / rail_filename), full_page=False)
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

    async def build_combined_route(self, address_from: str, address_to: str) -> dict:
        async with self._lock:
            auto_res = await self._build_auto_unlocked(address_from, address_to)
            dist_km = auto_res["distance_km"]

            result = {
                **auto_res,
                "mode": "auto_only",
                "rail_error": None,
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
                    st_from = await self.station_finder.find_nearest_station(c1[0], c1[1])
                    st_to = await self.station_finder.find_nearest_station(c2[0], c2[1])

                    if st_from and st_to and st_from["code"] != st_to["code"]:
                        try:
                            rail_res = await self._build_rail_unlocked(st_from, st_to)
                            result.update(rail_res)
                            rail_km = rail_res["rail_distance_km"]
                            diff = round(rail_km - dist_km, 1)
                            sign = "+" if diff > 0 else ""
                            if dist_km <= 500:
                                result["comparison_summary"] = (
                                    f"Авто: {dist_km} км | ЖД: {rail_km} км (разница {sign}{diff} км)"
                                )
                            else:
                                result["comparison_summary"] = (
                                    f"Приоритет ЖД: {rail_km} км (для справки Авто: {dist_km} км)"
                                )
                        except Exception as e:
                            result["rail_error"] = str(e)
                            result["comparison_summary"] = f"Авто: {dist_km} км | ЖД: ошибка расчёта ({e})"
                    else:
                        result["comparison_summary"] = (
                            f"Авто: {dist_km} км | Не найдены разные ЖД-станции рядом с точками"
                        )
                else:
                    result["comparison_summary"] = (
                        f"Авто: {dist_km} км | Не удалось определить координаты для подбора ЖД-станции"
                    )

            return result