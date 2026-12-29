import json
import os
import re
import time
import urllib.request
from urllib.parse import urlencode
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from pypdf import PdfReader

URL='https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party'
FNS='https://egrul.nalog.ru/'
_fns_retry_after=0


def fns_address(inn,kpp):
    global _fns_retry_after
    if time.monotonic() < _fns_retry_after:
        return ''
    # The public search returns a temporary result token; stop on CAPTCHA or an unavailable service.
    headers={'User-Agent':'Mozilla/5.0','Accept':'application/json','X-Requested-With':'XMLHttpRequest','Referer':FNS}
    try:
        request=urllib.request.Request(FNS,data=urlencode({'query':inn}).encode(),headers=headers)
        with urllib.request.urlopen(request,timeout=6) as response:
            result=json.load(response)
        token=result.get('t','')
        if result.get('captchaRequired') or not re.fullmatch(r'[A-Za-z0-9_-]{10,512}',token):
            _fns_retry_after=time.monotonic()+300
            return ''
        for _ in range(3):
            request=urllib.request.Request(FNS+'search-result/'+token,headers=headers)
            with urllib.request.urlopen(request,timeout=6) as response:
                result=json.load(response)
            if result.get('captchaRequired'):
                _fns_retry_after=time.monotonic()+300
                return ''
            if result.get('status')!='wait':
                break
            time.sleep(.5)
        rows=result.get('rows',[])
    except (OSError,ValueError,TypeError):
        _fns_retry_after=time.monotonic()+300
        return ''
    candidates=[row for row in rows if row.get('i')==inn and row.get('k')=='ul' and not row.get('e')]
    exact=[row for row in candidates if not kpp or row.get('p')==kpp]
    if exact:
        candidates=exact
    # EGRUL has the registered legal entity address; different branch KPP does not alter it.
    if len(candidates)!=1:
        return ''
    row=candidates[0]
    if isinstance(row.get('a'),str) and row['a'].strip():
        return row['a'].strip()
    token=row.get('t','')
    if not re.fullmatch(r'[A-Za-z0-9_-]{10,512}',token):
        return ''
    try:
        def get_json(path):
            with urllib.request.urlopen(urllib.request.Request(FNS+path,headers=headers),timeout=7) as response:
                return json.load(response)
        status=get_json('vyp-request/'+token)
        if status.get('captchaRequired'):
            return ''
        token=status.get('t',token)
        if not re.fullmatch(r'[A-Za-z0-9_-]{10,512}',token):
            return ''
        for _ in range(4):
            status=get_json('vyp-status/'+token)
            if status.get('status')=='ready':
                break
            if status.get('captchaRequired') or status.get('status') not in ('wait','processing'):
                return ''
            time.sleep(.5)
        else:
            return ''
        request=urllib.request.Request(FNS+'vyp-download/'+token,headers={**headers,'Accept':'application/pdf'})
        with urllib.request.urlopen(request,timeout=10) as response:
            pdf=response.read(12*1024*1024)
        return address_from_extract(pdf,inn)
    except (OSError,ValueError,TypeError):
        _fns_retry_after=time.monotonic()+300
        return ''


def address_from_extract(pdf,inn):
    try:
        reader=PdfReader(BytesIO(pdf))
        text='\n'.join(page.extract_text() or '' for page in reader.pages[:3])
    except Exception:
        return ''
    match=re.search(r'ИНН\s+((?:\d\s*){10})',text)
    if not match or re.sub(r'\s','',match.group(1))!=inn:
        return ''
    # Address is a numbered indicator in the registered address section.
    match=re.search(r'(?im)^\s*\d+\s+Адрес юридического лица\s+([\s\S]+?)(?=^\s*\d+\s+(?:ГРН|Сведения|Дата|Признак|Способ)|^Страница\s|\Z)',text)
    if not match:
        return ''
    address=' '.join(match.group(1).split())
    return address if len(address)<500 else ''


@lru_cache(maxsize=1024)
def _party(inn,kpp,period):
    """Separate the printable address from the structured regional hint."""
    key=os.getenv('DADATA_API_KEY','')
    if not key or not re.fullmatch(r'\d{10}(?:\d{2})?',inn):
        return '', ''
    query={'query':inn}
    if kpp:
        query['kpp']=kpp
    else:
        query['branch_type']='MAIN'
    req=urllib.request.Request(URL,data=json.dumps(query).encode(),
        headers={'Authorization':'Token '+key,'Content-Type':'application/json','Accept':'application/json'})
    try:
        with urllib.request.urlopen(req,timeout=5) as response:
            candidates=json.load(response).get('suggestions',[])
    except (OSError,ValueError):
        return '', ''
    addresses=set()
    regions=set()
    for candidate in candidates:
        data=candidate.get('data') or {}
        if data.get('inn')!=inn or (kpp and data.get('kpp')!=kpp) or data.get('invalid'):
            continue
        address=data.get('address') or {}
        fields=address.get('data') or {}
        qc=str(fields.get('qc',''))
        if fields.get('invalidity') or qc=='3':
            continue
        region=(fields.get('region_with_type') or '').strip()
        if region and qc in ('0','1',''):
            regions.add(region)
        if qc=='1':
            continue
        value=address.get('unrestricted_value') or address.get('value')
        if value:
            addresses.add(value)
    return (next(iter(addresses)) if len(addresses)==1 else '',
            next(iter(regions)) if len(regions)==1 else '')


def dadata_address(inn,kpp):
    return _party(inn,kpp,int(time.time()//3600))[0]


def company_region(inn,kpp):
    # A head office in a different region cannot establish a branch location.
    return _party(inn,kpp,int(time.time()//3600))[1]


@lru_cache(maxsize=1024)
def cached_address(inn,kpp,period):
    exact=dadata_address(inn,kpp)
    if exact:
        return exact,''
    if kpp and os.getenv('DADATA_API_KEY'):
        head=dadata_address(inn,'')
        if head:
            return head,'КПП не подтверждён: адрес головной организации получен по ИНН.'
    address=fns_address(inn,kpp)
    return address,('Адрес юридического лица получен из ЕГРЮЛ по ИНН; КПП филиала не подтверждён.' if address and kpp else '')


def legal_address_result(inn,kpp):
    if not re.fullmatch(r'\d{10}',inn):
        return '', ''
    path=Path(os.getenv('APPROVAL_DATA_DIR','/data'))/'legal-addresses.json'
    try:
        records=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        records={}
    cache_key=inn+':'+kpp
    cached=records.get(cache_key,{})
    if cached.get('address') and time.time()-cached.get('checked',0)<30*86400:
        return cached['address'],cached.get('warning','')
    address,warning=cached_address(inn,kpp,int(time.time()//3600))
    if address:
        records[cache_key]={'address':address,'checked':time.time(),'warning':warning}
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            temp=path.with_suffix('.tmp')
            temp.write_text(json.dumps(records,ensure_ascii=False),encoding='utf-8')
            temp.replace(path)
        except OSError:
            pass
    return address,warning


def legal_address_by_inn(inn,kpp):
    return legal_address_result(inn,kpp)[0]


@lru_cache(maxsize=1024)
def settlement_regions(settlement, region):
    key=os.getenv('DADATA_API_KEY','')
    if not key or not settlement or not region:
        return ()
    def normalize(value):
        return re.sub(r'[^а-яa-z0-9]+',' ',(value or '').lower().replace('ё','е')).strip()
    name=re.sub(r'^(?:г|п|с|д|пос|деревня|село|поселок|город)\.?\s+', '',settlement,flags=re.I)
    request=urllib.request.Request('https://suggestions.dadata.ru/suggestions/api/4_1/rs/suggest/address',
        data=json.dumps({'query':region+' '+name,'count':10}).encode(),
        headers={'Authorization':'Token '+key,'Content-Type':'application/json','Accept':'application/json'})
    try:
        with urllib.request.urlopen(request,timeout=5) as response:
            suggestions=json.load(response).get('suggestions',[])
    except (OSError,ValueError):
        return ()
    return tuple(sorted({data.get('region_with_type') for candidate in suggestions
        if (data:=candidate.get('data') or {}).get('region_with_type')
        and normalize(name) in {normalize(data.get('settlement')),normalize(data.get('city'))}}))
