import base64
import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from io import BytesIO
from threading import Event, Lock
from urllib.parse import quote, urlsplit
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import openwebui as ow

ROOT = Path(__file__).parent
SERVER_KEY = os.getenv('OPENWEBUI_API_KEY', '')
SKILL = os.getenv('OPENWEBUI_SKILL', '-2')
MAX_FILES = 100
FILE_WORKERS = max(1, min(4, int(os.getenv('KP_FILE_WORKERS', '4'))))
MAX_TOTAL = 100 * 1024 * 1024
JOBS = {}
LOCK = Lock()
MAX_JOBS = 4
POOL = ThreadPoolExecutor(max_workers=MAX_JOBS, thread_name_prefix='kp')
FILE_POOL = ThreadPoolExecutor(max_workers=FILE_WORKERS, thread_name_prefix='kp-file')
FILE_BATCHES = {}
APPROVAL_ROOT = Path(os.getenv('KP_APPROVAL_DIR','/approval-data'))


def owner_dir(owner):
    return APPROVAL_ROOT / hashlib.sha256(owner.encode()).hexdigest()


def save_approval(job, files):
    directory=owner_dir(job['owner']) / job['id']
    records=[]
    directory.mkdir(parents=True,exist_ok=True)
    for index,(doc,file) in enumerate(zip(job['documents'],files)):
        if not doc.get('sha256'):
            continue
        data=base64.b64decode(file['pdf'])
        if hashlib.sha256(data).hexdigest()!=doc['sha256']:
            continue
        (directory/f'{index}.pdf').write_bytes(data)
        records.append({'filename':doc['name'],'sha256':doc['sha256'],'suppliers':doc.get('approval',[]),'index':index})
    if records:
        meta={'schema':1,'id':job['id'],'created':time.time(),'documents':records}
        temp=directory/'manifest.tmp'
        temp.write_text(json.dumps(meta,ensure_ascii=False),encoding='utf-8')
        temp.replace(directory/'manifest.json')


def approval_package(owner, identifier):
    if not re.fullmatch(r'[0-9a-f]{32}',identifier):
        return None
    directory=owner_dir(owner)/identifier
    try:
        return json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):
        return None


def approval_packages(owner):
    result=[]
    for path in owner_dir(owner).glob('*/manifest.json'):
        package=approval_package(owner,path.parent.name)
        if package:
            result.append({'id':package['id'],'created':package['created'],'count':len(package['documents']),
                           'name':package['documents'][0]['filename']})
    return sorted(result,key=lambda p:p['created'],reverse=True)



def key_for(data):
    if SERVER_KEY:
        return SERVER_KEY
    raise ow.ApiError('Для обработки требуется ключ Open WebUI. Обратитесь к администратору.')


class ProcessingStopped(Exception):
    pass


def reserve(owner, data, files):
    shared = data.get('route_destination', '')
    if not isinstance(shared, str) or len(shared) > 400 or not shared.isprintable():
        raise ow.ApiError('Проверьте адрес объекта — одна строка до 400 символов.')
    key = SERVER_KEY
    seen = {}
    warnings = []
    for file in files:
        digest = hashlib.sha256(base64.b64decode(file['pdf'],validate=True)).digest()
        if digest in seen:
            warnings.append(f"Одинаковые PDF «{seen[digest]}» и «{file['name']}». При сверке итогов учитывайте повтор.")
        else:
            seen[digest] = file['name']
    with LOCK:
        now = time.monotonic()
        for identifier, job in list(JOBS.items()):
            if not job['busy'] and now - job['updated'] > 3600:
                del JOBS[identifier]
        if any(job['busy'] and job['owner'] == owner for job in JOBS.values()):
            raise ow.ApiError('У вас уже выполняется обработка КП.')
        if sum(job['busy'] for job in JOBS.values()) >= MAX_JOBS:
            raise ow.ApiError('Очередь обработки КП заполнена. Повторите позже.')
        identifier = uuid4().hex
        job = {'route_destination':shared.strip(),'id':identifier,'owner':owner,'model':'','skill':SKILL,'busy':True,'stage':'Ожидание обработки','done':0,'total':len(files),
               'stop_requested':False,'operation':'files','started_at':time.time(),'pending_message':'',
               'rows':[],'sources':[],'warnings':warnings,'history':[],'raw':'','error':'','revision':0,'updated':now,
               'drafts':{},'documents':[{'name':file['name'],'state':'pending','stage':'В очереди','rows':[],'routes':[]} for file in files]}
        JOBS[identifier] = job
        POOL.submit(process, job, key, files)
    return identifier


def process_file(job, key, index, file):
    document = job['documents'][index]
    def progress(stage):
        with LOCK:
            if job['stop_requested']:
                raise ProcessingStopped()
            document['state'] = 'processing'
            document['stage'] = stage
    try:
        progress('Подготовка')
        try:
            if not job['model']:
                raise ow.ApiError('Модель недоступна')
            result = ow.run({'key':key,'model':job['model'],'skill':job['skill'],**file}, progress)
        except (ow.ApiError, TimeoutError, ConnectionError):
            draft, missing = ow.local_draft(base64.b64decode(file['pdf'],validate=True),progress)
            progress('Сохраняем текст')
            with LOCK:
                job['drafts'][index] = draft
                document.update(state='complete',stage='Текст для проверки',draft=True)
                warning = 'Модель не обработала КП. В отдельном Excel доступен текст без проверки цен и НДС. В сводную таблицу он не включён.'
                if missing:
                    warning += ' Проверьте страницы ' + ', '.join(map(str,missing))
                job['warnings'].append(f"{file['name']}: {warning}")
            return None
    except ProcessingStopped:
        with LOCK:
            document['state'] = 'cancelled'
            document['stage'] = 'Остановлено'
        return None
    except Exception as error:
        with LOCK:
            document['state'] = 'failed'
            document['stage'] = 'Не обработан'
            detail = str(error) if isinstance(error, ow.ApiError) else 'Ошибка обработки КП.'
            job['warnings'].append(f"{file['name']}: {detail}")
        return None
    with LOCK:
        document['rows'] = result['rows']
        document['routes'] = ow.map_routes(result.get('routes', []), job.get('route_destination', ''))
        document['approval'] = result.get('approval', [])
        document['routes'] = ow.export_routes(document)
        document['sha256'] = result.get('sha256', '')
        document['state'] = 'complete' if result['rows'] else 'failed'
        document['stage'] = 'Готово' if result['rows'] else 'Нет результата'
        job['rows'] = [row for doc in job['documents'] for row in doc['rows']]
        job['warnings'].extend(f"{file['name']}: {warning}" for warning in result.get('price_warnings', []))
        if not result['rows']:
            job['warnings'].append(f"{file['name']}: результат не распознан. {result['diagnostic']}")
        elif any(marker in result['diagnostic'] for marker in ('не удалось прочитать текст на изображении', 'Распознавание изображений недоступно', 'Увеличенные изображения', 'Визуальная сверка ограничена')):
            job['warnings'].append(f"{file['name']}: {result['diagnostic']}")
        elif not result['source_text'].strip():
            job['warnings'].append(f"{file['name']}: текст PDF не подтверждён сервером. Сверьте строки с оригиналом.")
    return result


def dispatch_files():
    """Assign free slots to the batch with the fewest running files. LOCK is held."""
    while sum(batch['running'] for batch in FILE_BATCHES.values()) < FILE_WORKERS:
        ready = [batch for batch in FILE_BATCHES.values()
                 if not batch['job']['stop_requested'] and batch['next'] < len(batch['files'])]
        if not ready:
            break
        batch = min(ready, key=lambda item: item['running'])
        identifier = batch['job']['id']
        # Rotate ties so even when there are more users than slots, everyone gets a turn.
        FILE_BATCHES[identifier] = FILE_BATCHES.pop(identifier)
        index = batch['next']
        batch['next'] += 1
        batch['running'] += 1
        FILE_POOL.submit(run_scheduled_file, batch, index)
    for batch in FILE_BATCHES.values():
        if not batch['running'] and (batch['job']['stop_requested'] or batch['next'] == len(batch['files'])):
            batch['finished'].set()


def run_scheduled_file(batch, index):
    job = batch['job']
    file = batch['files'][index]
    try:
        batch['results'][index] = process_file(job, batch['key'], index, file)
    except Exception:
        with LOCK:
            job['documents'][index]['state'] = 'failed'
            job['documents'][index]['stage'] = 'Не обработан'
            job['warnings'].append(f"{file['name']}: ошибка обработки КП.")
    finally:
        with LOCK:
            if job['documents'][index]['state'] != 'cancelled':
                job['done'] += 1
            batch['running'] -= 1
            dispatch_files()


def process(job,key,files):
    try:
        with LOCK:
            if job['stop_requested']:
                return
            job['stage'] = 'Подключение к модели'
        try:
            model = ow.resolve_model(key) if key else ''
        except (ow.ApiError, TimeoutError, ConnectionError):
            model = ''
        with LOCK: job['model'] = model
        with LOCK:
            if job['stop_requested']:
                return
            job['stage'] = 'Обработка КП'
        batch = {'job':job, 'key':key, 'files':files, 'next':0, 'running':0,
                 'results':[None] * len(files), 'finished':Event()}
        with LOCK:
            FILE_BATCHES[job['id']] = batch
            dispatch_files()
        batch['finished'].wait()
        with LOCK:
            FILE_BATCHES.pop(job['id'], None)
        results = batch['results']
        with LOCK:
            for file, result in zip(files, results):
                if result is not None:
                    job['sources'].append({'name':file['name'],'file_id':result['file_id'],'text':result['source_text']})
                    job['raw'] = (job['raw'] + '\n' + file['name'] + '\n' + result['response'])[-150000:]
    except Exception as error:
        with LOCK: job['error'] = str(error) if isinstance(error, ow.ApiError) else 'Произошла ошибка обработки. Сохранены успешно полученные строки.'
    finally:
        with LOCK:
            job['busy']=False; job['stage']='Обработка остановлена' if job['stop_requested'] else 'Обработка завершена'; job['updated']=time.monotonic()
            for document in job['documents']:
                if document['state'] in ('pending', 'processing'):
                    document['state'] = 'cancelled' if job['stop_requested'] else 'failed'
                    document['stage'] = 'Остановлено' if job['stop_requested'] else 'Не обработан'
            if job['rows']: job['revision']=1
            try:
                save_approval(job,files)
            except OSError:
                job['warnings'].append('Не удалось сохранить комплект для согласования. Повторите обработку после восстановления хранилища.')



def improve(job,key,message,mode='auto'):
    try:
        model = ow.resolve_model(key)
        with LOCK:
            job['model'] = model
            job['stage'] = 'Ответ на вопрос' if mode == 'ask' else 'Уточнение результата'
            previous=list(job['rows']); sources=list(job['sources']); history=list(job['history'])
        context = '\n\n'.join(f"{s['name']}\n{s['text']}" for s in sources)
        context_prompt = ('Используй выбранный навык считывания КП, исходные документы и текущую таблицу. '
                          'Не выдумывай значения и явно указывай, если данных недостаточно. Формат столбцов: Наименование, Единица измерения, Стоимость материала, НДС, ИНН поставщика, КПП поставщика, Дата выставления КП, Примечание. КПП — строка из 9 знаков (4 цифры, 2 цифры или заглавные латинские буквы, 3 цифры), только по реквизитам поставщика в КП, иначе null. В API сохраняй восемь столбцов. \n'
                          'Текущая таблица:\n' + json.dumps(previous,ensure_ascii=False) +
                          '\nИстория разговора:\n' + json.dumps(history,ensure_ascii=False) +
                          '\nЗапрос пользователя: ' + message + '\nИсходные данные PDF:\n' + context[:150000])
        if mode == 'auto':
            instruction = ('Определи намерение пользователя. Вопрос, объяснение, проверка основания или запрос информации — action: answer, таблицу не изменяй. '
                           'Явная просьба исправить, добавить, удалить или пересчитать данные — action: edit. '
                           'Верни JSON {"action":"answer","answer":"ответ с основанием из КП"} или '
                           '{"action":"edit","answer":"что исправлено","rows":[[8 значений]]}. При сомнении выбери answer и задай уточняющий вопрос.')
        elif mode == 'ask':
            instruction = ('Ответь на вопрос пользователя обычным понятным текстом. '
                           'Приведи основание из исходного КП: конкретную запись цены, НДС, даты или примечание. '
                           'Таблица остаётся без изменений. Не создавай Excel и не возвращай массив строк.')
        else:
            instruction = ('Исправь предыдущую таблицу согласно уточнению пользователя. Сохрани остальные позиции и восемь столбцов в исходном порядке. '
                           'Верни JSON {"rows": [[8 значений]], "answer": "кратко что изменено"}. '
                           'Файл Excel сформирует клиент. При невозможности уточнения объясни причину в поле answer.')
        payload={'model':job['model'],'skill_ids':[job['skill']],'files':[{'type':'file','id':s['file_id']} for s in sources],
                 'messages':[{'role':'user','content':instruction+'\n\n'+context_prompt}], 'stream':False}
        rows = []
        answer = ''
        text = ''
        action = mode
        for attempt in range(2):
            response=ow.api(key,'/api/chat/completions',json.dumps(payload,ensure_ascii=False).encode(),timeout=300)
            text=response['choices'][0]['message'].get('content') or ''
            rows=ow.extract_rows(text)
            answer=ow.extract_answer(text)
            if mode == 'auto':
                action = ow.extract_action(text)
                if action == 'answer' and answer:
                    rows = []
                    break
                if action == 'edit' and rows:
                    break
                if action is None and answer and not rows:
                    action = 'answer'
                    break
            if mode == 'ask' and not rows and answer:
                break
            if mode == 'edit' and rows:
                break
            if attempt==0:
                followup = ('Верни JSON с action, answer и rows только для явной правки.' if mode == 'auto' else 'Ответь только на вопрос обычным текстом, с основанием из КП. Не выводи таблицу.' if mode == 'ask' else
                            'Верни полную исправленную таблицу в JSON с полями rows и answer, без сообщения о ходе работы.')
                payload['messages'].extend([{'role':'assistant','content':text},{'role':'user','content':followup}])
        with LOCK:
            changed = action == 'edit' and bool(rows) and rows != previous
            if changed:
                job['rows']=rows; job['revision']+=1
            if action is None:
                answer = answer or 'Не удалось определить намерение запроса. Уточните, что нужно сделать.'
            elif action == 'ask' and rows:
                answer = 'Модель вернула таблицу вместо объяснения. Задайте вопрос повторно.'
            elif action == 'edit' and not rows:
                answer = answer or 'Модель не вернула обновлённую таблицу. Предыдущий Excel сохранён.'
            elif changed and not answer:
                answer = 'Таблица обновлена по вашему уточнению.'
            elif not changed and not answer:
                answer = 'Изменений в таблице нет.'
            job['history'].append({'request':message,'answer':answer,'mode':action or mode,'changed':changed,'revision':job['revision']})
    except ow.ApiError as error:
        with LOCK: job['error']=str(error)
    except Exception:
        with LOCK: job['error']='Не удалось получить ответ модели. Предыдущий Excel сохранён.'
    finally:
        with LOCK: job['busy']=False; job['stage']='Ответ получен'; job['updated']=time.monotonic()


def validate_files(data):
    files=data.get('files')
    if not isinstance(files,list) or not 1<=len(files)<=MAX_FILES: raise ow.ApiError('Выберите от 1 до 100 PDF.')
    total=0
    for file in files:
        if not isinstance(file,dict) or not isinstance(file.get('name'),str) or not file['name'].lower().endswith('.pdf'): raise ow.ApiError('Допустимы только PDF.')
        if len(file['name'])>500: raise ow.ApiError('Слишком длинное имя файла.')
        try: content=base64.b64decode(file.get('pdf',''),validate=True)
        except (ValueError,TypeError): raise ow.ApiError('Не удалось прочитать PDF.') from None
        if not content.startswith(b'%PDF-') or len(content)>ow.MAX_PDF: raise ow.ApiError(f"{file['name']}: PDF до 15 МБ.")
        total+=len(content)
    if total>MAX_TOTAL: raise ow.ApiError('Суммарный размер PDF не должен превышать 100 МБ.')
    return files


def document_filename(document, index=None):
    stem = Path(document['name'].replace('\\', '/')).stem
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', stem).strip(' .')[:120] or 'КП'
    return f'{index + 1:02d} — {stem}.xlsx' if index is not None else f'{stem} — материалы.xlsx'


def document_archive(documents,drafts=None):
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED) as archive:
        for index, document in enumerate(documents):
            if index in (drafts or {}):
                archive.writestr(Path(document_filename(document,index)).stem+' — текст для проверки.xlsx',drafts[index])
            if document['rows']:
                archive.writestr(document_filename(document, index), ow.excel(document['rows']))
            if document.get('routes'):
                name = Path(document_filename(document, index)).stem
                archive.writestr(f'{name} — адреса.xlsx', ow.routes_excel(document['routes']))
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status,data,mime='application/json',filename=None):
        if not isinstance(data,bytes): data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status); self.send_header('Content-Type',mime); self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff')
        if filename:
            fallback = re.sub(r'[^A-Za-z0-9._-]', '_', filename)
            self.send_header('Content-Disposition', f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename, safe="")}')
        self.end_headers(); self.wfile.write(data)
    def owner(self): return self.headers.get('X-Auth-User','')
    def get_job(self,identifier):
        job=JOBS.get(identifier)
        if not job or job['owner']!=self.owner(): return None
        return job
    def public_job(self, job):
        return json.loads(json.dumps({k:v for k,v in job.items() if k not in ('owner','sources','raw','updated','drafts')},ensure_ascii=False))
    def do_GET(self):
        path=urlsplit(self.path).path
        if path=='/kp/api/health': return self.reply(200,{'status':'ok'})
        if not self.owner(): return self.reply(401,{'error':'Требуется авторизация.'})
        if path=='/kp/api/config': return self.reply(200,{'configured':bool(SERVER_KEY),'file_workers':FILE_WORKERS,'max_jobs':MAX_JOBS})
        if path=='/kp/api/jobs/current':
            with LOCK:
                jobs = [j for j in JOBS.values() if j['owner'] == self.owner() and (j['busy'] or time.monotonic() - j['updated'] <= 3600)]
                job = max(jobs, key=lambda j: (j['busy'], j['started_at']), default=None)
                data = self.public_job(job) if job else None
            return self.reply(200, {'job':data})
        if path=='/kp/api/sample': return self.reply(200,(ROOT/'sample.pdf').read_bytes(),'application/pdf','sample.pdf')
        if path=='/kp/api/approval-packages':
            return self.reply(200,{'packages':approval_packages(self.owner())})
        if path.startswith('/kp/api/approval-packages/'):
            parts=path.strip('/').split('/')
            package=approval_package(self.owner(),parts[3]) if len(parts)>=4 else None
            if not package:
                return self.reply(404,{'error':'Комплект КП недоступен.'})
            if len(parts)==4:
                return self.reply(200,package)
            if len(parts)==6 and parts[4]=='pdf' and parts[5].isdigit():
                index=int(parts[5])
                doc=next((d for d in package['documents'] if d['index']==index),None)
                if doc:
                    file=owner_dir(self.owner())/package['id']/f'{index}.pdf'
                    if file.exists():
                        return self.reply(200,file.read_bytes(),'application/pdf',doc['filename'])
            return self.reply(404,{'error':'Файл недоступен.'})
        parts=path.strip('/').split('/')
        if len(parts) in (4,5,6) and parts[:3]==['kp','api','jobs']:
            with LOCK:
                job=self.get_job(parts[3])
                if job:
                    data=self.public_job(job)
                    drafts=dict(job.get('drafts',{}))
            if not job: return self.reply(404,{'error':'Задание недоступно.'})
            if len(parts)==6 and parts[4]=='draft' and parts[5].isdigit() and int(parts[5]) in drafts:
                index=int(parts[5])
                name=Path(document_filename(data['documents'][index],index)).stem+' — текст для проверки.xlsx'
                return self.reply(200,drafts[index],'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',name)
            if len(parts)==5 and parts[4]=='xlsx':
                if not data['rows'] or not data['revision']: return self.reply(409,{'error':'Общая таблица ещё не готова. Можно скачать обработанные КП по отдельности.'})
                name = document_filename(data['documents'][0]) if data['total']==1 else 'КП — сводная таблица.xlsx'
                if data['revision'] > 1: name = f'{Path(name).stem} — версия {data["revision"]}.xlsx'
                return self.reply(200,ow.excel(data['rows']),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',name)
            if len(parts)==5 and parts[4]=='archive':
                if not drafts and not any(d['rows'] for d in data['documents']): return self.reply(409,{'error':'Нет готовых КП.'})
                return self.reply(200,document_archive(data['documents'],drafts),'application/zip','КП — отдельные таблицы.zip')
            if len(parts)==5 and parts[4]=='approval':
                records = [{'filename': d['name'], 'sha256': d.get('sha256',''), 'suppliers': d.get('approval',[])} for d in data['documents'] if d.get('sha256')]
                return self.reply(200,json.dumps({'schema':1,'documents':records},ensure_ascii=False).encode(),'application/json','КП — поставщики.json')
            if len(parts)==5 and parts[4]=='routes':
                if data['busy']: return self.reply(409,{'error':'Дождитесь завершения обработки КП.'})
                routes = [row for document in data['documents'] for row in document.get('routes', [])]
                if not routes: return self.reply(409,{'error':'Адреса ещё не готовы.'})
                return self.reply(200,ow.routes_excel(routes),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','КП — адреса для транспортных схем.xlsx')
            if len(parts)==6 and parts[4]=='documents' and parts[5].isdigit():
                index = int(parts[5])
                if not 0 <= index < len(data['documents']): return self.reply(404,{'error':'КП не найдено.'})
                document = data['documents'][index]
                if not document['rows']: return self.reply(409,{'error':'Результат КП ещё не готов.'})
                return self.reply(200,ow.excel(document['rows']),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',document_filename(document))
            if len(parts)==4: return self.reply(200,data)
        return self.reply(404,{'error':'Не найдено.'})
    def do_POST(self):
        if not self.owner(): return self.reply(401,{'error':'Требуется авторизация.'})
        if self.headers.get('Sec-Fetch-Site') not in (None,'same-origin','none') or self.headers.get('Content-Type','').split(';')[0]!='application/json': return self.reply(403,{'error':'Недопустимый запрос.'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<150*1024*1024: raise ow.ApiError('Размер запроса превышен.')
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict): raise ow.ApiError('Некорректный запрос.')
            if self.path=='/kp/api/discover': return self.reply(200,ow.discover(key_for(data)))
            if self.path=='/kp/api/jobs': return self.reply(202,{'id':reserve(self.owner(),data,validate_files(data))})
            parts=self.path.strip('/').split('/')
            if len(parts)==5 and parts[:3]==['kp','api','jobs'] and parts[4]=='stop':
                with LOCK:
                    job=self.get_job(parts[3])
                    if not job: return self.reply(404,{'error':'Задание недоступно.'})
                    if job['busy'] and job['operation']=='files':
                        job['stop_requested']=True
                        job['stage']='Остановка обработки'
                        dispatch_files()
                    result=self.public_job(job)
                return self.reply(200,result)
            if len(parts)==5 and parts[:3]==['kp','api','jobs'] and parts[4]=='refine':
                key=key_for(data); message=data.get('message','').strip(); mode=data.get('mode','auto')
                if mode not in ('auto','ask','edit'): raise ow.ApiError('Неизвестный режим уточнения.')
                if not message or len(message)>3000: raise ow.ApiError('Введите уточнение до 3000 символов.')
                with LOCK:
                    job=self.get_job(parts[3])
                    if not job: return self.reply(404,{'error':'Задание недоступно.'})
                    if job['busy'] or not job['rows']: raise ow.ApiError('Дождитесь результатов обработки.')
                    if any(j['busy'] and j['owner']==self.owner() for j in JOBS.values()): raise ow.ApiError('У вас уже выполняется обработка КП.')
                    if sum(j['busy'] for j in JOBS.values())>=MAX_JOBS: raise ow.ApiError('Очередь заполнена.')
                    job['busy']=True; job['stage']='Уточнение результата'; job['error']=''
                    job['operation']='chat'; job['started_at']=time.time(); job['pending_message']=message
                    POOL.submit(improve,job,key,message,mode)
                return self.reply(202,{'id':parts[3]})
            return self.reply(404,{'error':'Не найдено.'})
        except ow.ApiError as error: return self.reply(400,{'error':str(error)})
        except (TypeError,ValueError,AttributeError): return self.reply(400,{'error':'Некорректный запрос.'})
        except Exception: return self.reply(500,{'error':'Ошибка обработки запроса.'})

if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',8000),Handler).serve_forever()
