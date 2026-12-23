import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from lxml import html

SOURCE = 'https://rcces86.ru/cenovye_zony'
BUNDLED = Path(__file__).with_name('price-zones.json')
CACHE = Path(os.getenv('APPROVAL_DATA_DIR','/data')) / 'price-zones.json'


def parse(source):
    tree = html.fromstring(source, parser=html.HTMLParser(encoding='utf-8'))
    regions = {}
    def widgets(cell):
        return [' '.join(x.text_content().split()) for x in cell if x.text_content().strip()]
    for row in tree.xpath('//div[count(./div)=4]'):
        region, labels, centers, areas = map(widgets,row)
        if len(region)!=1 or not labels or not centers or not areas:
            continue
        name=region[0]
        if re.search(r'\(\d+\s+зона\)',name,re.I):
            continue
        if not (re.search(r'область|край|республика|округ|Москва|Санкт-Петербург|Севастополь',name,re.I) and name!='Субъект РФ'):
            continue
        if not all(name.lower().split(' - ')[0] in label.lower() for label in labels):
            label_regions={re.sub(r'\s*\(\d+\s+зона\)\s*$','',label) for label in labels}
            if len(label_regions)!=1:
                continue
            candidate=next(iter(label_regions))
            if not re.search(r'область|край|республика|округ',candidate,re.I):
                continue
            name=candidate
        zones=[]
        for i,label in enumerate(labels):
            zones.append({'number':i+1,'label':label,'center':centers[i] if len(centers)==len(labels) else '',
                          'area':areas[i] if len(areas)==len(labels) else '',
                          'aligned':len(areas)==len(labels) and len(centers)==len(labels)})
        if name not in regions or len(zones)>len(regions[name]):
            regions[name]=zones
    if len(regions)<70:
        raise ValueError(f'Источник вернул неполный справочник ({len(regions)} субъектов); сохранена предыдущая версия.')
    return {'source':SOURCE,'updated':datetime.now(timezone.utc).isoformat(),'regions':regions}


def update():
    req=urllib.request.Request(SOURCE,headers={'User-Agent':'Mozilla/5.0','Accept':'text/html'})
    with urllib.request.urlopen(req,timeout=20) as response:
        data=parse(response.read(4*1024*1024))
    previous=load().get('regions',{})
    if set(previous)-set(data['regions']):
        raise ValueError('Из обновления исчезли субъекты; сохранена предыдущая версия.')
    CACHE.parent.mkdir(parents=True,exist_ok=True)
    temp=CACHE.with_suffix('.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    temp.replace(CACHE)
    return data


def load():
    for path in (CACHE,BUNDLED):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError,ValueError):
            continue
    return {'regions':{}}


if __name__=='__main__':
    data=parse(Path(sys.argv[1]).read_bytes()) if len(sys.argv)>1 else update()
    if len(sys.argv)>1:
        BUNDLED.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(len(data['regions']),sum(len(z) for z in data['regions'].values()))
