import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from urllib.parse import quote
from approval import analyze, generate, zone_catalog
import price_zones

LIMIT=150*1024*1024
SLOTS=BoundedSemaphore(1)

def duplicate_check(pdfs):
    # Partial page matches must never remove a file.
    import hashlib
    import re
    from collections import defaultdict
    import pypdfium2 as pdfium

    groups = defaultdict(list)
    cache = {}
    repeats = []
    failed = []
    for index, (_, data) in enumerate(pdfs):
        digest = hashlib.sha256(data).digest()
        if digest not in cache:
            pages = defaultdict(list)
            keys = []
            try:
                with pdfium.PdfDocument(data) as document:
                    for n in range(len(document)):
                        page = document[n]
                        try:
                            text = ' '.join(page.get_textpage().get_text_range().split())
                            # A scan can have only the supplier's contact details as selectable text.
                            if len(text) >= 400 and re.search(r'цена|сумма|стоимость|руб|итого|ндс|предложени', text, re.I) and len(re.findall(r'\d', text)) >= 12:
                                fingerprint = ('text', hashlib.sha256(text.encode()).digest())
                            else:
                                # Bound rendering cost on plans and scans. No OCR or network calls.
                                w, h = page.get_size()
                                bitmap = page.render(scale=min(2, 1200 / max(w, h)), grayscale=True)
                                pixels = bitmap.to_pil()
                                fingerprint = ('image', pixels.size, hashlib.sha256(pixels.tobytes()).digest())
                                if pixels.getextrema()[0] > 240:
                                    keys.append(fingerprint)
                                    continue
                            keys.append(fingerprint)
                            pages[fingerprint].append(n + 1)
                        finally:
                            page.close()
                if not keys:
                    raise ValueError('Пустой PDF')
                cache[digest] = (tuple(keys), [v for v in pages.values() if len(v)>1])
            except Exception:
                # A damaged or encrypted file can still be matched byte for byte.
                cache[digest] = (digest, [])
        key, repeated = cache[digest]
        if isinstance(key, bytes):
            failed.append(index)
        groups[key].append((index, digest))
        repeats.extend({'index': index, 'pages': numbers} for numbers in repeated)
    return {
        'groups': [{'indices': [i for i, _ in items],
                    'exact': len({d for _, d in items}) == 1}
                   for items in groups.values() if len(items) > 1],
        'pages': repeats, 'unreadable': failed
    }


class Handler(BaseHTTPRequestHandler):
    def send(self,status,data,mime='application/json',filename=None):
        if mime=='application/json':
            data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        if filename:
            self.send_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(filename))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path=='/supplier-approval/api/zones' and self.headers.get('X-Auth-User'):
            data=price_zones.load()
            self.send(200,{'updated':data.get('updated'),'regions':len(data['regions']),'zones':sum(len(z) for z in data['regions'].values()),'regionOptions':sorted(data['regions'])})
        elif self.path=='/supplier-approval/api/health':
            self.send(200,{'ok':True})
        else: self.send(404,{'error':'Не найдено.'})

    def do_POST(self):
        if not self.headers.get('X-Auth-User'):
            return self.send(401,{'error':'Требуется авторизация.'})
        if not SLOTS.acquire(False):
            return self.send(429,{'error':'Выполняется другое согласование. Повторите позже.'})
        try:
            if self.path=='/supplier-approval/api/zones/update':
                data=price_zones.update()
                zone_catalog.cache_clear()
                return self.send(200,{'updated':data.get('updated'),'regions':len(data['regions']),'zones':sum(len(z) for z in data['regions'].values()),'regionOptions':sorted(data['regions'])})
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=LIMIT:
                return self.send(413,{'error':'Превышен размер пакета.'})
            request=json.loads(self.rfile.read(length))
            data=base64.b64decode(request['xlsx'],validate=True)
            overrides=request.get('overrides',{})
            if self.path=='/supplier-approval/api/title':
                from approval import title_options
                return self.send(200,title_options(data))
            zone=request.get('zone','')
            manifest=request.get('manifest') or {}
            reference=base64.b64decode(request['reference_docx'],validate=True) if request.get('reference_docx') else None
            if manifest and (manifest.get('schema')!=1 or not isinstance(manifest.get('documents'),list)):
                raise ValueError('Неверный формат данных поставщиков.')
            if 'freshRun' in manifest:
                import re
                run_id=manifest['freshRun']
                if not isinstance(run_id,str) or not re.fullmatch('[a-f0-9]{32}',run_id):
                    raise ValueError('Повторите проверку КП.')
                manifest={'schema':1,'documents':[],'freshRun':run_id}
            pdfs=[(x['name'],base64.b64decode(x['data'],validate=True)) for x in request.get('pdfs',[])]
            mode=request.get('mode','combined')
            if mode not in ('table','marks','combined'):
                raise ValueError('Неизвестный режим.')
            if mode=='table':
                pdfs,manifest,reference=[],{},None
            if mode=='marks' and not pdfs:
                raise ValueError('Загрузите КП в PDF.')
            if self.path.endswith('/preview') and mode=='marks' and len(pdfs)==1:
                from approval import approved_pdf
                result=analyze(data,overrides,zone,manifest,enrich_addresses=False,region_override=request.get('region',''))
                from requisites import prepare
                manifest=prepare(pdfs,result['suppliers'],manifest)
                filename,pdf=pdfs[0]
                output,preview_stats=approved_pdf(pdf,result['suppliers'],request.get('role',''),request.get('name',''),manifest,filename,request.get('choices',{}).get('0'))
                if 'preview_page' in request:
                    import pypdfium2 as pdfium
                    from io import BytesIO
                    with pdfium.PdfDocument(output) as document:
                        index=int(request['preview_page'])
                        if not 1<=index<=len(document):
                            raise ValueError('Страница вне диапазона PDF.')
                        page=document[index-1]
                        try:
                            scale=min(2.0,1800/max(page.get_size()))
                            bitmap=page.render(scale=scale)
                            try:
                                image=BytesIO()
                                bitmap.to_pil().save(image,format='PNG')
                                return self.send(200,{'detail':preview_stats['details'][index-1],'page':index,'pages':len(document),'image':base64.b64encode(image.getvalue()).decode()})
                            finally:
                                bitmap.close()
                        finally:
                            page.close()
                return self.send(200,output,'application/pdf')
            if self.path.endswith('/analyze'):
                result=analyze(data,overrides,zone,manifest,reference,pdfs,enrich_addresses=mode!='marks',region_override=request.get('region',''))
                if mode=='marks' and request.get('preview'):
                    import hashlib
                    from approval import plan, manifest_suppliers
                    hashes={sha for sha,_ in manifest_suppliers(manifest)}
                    result['linkedCount']=sum(hashlib.sha256(raw).hexdigest() in hashes for _,raw in pdfs)
                    result['duplicates']=duplicate_check(pdfs)
                    result['plan']=list(plan(pdfs,result['suppliers'],request.get('role',''),request.get('name',''),manifest,request.get('choices',{})))
                result.pop('suppliers')
                return self.send(200,result)
            if self.path.endswith('/generate'):
                result,doc,archive,report=generate(data,pdfs,overrides,zone,request.get('role',''),request.get('name',''),manifest,reference,mode=mode,choices=request.get('choices'),letter=base64.b64decode(request['letter_docx'],validate=True) if request.get('letter_docx') and mode=='table' else None,region_override=request.get('region',''))
                return self.send(200,{'docx':base64.b64encode(doc).decode() if doc is not None else None,'zip':base64.b64encode(archive).decode(),'report':report,'warnings':result['warnings']})
            self.send(404,{'error':'Не найдено.'})
        except (ValueError,KeyError,TypeError) as problem:
            self.send(400,{'error':str(problem)})
        except Exception as problem:
            self.log_error('%s',problem)
            self.send(500,{'error':'Не удалось обработать файл. Проверьте формат исходных документов.'})
        finally:
            SLOTS.release()

if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',8000),Handler).serve_forever()
