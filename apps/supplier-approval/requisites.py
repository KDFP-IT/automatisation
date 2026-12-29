"""Local, bounded recognition of supplier registration numbers in scanned PDFs."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import hashlib
import os
import re
import subprocess
from threading import Lock
import time

import pypdfium2 as pdfium
from pypdf import PdfReader

_render_lock = Lock()
_cache_lock = Lock()
_cache = OrderedDict()
_cache_limit = 160
_cache_ttl = 3600


def valid_inn(value):
    if not re.fullmatch(r'\d{10}|\d{12}', value) or len(set(value)) == 1:
        return False
    digits = [int(x) for x in value]
    def check(weights, position):
        return sum(d*w for d,w in zip(digits,weights)) % 11 % 10 == digits[position]
    if len(digits)==10:
        return check((2,4,10,3,5,9,4,6,8),9)
    return (check((7,2,4,10,3,5,9,4,6,8),10)
            and check((3,7,2,4,10,3,5,9,4,6,8),11))


def normal(value):
    value=re.sub(r'общество с ограниченной ответственностью|акционерное общество',' ',str(value or ''),flags=re.I)
    return ' '.join(x for x in re.findall(r'[а-яa-z0-9]+',str(value or '').casefold().replace('ё','е'))
                    if x not in {'ооо','ао','пао','зао','ип','оао'})


def labels(text):
    # Whitespace is allowed inside scanned numeric fields. Never repair a digit
    # by guessing its value, and validate every recognized INN checksum.
    lines=text.splitlines()
    candidates={}
    for i,line in enumerate(lines):
        if not re.search(r'(?:инн|инн\s*/\s*кпп|\binn\b)',line,re.I):
            continue
        fragment=re.split(r'(?:инн|\binn\b)',line,maxsplit=1,flags=re.I)[-1]
        if i+1<len(lines):
            fragment+='\n'+lines[i+1]
        numbers=re.findall(r'(?<!\d)(?:\d[ \t-]?){8,11}\d(?!\d)',fragment)
        clean=[re.sub(r'\D','',x) for x in numbers]
        inns=[x for x in clean if valid_inn(x)]
        for inn in inns:
            kpp=next((x for x in clean[clean.index(inn)+1:] if len(x)==9),'')
            candidates.setdefault(inn,set()).add(kpp)
    return candidates


def select_record(text, rows, filename):
    known={r['inn'] for r in rows if r.get('inn') and valid_inn(r['inn'])}
    candidates=labels(text)
    basename=normal(filename.replace('\\','/').split('/')[-1])
    recognized=normal(text)
    def names(inn):
        return {normal(r.get('supplier')) for r in rows if r['inn']==inn and normal(r.get('supplier'))}
    def name_match(name, value):
        return len(name)>=3 and (' '+name+' ') in (' '+value+' ')
    # Exact name on the filename is corroborating evidence, never a substitute
    # for digits actually read from the document.
    exact=set(re.findall(r'(?<!\d)(?:\d{10}|\d{12})(?!\d)',text)) & known
    for inn in exact:
        if any(name_match(n,basename) for n in names(inn)):
            candidates.setdefault(inn,set()).add('')
    matches=set(candidates)&known
    if len(matches)>1 or len(candidates)>1:
        matches={inn for inn in matches if any(name_match(n,basename) for n in names(inn))}
    if len(matches)!=1:
        return None
    inn=next(iter(matches))
    kpps=candidates[inn]-{''}
    if len(kpps)>1:
        return None
    vendor=next((n for n in sorted(names(inn)) if name_match(n,basename) or name_match(n,recognized)),'')
    return {'inn':inn,'kpp':next(iter(kpps),''),'supplier':vendor}


def _render(data,index,scale):
    # PDFium is not thread-safe. Only the external Tesseract processes run in parallel.
    with _render_lock, pdfium.PdfDocument(data) as document:
        page=document[index]
        try:
            factor=min(scale,2500/max(page.get_size()))
            bitmap=page.render(scale=factor,grayscale=True)
            try: return bitmap.to_pil().copy()
            finally: bitmap.close()
        finally: page.close()


def _read_image(image, mode):
    buffer=BytesIO()
    image.save(buffer,format='PNG')
    try:
        result=subprocess.run(['tesseract','stdin','stdout','-l','rus+eng','--psm',str(mode)],
                              input=buffer.getvalue(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              timeout=15,env={**os.environ,'OMP_THREAD_LIMIT':'1'})
        return result.stdout.decode('utf-8','replace') if result.returncode==0 else ''
    except (OSError,subprocess.TimeoutExpired):
        return ''


def recognize(data, rows, filename, text='', page_count=None, cache_key=None):
    digest=cache_key or hashlib.sha256(data).hexdigest()
    with _cache_lock:
        cached=_cache.get(digest)
        if cached and time.monotonic()-cached[0]<_cache_ttl:
            _cache.move_to_end(digest)
            return select_record(text+'\n'+cached[1],rows,filename)
    count=page_count if page_count is not None else len(PdfReader(BytesIO(data)).pages)
    pieces=[]
    # Requisites normally occur on the first or final page. Check the first
    # page in full (including the header and footer), then at most two more.
    for index in dict.fromkeys((0,max(0,count-1),min(1,count-1))):
        if not count: break
        image=_render(data,index,3.8)
        pieces.append(_read_image(image,11))
        combined=text+'\n'+'\n'.join(pieces)
        if select_record(combined,rows,filename):
            break
        if index==0:
            # Alternative segmentation helps dense tables and letterheads.
            pieces.append(_read_image(image,6))
            if select_record(text+'\n'+'\n'.join(pieces),rows,filename):
                break
    recognized='\n'.join(pieces)
    with _cache_lock:
        _cache[digest]=(time.monotonic(),recognized)
        _cache.move_to_end(digest)
        while len(_cache)>_cache_limit:
            _cache.popitem(last=False)
    return select_record(text+'\n'+recognized,rows,filename)


def validate_model_record(record, rows):
    if not record or not valid_inn(record.get('inn','')):
        return None
    if record.get('kpp') and not re.fullmatch(r'\d{9}',record['kpp']):
        return None
    supplier=normal(record.get('supplier'))
    known={normal(r.get('supplier')) for r in rows if r.get('inn')==record['inn']}
    # Require a matching supplier name and valid checksum before using model digits.
    if not supplier or supplier not in known:
        return None
    return record


def extra_evidence(text, filename, rows):
    plain=' '.join(text.lower().split())
    if (re.search(r'информируем.{0,50}изменении юридического адреса|уведомляем.{0,50}смене юридического адреса',plain)
            and not re.search(r'коммерческое предложение|цена за|итого к оплате|стоимость товара',plain)):
        return {'information':True}
    candidates=labels(text)
    title=normal(filename.split('/')[-1])
    words=normal(text)
    matched={}
    header=plain[:700]
    for row in rows:
        inn=row['inn']
        if not valid_inn(inn):
            continue
        name=normal(row['supplier'])
        if len(name)<3:
            continue
        in_text=' '+name+' ' in ' '+words+' '
        in_title=' '+name+' ' in ' '+title+' '
        short=re.sub(r'^пк ','',name)
        domain=False
        for site in row.get('sites',[]):
            host=re.sub(r'^(?:https?://)?(?:www\.)?','',site.lower().strip()).split('/')[0]
            if host and re.search(r'(?<![\w.-])(?:www\.)?'+re.escape(host)+r'(?![\w.-])',plain):
                domain=True
        if inn in candidates and in_text:
            reason='ИНН и название поставщика в документе'
        elif domain and (in_text or (' '+short+' ' in ' '+title+' ' and len(short)>=4)):
            reason='Сайт и название поставщика совпали с КАЦ'
        elif in_title and in_text and len(name)>=6 and re.search(r'(?:ооо|ао)\s*[«"]?'+re.escape(name)+r'\b',header) and not re.search(
                r'(?:кому|покупатель|заказчик|плательщик)[: ]+[^,]{0,40}'+re.escape(name),plain):
            reason='Название в шапке и имени файла совпало с КАЦ'
        else:
            continue
        kpps=candidates.get(inn,set())-{''}
        if len(kpps)>1:
            continue
        matched[inn]=({'supplier':row['supplier'],'inn':inn,'kpp':next(iter(kpps),'')},reason)
    if len(matched)==1:
        inn,(supplier,reason)=next(iter(matched.items()))
        if (set(candidates)&{r['inn'] for r in rows})-{inn}:
            return {}
        if inn not in candidates:
            # Do not let a title override an explicitly identified different seller.
            if re.search(r'(?:продавец|поставщик)[: ]+[^\n]{0,100}инн\s*\d{10}',text,re.I):
                return {}
            reason+=' · ИНН взят из КАЦ'
        return {'suppliers':[supplier],'evidence':reason}
    if not matched and len(candidates)==1:
        inn=next(iter(candidates))
        seller=re.search(r'(?:компания|поставщик|продавец)[: ]+([^\n]{3,85}?)\s+инн\s*'+inn+r'\b',text,re.I)
        if seller and inn not in {r['inn'] for r in rows} and all(r['inn'] for r in rows):
            return {'suppliers':[{'supplier':seller[1],'inn':inn,'kpp':''}],'evidence':'ИНН поставщика указан в КП'}
    return {}


def prepare(pdfs,rows,manifest):
    from marks import resolve
    from approval import manifest_suppliers
    from requisite_model import RequisiteModel
    model=RequisiteModel()
    fresh_run=(manifest or {}).get('freshRun','')
    docs=list((manifest or {}).get('documents',[]))
    known={sha for sha,_ in manifest_suppliers(manifest)}
    known.update(d.get('sha256') for d in docs if d.get('ocr_attempted'))
    def one(item):
        filename,data=item
        digest=hashlib.sha256(data).hexdigest()
        if digest in known:return None
        try:
            reader=PdfReader(BytesIO(data))
            text='\n'.join(page.extract_text() or '' for page in reader.pages)
            status,_=resolve(rows,[],text,filename)
            if status!='unknown':return None
            # Keep preview and export consistent within a fresh run only.
            cache_key=(fresh_run,digest) if fresh_run else digest
            found=recognize(data,rows,filename,text,len(reader.pages),cache_key)
            record={'sha256':digest,'suppliers':[found] if found else [],'ocr_attempted':True}
            if found and resolve(rows,[found],text,filename)[0]!='unknown':
                return record
            if not found:
                with _cache_lock:
                    scan=_cache.get(cache_key,(0,''))[1]
                record.update(extra_evidence(text+'\n'+scan,filename,rows))
                if record.get('information') or (record['suppliers'] and resolve(rows,record['suppliers'],text,filename)[0]!='unknown'):
                    return record
            answer, model_state=model.read(data,cache_key,text,len(reader.pages),_render)
            record['model_state']=model_state
            candidate=validate_model_record(answer,rows)
            if model_state=='answered':
                if not answer or not answer.get('inn'):
                    record['diagnostic']='В ответе ИИ нет читаемого ИНН'
                elif not valid_inn(answer['inn']):
                    record['diagnostic']='ИНН из ответа ИИ не прошёл проверку контрольных цифр'
                elif not any(r['inn']==answer['inn'] for r in rows):
                    record['diagnostic']='ИНН из ответа ИИ отсутствует в КАЦ'
                elif not candidate:
                    record['diagnostic']='Название или формат КПП в ответе ИИ требует проверки'
                else:
                    record['diagnostic']='Проверьте соответствие склада и реквизитов КАЦ'
            if candidate and (not found or candidate['inn']==found['inn']):
                if resolve(rows,[candidate],text,filename)[0]!='unknown':
                    record['suppliers']=[candidate]
                    record['model_used']=True
            return record
        except Exception:
            return {'sha256':digest,'suppliers':[],'ocr_attempted':True}
    with ThreadPoolExecutor(max_workers=3) as pool:
        docs.extend(record for record in pool.map(one,pdfs) if record is not None)
    return {'schema':1,'documents':docs}
