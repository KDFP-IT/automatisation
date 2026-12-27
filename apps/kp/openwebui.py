import hashlib, base64, json, re, secrets, ssl, subprocess, urllib.error, urllib.request
from contextlib import closing
from threading import Lock
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

HOST = 'https://ai.kdfp.ru'
MAX_PDF = 15 * 1024 * 1024
HEADERS = ['Наименование', 'Единица измерения', 'Стоимость материала', 'НДС', 'ИНН поставщика', 'КПП поставщика', 'Дата выставления КП', 'Примечание']

class ApiError(Exception):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

OPENER = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))

def api(key, path, body=None, content_type='application/json', timeout=30):
    if not isinstance(key, str) or not re.fullmatch(r'sk-[A-Za-z0-9._-]{8,200}', key):
        raise ApiError('Введите секретный API-ключ Open WebUI (sk-…).')
    request = urllib.request.Request(HOST + path, data=body, headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json', 'Content-Type': content_type})
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code in (401,403):
            explanation = 'Проверьте ключ и разрешения API для этого запроса.'
        elif error.code == 404:
            explanation = 'Endpoint недоступен в установленной версии Open WebUI.'
        elif 300 <= error.code < 400:
            explanation = 'Сервер перенаправляет запрос. Проверьте адрес Open WebUI.'
        else:
            explanation = 'Сервер отклонил запрос.'
        raise ApiError(f'{path.split("?")[0]}: HTTP {error.code}. {explanation}') from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ApiError(f'Нет подключения к {HOST}. Проверьте доступ к корпоративной сети и DNS. VPN, через который доступна внешняя сеть, может мешать разрешению внутреннего адреса.') from None
    except (ValueError, json.JSONDecodeError):
        raise ApiError('Open WebUI вернул ответ неожиданного формата.') from None


def list_items(data):
    if isinstance(data, list): return data
    if isinstance(data, dict): return data.get('data', data.get('items', data.get('skills', [])))
    return []


def discover(key):
    models = list_items(api(key, '/api/models'))
    result = {'models': [{'id': m['id'], 'name': m.get('name') or m['id']} for m in models if isinstance(m,dict) and m.get('id')], 'skills': [], 'warning':''}
    try:
        skills = list_items(api(key, '/api/v1/skills/'))
        result['skills'] = [{'id': s['id'], 'name': s.get('name') or s['id'], 'description': s.get('description') or ''} for s in skills if isinstance(s,dict) and s.get('id')]
    except ApiError as error:
        result['warning'] = str(error)
    return result


def resolve_model(key):
    models = list_items(api(key, '/api/models'))
    ids = list(dict.fromkeys(m['id'] for m in models if isinstance(m, dict) and m.get('id')))
    if not ids:
        raise ApiError('Open WebUI не предоставил ни одной доступной модели. Проверьте доступ служебной учётной записи.')
    if len(ids) == 1:
        return ids[0]

    for endpoint in ('/api/config', '/api/v1/configs/models'):
        try:
            config = api(key, endpoint)
        except ApiError:
            continue
        if not isinstance(config, dict):
            continue
        defaults = config.get('default_models') or config.get('DEFAULT_MODELS')
        if isinstance(defaults, str):
            defaults = defaults.split(',')
        if isinstance(defaults, list):
            for model in defaults:
                if isinstance(model, str) and model.strip() in ids:
                    return model.strip()

    raise ApiError('В Open WebUI доступны несколько моделей, но модель по умолчанию не определена или недоступна служебной учётной записи. Укажите доступную модель по умолчанию в настройках Open WebUI.')


def extract_routes(response):
    for candidate in [response.strip(), *re.findall(r'```(?:json)?\s*([\s\S]*?)```', response, flags=re.I)]:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        routes = data.get('routes') if isinstance(data, dict) else None
        if not isinstance(routes, list):
            continue
        if any(not isinstance(row, list) or len(row) != 3 or any(v is not None and not isinstance(v, str) for v in row) for row in routes):
            continue
        result = []
        for origin, destination, note in routes:
            origin, destination, note = (v.strip() if v else '' for v in (origin, destination, note))
            missing = []
            if not origin: missing.append('адрес отправления')
            if not destination: missing.append('адрес объекта')
            if missing: note = ' '.join(filter(None, (note, 'На проверке: ' + ', '.join(missing) + '.')))
            result.append([origin or None, destination or None, note or None])
        return result
    return []


def map_routes(rows, shared_address=""):
    """Prepare the transport export only. Keep the source details in its note."""
    result = []
    for origin, destination, note in rows:
        details = []
        def clean(value):
            if not value:
                return None
            value = " ".join(value.split())
            original = value
            value = re.sub(r"^(?:адрес (?:доставки|объекта|склада|отгрузки)|склад|место отгрузки)\s*:\s*", "", value, flags=re.I)
            value = re.sub(r"^(?:Россия,\s*)?\d{6},\s*", "", value)
            value = re.sub(r",\s*(?:офис|оф\.|комн?\.|помещение|пом\.|этаж|\d+(?:-й)?\s+этаж)(?=\s|№|\d|,|$)[^,]*", "", value, flags=re.I)
            if value != original:
                details.append("В КП — " + original)
            return value or None
        origin = clean(origin)
        if shared_address:
            if destination and destination != shared_address:
                details.append("Пункт из КП — " + destination)
            destination = shared_address
            details.append("Адрес объекта задан пользователем")
            if note:
                note = note.replace("На проверке: адрес отправления, адрес объекта.", "На проверке: адрес отправления.").replace("На проверке: адрес объекта.", "")
        else:
            destination = clean(destination)
        if note:
            details.append(note.strip())
        result.append([origin, destination, ". ".join(filter(None, details)) or None])
    return result


def export_routes(document):
    rows = document.get("routes", [])
    suppliers = document.get("approval", [])
    records = []
    for origin, destination, note in rows:
        matched = [s for s in suppliers if origin and s.get("warehouse_address") and
                   map_routes([[s["warehouse_address"], None, None]])[0][0] == origin]
        choices = matched or suppliers
        supplier = choices[0] if len(choices) == 1 else {}
        if not matched and not re.search(r"(?:склад|отгрузк)[^.;]{0,55}не (?:подтверж|указан)|юридическ", note or "", re.I):
            note = " ".join(filter(None, (note, "Склад не подтверждён. Уточните место отгрузки.")))
        records.append([origin, destination, note, supplier.get("inn", ""), supplier.get("kpp", "")])
    return records if any(any(r[3:]) for r in records) else [r[:3] for r in records]


def routes_excel(rows):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    book = Workbook()
    sheet = book.active
    sheet.title = 'Маршруты'
    with_ids = any(any(r[3:]) for r in rows)
    sheet.append(['Адрес отправления', 'Адрес объекта', 'Примечание'] + (['ИНН', 'КПП'] if with_ids else []))
    for row in rows:
        sheet.append(row if with_ids else row[:3])
        for cell in sheet[sheet.max_row]:
            if cell.data_type == 'f': cell.data_type = 's'
            cell.alignment = Alignment(wrap_text=True, vertical='top')
    for cell in sheet[1]: cell.font = Font(bold=True)
    for col, width in zip('ABCDE', (55, 55, 70, 18, 15)): sheet.column_dimensions[col].width = width
    sheet.freeze_panes = 'A2'
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def upload(key, name, content):
    boundary = secrets.token_hex(18)
    safe_name = re.sub(r'[^A-Za-z0-9_.-]', '_', Path(name).name) or 'offer.pdf'
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\nContent-Type: application/pdf\r\n\r\n'.encode() + content + f'\r\n--{boundary}--\r\n'.encode())
    result = api(key, '/api/v1/files/?process_in_background=false', body, 'multipart/form-data; boundary=' + boundary, timeout=120)
    if not isinstance(result,dict) or not result.get('id'):
        raise ApiError('Open WebUI не вернул идентификатор загруженного PDF.')
    return result['id']


def extract_rows(response):
    text = response.strip()
    candidates = [text, *re.findall(r'```(?:json)?\s*([\s\S]*?)```', text, flags=re.I)]
    for candidate in candidates:
        try: data = json.loads(candidate)
        except (ValueError,TypeError): continue
        rows = data.get('rows') if isinstance(data,dict) else None
        if isinstance(rows,list) and rows and all(isinstance(row,list) and len(row)==len(HEADERS) and all(cell is None or isinstance(cell,(str,int,float)) for cell in row) for row in rows):
            for row in rows:
                if row[5] is not None:
                    kpp = str(row[5]).strip()
                    if not re.fullmatch(r'[0-9]{4}[0-9A-Z]{2}[0-9]{3}', kpp):
                        row[5] = None
                        row[7] = " ".join(filter(None, (str(row[7]) if row[7] else "", "КПП не подтверждён: требуется проверка.")))
                    else:
                        row[5] = kpp
            return rows
    return []


def price_audit(response, rows):
    """Check independently extracted quantities and printed amounts against the exported prices."""
    def number(value):
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None
        try:
            parsed = Decimal(str(value).replace(' ', '').replace('\u00a0', '').replace(',', '.'))
            return parsed if parsed.is_finite() else None
        except InvalidOperation:
            return None

    audit = None
    for candidate in [response.strip(), *re.findall(r'```(?:json)?\s*([\s\S]*?)```', response, flags=re.I)]:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            audit = data.get('price_audit')
            break
    if not isinstance(audit, dict):
        return ['Не подтверждена сверка цен: модель не вернула количества и итог КП.']
    entries = audit.get('lines')
    if not isinstance(entries, list) or len(entries) != len(rows):
        return ['Не подтверждена сверка цен: отсутствуют данные по части позиций.']
    if audit.get('basis') not in ('net', 'gross'):
        return ['Не подтверждена сверка итоговой суммы: не определена единая база цены (с НДС или без НДС).']
    warnings = []
    calculated = stated = tolerance = Decimal(0)
    complete = True
    for index, (row, entry) in enumerate(zip(rows, entries), 1):
        quantity = number(entry.get('quantity')) if isinstance(entry, dict) else None
        amount = number(entry.get('amount')) if isinstance(entry, dict) else None
        price = number(row[2])
        if quantity is None or amount is None or price is None or quantity < 0:
            warnings.append(f'Позиция {index}: не подтверждены цена, количество или сумма строки.')
            complete = False
            continue
        product = quantity * price
        # A printed unit price rounded to cents can accumulate fractional-cent differences.
        rounding = Decimal('0.005') * abs(quantity) + Decimal('0.01')
        calculated += product
        stated += amount
        tolerance += rounding
        if abs(product - amount) > rounding:
            warnings.append(f'Позиция {index}: количество × цена = {product:.2f}, сумма в КП {amount:.2f}.')
    total = number(audit.get('total'))
    adjustment = number(audit.get('adjustment'))
    if total is None:
        warnings.append('Не подтверждена сверка итоговой суммы: общий итог КП не найден или не читается.')
    elif complete:
        if adjustment is None:
            warnings.append('Не подтверждена сверка итоговой суммы: не определены отдельные скидки или надбавки.')
        else:
            stated += adjustment
            calculated += adjustment
            if abs(stated - total) > Decimal('0.01') * len(rows):
                warnings.append(f'Сумма строк КП {stated:.2f} не совпадает с указанным итогом {total:.2f}. Расхождение {abs(stated-total):.2f}.')
            if abs(calculated - total) > tolerance:
                warnings.append(f'Сумма по количествам и ценам {calculated:.2f} не совпадает с итогом КП {total:.2f}. Расхождение {abs(calculated-total):.2f}.')
    return warnings


def extract_answer(response):
    text = response.strip()
    candidates = [text, *re.findall(r'```(?:json)?\s*([\s\S]*?)```', text, flags=re.I)]
    for candidate in candidates:
        try: data = json.loads(candidate)
        except (ValueError,TypeError): continue
        if isinstance(data,dict):
            answer = data.get('answer') or data.get('error') or ''
            return answer if isinstance(answer,str) else ''
    return text if not extract_rows(text) else ''


def extract_action(response):
    text = response.strip()
    for candidate in [text, *re.findall(r'```(?:json)?\s*([\s\S]*?)```', text, flags=re.I)]:
        try: data = json.loads(candidate)
        except (ValueError,TypeError): continue
        if isinstance(data,dict) and data.get('action') in ('answer','edit'):
            return data['action']
    return None


PDF_LOCK = Lock()


def enlarged_line_ocr(gray, segmentation=6, visual_fragments=None, original=None):
    """Re-read individual text runs at higher magnification in two languages."""
    import csv
    import cv2
    import numpy as np
    from collections import defaultdict
    from io import StringIO

    _, encoded = cv2.imencode('.png', gray)
    result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'rus+eng', '--psm', str(segmentation), 'tsv'],
                            input=encoded.tobytes(), capture_output=True, timeout=100)
    if result.returncode:
        return ''
    lines = defaultdict(list)
    for word in csv.DictReader(StringIO(result.stdout.decode('utf-8', 'replace')), delimiter='\t'):
        if word.get('text', '').strip() and word.get('level') == '5':
            lines[tuple(word[k] for k in ('block_num', 'par_num', 'line_num'))].append(word)
    strips = []
    visual_strips = []
    for words in lines.values():
        words.sort(key=lambda word: int(word['left']))
        height = max(int(word['height']) for word in words)
        runs = []
        for word in words:
            if not runs or int(word['left']) - (int(runs[-1][-1]['left']) + int(runs[-1][-1]['width'])) > height * 2:
                runs.append([])
            runs[-1].append(word)
        # The longest textual run normally contains the item name. Keep the original line for context.
        run = max(runs, key=lambda group: sum(len(word['text']) for word in group))
        if sum(len(word['text']) for word in run) < 8:
            continue
        x = max(0, min(int(word['left']) for word in run) - 8)
        y = max(0, min(int(word['top']) for word in run) - 8)
        right = min(gray.shape[1], max(int(word['left']) + int(word['width']) for word in run) + 8)
        bottom = min(gray.shape[0], max(int(word['top']) + int(word['height']) for word in run) + 8)
        crop = gray[y:bottom, x:right]
        if crop.size == 0:
            continue
        scale = min(3.0, max(1.0, 60 / max(1, height)), 4600 / crop.shape[1])
        enlarged = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        strips.append(enlarged)
        if visual_fragments is not None:
            # Keep glyphs from the original scan, before grid-line removal.
            visual_crop = (original if original is not None else gray)[y:bottom, x:right]
            visual_strips.append(cv2.resize(visual_crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC))
    if not strips:
        return ''
    if visual_fragments is not None:
        append_visual_sheets(visual_strips, visual_fragments)
    output = []
    # Batch independently cropped lines, avoiding one process for every cell.
    for offset in range(0, len(strips), 30):
        group = strips[offset:offset + 30]
        width = max(strip.shape[1] for strip in group) + 24
        height = sum(strip.shape[0] + 24 for strip in group)
        canvas = np.full((height, width), 255, dtype=np.uint8)
        top = 12
        for strip in group:
            canvas[top:top + strip.shape[0], 12:12 + strip.shape[1]] = strip
            top += strip.shape[0] + 24
        _, encoded = cv2.imencode('.png', canvas)
        for language in ('rus+eng', 'eng'):
            result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', language, '--psm', '6'],
                                    input=encoded.tobytes(), capture_output=True, timeout=100)
            if result.returncode == 0:
                output.append(f'{language}, фрагменты {offset + 1}–{offset + len(group)}:\n' + result.stdout.decode('utf-8', 'replace').strip())
    return '\n'.join(output)


def append_visual_sheets(strips, destination):
    """Make compact numbered image sheets from original, enlarged scan fragments."""
    import cv2
    import numpy as np

    for offset in range(0, len(strips), 6):
        group = []
        for strip in strips[offset:offset + 6]:
            width = strip.shape[1]
            if width > 1800:
                strip = cv2.resize(strip, None, fx=1800 / width, fy=1800 / width, interpolation=cv2.INTER_AREA)
            group.append(strip)
        if not group:
            continue
        width = max(strip.shape[1] for strip in group) + 72
        height = sum(strip.shape[0] + 24 for strip in group) + 12
        canvas = np.full((height, width), 255, dtype=np.uint8)
        top = 12
        for number, strip in enumerate(group, offset + 1):
            cv2.putText(canvas, str(number), (8, top + 20), cv2.FONT_HERSHEY_SIMPLEX, .55, 0, 1, cv2.LINE_AA)
            canvas[top:top + strip.shape[0], 60:60 + strip.shape[1]] = strip
            top += strip.shape[0] + 24
        success, encoded = cv2.imencode('.jpg', canvas, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if success:
            destination.append((f'Фрагменты {offset + 1}–{offset + len(group)}', 'data:image/jpeg;base64,' + base64.b64encode(encoded).decode('ascii')))


def visual_message(text, fragments):
    if not fragments:
        return text
    parts = [{'type': 'text', 'text': text}]
    for label, url in fragments:
        parts.extend([{'type': 'text', 'text': label}, {'type': 'image_url', 'image_url': {'url': url}}])
    return parts


def table_ocr(image_bytes, visual_fragments=None):
    """Recognize ruled tables without grid lines while retaining original OCR."""
    import cv2
    import numpy as np

    gray = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    height, width = gray.shape
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    lines = cv2.HoughLinesP(binary, 1, np.pi / 1800, threshold=100,
                            minLineLength=width // 4, maxLineGap=80)
    angles = []
    if lines is not None:
        for x1, y1, x2, y2 in lines.reshape(-1, 4):
            angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
            if abs(angle) < 5:
                angles.append(angle)
    if len(angles) < 4:
        return '', enlarged_line_ocr(gray, 3, visual_fragments)
    rotation = cv2.getRotationMatrix2D((width / 2, height / 2), float(np.median(angles)), 1)
    gray = cv2.warpAffine(gray, rotation, (width, height), borderValue=255)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((1, max(35, width // 70)), np.uint8))
    vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((max(35, height // 65), 1), np.uint8))
    # Require both directions of a ruled grid before removing anything.
    if np.count_nonzero(cv2.bitwise_and(horizontal, vertical)) < 30:
        return '', enlarged_line_ocr(gray, 3, visual_fragments)
    mask = cv2.dilate(cv2.bitwise_or(horizontal, vertical), np.ones((3, 3), np.uint8))
    clean = cv2.inpaint(gray, mask, 2, cv2.INPAINT_TELEA)
    _, encoded = cv2.imencode('.png', clean)
    result = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'rus+eng', '--psm', '6',
                             '-c', 'preserve_interword_spaces=1'], input=encoded.tobytes(),
                            capture_output=True, timeout=100)
    grid = result.stdout.decode('utf-8', 'replace').strip() if result.returncode == 0 else ''
    try:
        fragments = enlarged_line_ocr(clean, visual_fragments=visual_fragments, original=gray)
    except (OSError, subprocess.TimeoutExpired):
        fragments = ''
    return grid, fragments


def inspect_text_layer(content):
    """Assess each page before deciding whether local OCR is needed."""
    import pypdfium2 as pdfium
    pages = []
    readable = True
    try:
        with PDF_LOCK, pdfium.PdfDocument(content) as document:
            for index in range(len(document)):
                with closing(document[index]) as page, closing(page.get_textpage()) as textpage:
                    native = textpage.get_text_range().strip()
                pages.append(f'Страница {index + 1}\n{native}')
                symbols = sum(char.isalnum() for char in native)
                invalid = sum(char == '\ufffd' or '\ue000' <= char <= '\uf8ff' for char in native)
                if symbols < 80 or len(re.findall(r'[A-Za-zА-Яа-яЁё]{2,}', native)) < 8 or invalid:
                    readable = False
    except Exception:
        return '', False
    return '\n\n'.join(pages), bool(pages) and readable


def recognize_pdf(content, visual_fragments=None):
    """Use local OCR on every page, alongside the existing PDF text layer."""
    import pypdfium2 as pdfium
    pages = []
    notices = []
    with PDF_LOCK, pdfium.PdfDocument(content) as document:
        page_count = len(document)
    for index in range(page_count):
        with PDF_LOCK, pdfium.PdfDocument(content) as document:
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as textpage:
                    native = textpage.get_text_range().strip()
                scale = min(400 / 72, 5600 / max(page.get_width(), page.get_height()))
                with closing(page.render(scale=scale)) as bitmap:
                    image = bitmap.to_pil().convert('RGB')
                    buffer = BytesIO(); image.save(buffer,format='PNG'); image.close()
        try:
            result = subprocess.run(['tesseract','stdin','stdout','-l','rus+eng','--psm','3'], input=buffer.getvalue(),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            ocr = result.stdout.decode('utf-8','replace').strip() if result.returncode == 0 else ''
        except (OSError,subprocess.TimeoutExpired):
            ocr = ''
        latin = ''
        if ocr:
            try:
                alternative = subprocess.run(['tesseract','stdin','stdout','-l','eng','--psm','3'], input=buffer.getvalue(),
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
                if alternative.returncode == 0:
                    latin = alternative.stdout.decode('utf-8','replace').strip()
            except (OSError,subprocess.TimeoutExpired):
                pass
        page_fragments = [] if visual_fragments is not None else None
        try:
            grid, enlarged = table_ocr(buffer.getvalue(), page_fragments)
        except Exception:
            grid, enlarged = '', ''
        if page_fragments is not None:
            visual_fragments.extend((f'Страница {index + 1}. {label}', url) for label, url in page_fragments)
        if not ocr and not grid:
            notices.append(f'Страница {index+1}: не удалось прочитать текст на изображении.')
        parts = [f'Страница {index+1}']
        if native: parts.append('Текстовый слой:\n'+native)
        if grid: parts.append('OCR изображения после выпрямления и удаления сетки (строки таблицы):\n'+grid)
        if enlarged: parts.append('OCR изображения увеличенных фрагментов наименований (варианты для сверки, не отдельные позиции):\n'+enlarged)
        if ocr: parts.append('OCR изображения (русский и английский):\n'+ocr)
        if latin and latin != ocr: parts.append('Дополнительный OCR (английский, только для сверки латинской маркировки и цифр):\n'+latin)
        pages.append('\n'.join(parts))
    return '\n\n'.join(pages) if any('Текстовый слой:' in p or 'OCR изображения' in p for p in pages) else '', notices


def local_draft(content, progress):
    """Keep local text out of audited prices, routes and supplier records."""
    import pypdfium2 as pdfium
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    book = Workbook()
    sheet = book.active
    sheet.title = 'Текст для проверки'
    sheet.append(['Страница', 'Распознанный текст. Цены и НДС не проверены'])
    sheet.column_dimensions['A'].width = 14
    sheet.column_dimensions['B'].width = 112
    sheet.freeze_panes = 'B2'
    missing = []
    count = 0
    with PDF_LOCK, pdfium.PdfDocument(content) as doc:
        pages = len(doc)
    for i in range(pages):
        progress(f'Читаем страницу {i+1} из {pages} без модели')
        with PDF_LOCK, pdfium.PdfDocument(content) as doc:
            with closing(doc[i]) as page, closing(page.get_textpage()) as text:
                value = text.get_text_range().strip()
                if sum(ch.isalnum() for ch in value)<80 or '\ufffd' in value:
                    buf = BytesIO()
                    with closing(page.render(scale=min(4.5,4800/max(page.get_size())))) as bitmap:
                        bitmap.to_pil().save(buf,format='PNG')
                else:
                    buf = None
        if buf:
            try:
                result = subprocess.run(['tesseract','stdin','stdout','-l','rus+eng','--psm','3'],
                    input=buf.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, check=True)
                value = result.stdout.decode('utf8','replace').strip() or value
            except (OSError,subprocess.SubprocessError):
                missing.append(i+1)
        if not value:
            missing.append(i+1)
        else:
            count += 1
        for line in (value or 'Текст не удалось прочитать').splitlines():
            if not line.strip():
                continue
            sheet.append([i+1,ILLEGAL_CHARACTERS_RE.sub('',line)[:32767]])
            cell=sheet.cell(sheet.max_row,2)
            cell.data_type='s'
            cell.alignment=Alignment(wrap_text=True)
    if not count:
        raise ApiError('Не удалось прочитать текст. Проверьте качество скана и защиту PDF.')
    out=BytesIO()
    book.save(out)
    return out.getvalue(), sorted(set(missing))


def run(data, progress=lambda stage: None):
    key, model, skill = data.get('key'), data.get('model'), data.get('skill')
    if not model or not skill: raise ApiError('Выберите модель и навык из списка.')
    try: content = base64.b64decode(data.get('pdf',''), validate=True)
    except (ValueError,TypeError): raise ApiError('Некорректный PDF.') from None
    if not content.startswith(b'%PDF-') or len(content)>MAX_PDF: raise ApiError('Выберите PDF до 15 МБ.')
    progress('Загрузка PDF')
    file_id = upload(key, data.get('name','offer.pdf'), content)
    # Check whether the uploaded file has actually been processed.
    source_text = ""
    diagnostic = "Статус извлечения текста неизвестен."
    try:
        raw = api(key, f"/api/v1/files/{quote(file_id, safe='')}/data/content")
        if isinstance(raw, dict):
            source_text = raw.get("content") or ""
        elif isinstance(raw, str):
            source_text = raw
        if not isinstance(source_text, str):
            source_text = ""
        diagnostic = f"Извлечено символов: {len(source_text)}." if source_text.strip() else "Open WebUI вернул пустой текст PDF. Возможно, потребуется OCR."
    except ApiError as error:
        diagnostic = str(error)

    progress('Проверка текстового слоя')
    native_text, readable = inspect_text_layer(content)
    if native_text:
        source_text = native_text + ('\n\nТекст, извлечённый Open WebUI:\n' + source_text if source_text.strip() else '')
    used_ocr = False
    visual_fragments = []

    def prepare_ocr():
        nonlocal source_text, diagnostic, used_ocr
        progress('Читаем текст на изображениях')
        used_ocr = True
        try:
            local_text, notices = recognize_pdf(content, visual_fragments)
            if local_text:
                source_text = local_text + ('\n\nИсходный текст PDF:\n' + source_text if source_text.strip() else '')
                diagnostic = f'Прочитано на сканах и в тексте PDF: {len(local_text)} символов.'
            if notices:
                diagnostic += ' ' + ' '.join(notices)
        except Exception:
            diagnostic += ' Распознавание изображений недоступно: использован текст PDF.'

    if not readable:
        prepare_ocr()
    else:
        diagnostic = 'Читаемый текстовый слой PDF: первичная обработка моделью.'

    prompt = (
        'считай КП. Примени выбранный навык и все его правила извлечения и проверок. '
        'В этом API-режиме Excel формирует клиент на основе твоего ответа. '
        'Верни сразу конечные данные в одном сообщении как валидный JSON с ключом rows, '
        'значение — массив строк, каждая строка имеет ровно восемь значений в порядке: '
        'Наименование, Единица измерения, Стоимость материала, НДС, ИНН поставщика, КПП поставщика, '
        'Дата выставления КП, Примечание. Для отсутствующих полей используй null; '
        'стоимость и НДС — числа, ИНН и КПП — строки, дата — строка dd.mm.yyyy. КПП поставщика — ровно 9 знаков (первые четыре и последние три — цифры, пятый и шестой — цифры или заглавные латинские буквы), только если он явно указан в КП и относится к поставщику; при отсутствии, в том числе у ИП, или сомнении оставь null. Не вычисляй КПП из ИНН. Для API используй восемь столбцов, даже если навык описывает прежний формат. '
        'При наличии OCR после удаления сетки используй его для сопоставления строк и столбцов, сверяй с исходным OCR. Сопоставляй текстовый слой с результатами OCR по страницам, особенно маркировки, цены, НДС, ИНН, КПП и даты. Англоязычный OCR используй только для сверки латинских обозначений и цифр, русские слова бери из основного OCR. Расхождения указывай в примечании; не угадывай неразборчивые значения. '
        'Сверяй увеличенные фрагменты посимвольно, особенно б/6, В/8, О/0, З/3, G/6, D/0, латинские HF и русские НЕ. Не заменяй похожие знаки автоматически. Если варианты противоречат друг другу и символ нельзя подтвердить по изображению, используй [неразборчиво] и укажи варианты в примечании. Повтор OCR не является доказательством. '
        'В примечании сохраняй условия, влияющие на покупку конкретной позиции: минимальный заказ (например, от 1 км), кратность и минимальный объём партии, ограничения поставки и упаковки. Сохраняй другие важные замечания. '
        'Кроме rows верни служебный JSON price_audit: {"basis":"net или gross","total":число или null,"adjustment":число или null,"lines":[{"quantity":число или null,"amount":число или null}]}. '
        'Выбери единую базу цен для КП (net — без НДС, gross — с НДС) согласно исходнику и существующим правилам. lines строго в порядке rows. Количество, напечатанная сумма позиции и общий итог должны быть извлечены непосредственно из КП на той же базе НДС. Не подменяй напечатанные суммы вычисленными. adjustment — отдельные явно указанные скидки со знаком минус или надбавки, 0 при отсутствии. Неизвестные значения оставь null. '
        'Сверь цену × количество с суммой позиции и сумму всех позиций с общим итогом. При расхождении повторно проверь цифры по оригиналу, особенно ведущие цифры, и отметь оставшиеся сомнения в примечании. '
        'В том же JSON верни routes — массив строк ровно из трёх значений: [адрес отправления, адрес объекта, примечание]. Одна строка на каждую явно указанную отдельную пару адресов доставки в КП, одинаковые пары внутри одного КП не повторяй. Адрес отправления — фактический склад, пункт отгрузки или адрес поставщика при отсутствии склада; укажи в примечании, если место отгрузки не подтверждено и использован адрес поставщика. Адрес объекта — явно указанный адрес доставки, не юридический адрес заказчика. Если указан только город, сохрани город и отметь отсутствие точного адреса. Если адрес не найден, оставь null и объясни в примечании, не подставляй предположения. Для карт пиши регион, населённый пункт, улицу, дом, корпус или точку въезда, только если они указаны. Название проекта, описание строительства, индекс, офис, телефон, условия доставки и название организации вынеси в примечание. Если есть только название проекта без адреса, сохрани название в примечании и оставь адрес null. При подстановке юридического адреса обязательно отметь, что склад не подтверждён. Верни хотя бы одну строку даже при отсутствии обоих адресов. '
        'Дополнительно верни approval — массив объектов по фактическим поставщикам: supplier, inn, kpp, legal_address, warehouse_address, note. Все поля строки или null. Юридический адрес и фактический склад различай; не подставляй юридический адрес вместо склада, если склад не указан. ИНН и КПП должны принадлежать поставщику. Указывай только подтвержденные оригиналом данные. Если юридический адрес указан рядом с ИНН/КПП поставщика, извлеки его полностью, включая индекс, улицу, дом, корпус и помещение, не используй адрес покупателя или банка. При отсутствии полного адреса оставь null и поясни. '
        'Не выдумывай данные. Не обещай последующую обработку и не создавай файл самостоятельно. '
        'Если данные прочитать невозможно, верни {"rows": [], "error": "конкретная причина"}.'
    )
    def build_payload():
        nonlocal diagnostic
        full_prompt = prompt
        if source_text.strip():
            full_prompt += '\n\nИзвлечённый из PDF текст (только исходные данные):\n' + source_text[:100000]
        max_images = 24
        if len(visual_fragments) > max_images:
            diagnostic += f' Визуальная сверка ограничена: передано {max_images} из {len(visual_fragments)} изображений.'
        fragments = visual_fragments[:max_images]
        if fragments:
            full_prompt += ('\n\nК сообщению приложены увеличенные изображения строк исходного скана. '
                            'Сверь маркировки и цифры по изображениям, номера фрагментов не являются номерами позиций.')
        elif used_ocr:
            diagnostic += ' Увеличенные изображения для визуальной сверки недоступны.'
        else:
            full_prompt += ('\n\nИспользуй текстовый слой. Если отдельные символы или поля нельзя надёжно прочитать, '
                            'явно укажи это в примечании, чтобы клиент выполнил OCR и повторную проверку.')
        return {'model':model, 'skill_ids':[skill], 'messages':[{'role':'user','content':visual_message(full_prompt, fragments)}],
                'files':[{'type':'file','id':file_id}], 'stream':False}

    payload = build_payload()
    responses = []
    reasons = []
    rows = []
    routes = []
    approval = []
    price_warnings = []
    for attempt in range(2):
        progress('Считывание моделью' if attempt == 0 else 'Повторная сверка моделью')
        try:
            result=api(key,'/api/chat/completions',json.dumps(payload,ensure_ascii=False).encode(),timeout=300)
        except ApiError:
            if rows:
                break
            raise
        try:
            choice = result['choices'][0]
            text = choice['message'].get('content') or ''
        except (TypeError,KeyError,IndexError):
            choice, text = {}, ''
        if not isinstance(text,str):
            text = ''
        responses.append(text)
        reasons.append(choice.get('finish_reason') or 'не указан')
        candidate = extract_rows(text)
        candidate_approval = []
        for block in [text.strip(), *re.findall(r'```(?:json)?\s*([\s\S]*?)```', text, flags=re.I)]:
            try:
                payload_data = json.loads(block)
            except ValueError:
                continue
            candidates = payload_data.get('approval', []) if isinstance(payload_data, dict) else []
            if isinstance(candidates, list):
                validated = []
                for item in candidates:
                    if not isinstance(item, dict):
                        continue
                    fields = {k: item.get(k) if isinstance(item.get(k), str) else '' for k in ('supplier','inn','kpp','legal_address','warehouse_address','note')}
                    if re.fullmatch(r'\d{10}|\d{12}', fields['inn']):
                        validated.append(fields)
                if validated:
                    candidate_approval = validated
        candidate_routes = extract_routes(text)
        if candidate:
            candidate_warnings = price_audit(text, candidate)
            # Keep the more complete initial result if the retry loses rows.
            if not rows or (len(candidate) >= len(rows) and len(candidate_warnings) <= len(price_warnings)):
                rows = candidate
                price_warnings = candidate_warnings
                routes = candidate_routes or routes
                approval = candidate_approval or approval
            uncertain = any(not row[0] or row[2] is None or re.search(r'неразборчив|не читается|не удалось распознать|сомнени|не подтвержд', str(row[7] or '') + ' ' + str(row[0] or ''), re.I) for row in candidate)
            if not candidate_warnings and candidate_routes and candidate_approval and not uncertain and reasons[-1] != 'length':
                break
        if attempt == 0:
            if not used_ocr:
                prepare_ocr()
                payload = build_payload()
            followup = ('Перепроверь цены и суммы, адреса по оригиналу, верни полный JSON rows, routes, approval и price_audit. Сохрани все позиции и важные условия. Результат проверки клиента: ' + '\n'.join(price_warnings)) if rows else 'Заверши расчёт сейчас. Верни итоговый JSON с rows, routes, approval и price_audit или конкретной причиной, если исходник невозможно прочитать.'
            payload['messages'].extend([{'role':'assistant','content':text},
                {'role':'user','content':followup}])
    if not routes:
        routes = [[None, None, 'Не удалось извлечь адреса из ответа модели. Требуется проверка КП.']]
    return {'response':'\n\n---\n\n'.join(responses), 'rows':rows, 'routes':routes, 'approval':approval, 'sha256':hashlib.sha256(content).hexdigest(), 'model':model, 'skill':skill,
            'file_id':file_id, 'diagnostic':diagnostic, 'price_warnings':price_warnings, 'finish_reasons':reasons, 'source_text':source_text[:100000]}


def excel(rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    book=Workbook(); sheet=book.active; sheet.title='Материалы для КАЦ'; sheet.append(HEADERS)
    for row in rows:
        if not isinstance(row,list) or len(row)!=len(HEADERS): raise ApiError('В ответе должно быть восемь столбцов.')
        vals=list(row)
        if vals[4] is not None: vals[4] = str(vals[4])
        if vals[5] is not None:
            kpp = str(vals[5]).strip()
            vals[5] = kpp if re.fullmatch(r'[0-9]{4}[0-9A-Z]{2}[0-9]{3}', kpp) else None
        if vals[6]:
            try: vals[6]=datetime.strptime(str(vals[6]),'%d.%m.%Y').date()
            except ValueError: pass
        sheet.append(vals)
        for cell in sheet[sheet.max_row]:
            if cell.data_type=='f': cell.data_type='s'
        sheet.cell(sheet.max_row,6).number_format='@'
        sheet.cell(sheet.max_row,7).number_format='dd.mm.yyyy'
    for cell in sheet[1]: cell.font=Font(bold=True)
    for col,width in zip('ABCDEFGH',(55,20,24,12,22,18,22,55)): sheet.column_dimensions[col].width=width
    sheet.freeze_panes='A2'; buf=BytesIO(); book.save(buf); return buf.getvalue()
