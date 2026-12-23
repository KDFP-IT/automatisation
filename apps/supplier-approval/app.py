import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from urllib.parse import quote
from approval import analyze, generate, zone_catalog
import price_zones

LIMIT=150*1024*1024
SLOTS=BoundedSemaphore(1)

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
            zone=request.get('zone','')
            manifest=request.get('manifest') or {}
            reference=base64.b64decode(request['reference_docx'],validate=True) if request.get('reference_docx') else None
            if manifest and (manifest.get('schema')!=1 or not isinstance(manifest.get('documents'),list)):
                raise ValueError('Неверный формат данных поставщиков.')
            pdfs=[(x['name'],base64.b64decode(x['data'],validate=True)) for x in request.get('pdfs',[])]
            mode=request.get('mode','combined')
            if mode not in ('table','marks','combined'):
                raise ValueError('Неизвестный режим.')
            if mode=='table':
                pdfs,manifest,reference=[],{},None
            if mode=='marks' and not pdfs:
                raise ValueError('Загрузите КП в PDF.')
            if self.path.endswith('/analyze'):
                result=analyze(data,overrides,zone,manifest,reference,pdfs,enrich_addresses=mode!='marks',region_override=request.get('region',''))
                result.pop('suppliers')
                return self.send(200,result)
            if self.path.endswith('/generate'):
                result,doc,archive,report=generate(data,pdfs,overrides,zone,request.get('role',''),request.get('name',''),manifest,reference,mode=mode,letter=base64.b64decode(request['letter_docx'],validate=True) if request.get('letter_docx') and mode=='table' else None,region_override=request.get('region',''))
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
