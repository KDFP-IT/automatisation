import re
import hashlib
import price_zones
from functools import lru_cache
from address_lookup import legal_address_by_inn, legal_address_result, settlement_regions
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from openpyxl import load_workbook
from docx import Document
from docx.shared import Cm, Pt
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_SECTION
from PIL import ImageFont
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import pypdfium2 as pdfium

REGIONS = {
    'кемеровская область': ['кемерово', 'междуреченск', 'новокузнецк', 'прокопьевск', 'белово', 'киселевск', 'березовский', 'юрга', 'ленинск-кузнецкий'],
    'новосибирская область': ['новосибирск', 'куйбышев', 'купино', 'венгерово'],
    'московская область': ['столбовая', 'развилка'],
    'москва': ['москва'], 'ленинградская область': ['аннолово'],
    'санкт-петербург': ['санкт-петербург'], 'орловская область': ['орел'],
    'брянская область': ['дятьково'], 'свердловская область': ['екатеринбург'],
    'иркутская область': ['иркутск'], 'краснодарский край': ['краснодар'],
    'алтайский край': ['новоалтайск'], 'омская область': ['омск'],
    'ростовская область': ['азов', 'ростов-на-дону'], 'красноярский край': ['красноярск'],
    'томская область': ['томск'],
}
# Price-zone reference: https://rcces86.ru/cenovye_zony
NOVOSIBIRSK_ZONES = {
    1: ['новосибирск','новосибирский район','обь','бердск','искитим','кольцово','колыванский район','искитимский район','мошковский район','коченевский район','болотнинский район','маслянинский район','тогучинский район','черепановский район'],
    2: ['куйбышев','татарский район','чановский район','барабинский район','куйбышевский район','убинский район','каргатский район','чулымский район','ордынский район','сузунский район'],
    3: ['купино','чистоозерный район','купинский район','баганский район','здвинский район','карасукский район','краснозерский район','доволенский район','кочковский район'],
    4: ['венгерово','усть тарский район','венгеровский район','кыштовский район','северный район'],
}
SINGLE_ZONE = {'кемеровская область', 'москва', 'санкт-петербург','омская область','томская область','алтайский край','свердловская область','московская область','брянская область','орловская область'}

HEADERS = ['№ п/п', 'Наименование ресурса', 'Наименования производителя (поставщика)', 'КПП', 'ИНН', 'Адрес поставщика/ Населенный пункт склада', 'Выбранный поставщик на основании КА']


def clean(value):
    return str(value or '').strip()


def norm(value):
    return re.sub(r'[^а-яa-z0-9]+', ' ', clean(value).lower().replace('ё','е')).strip()


def catalog_region(name):
    return norm(name).replace(' кемеровская область кузбасс','кемеровская область').replace('кемеровская область кузбасс','кемеровская область').removeprefix('город ')


@lru_cache(maxsize=1)
def zone_catalog():
    return {catalog_region(k):v for k,v in price_zones.load()['regions'].items()}


def region_of(value):
    value = norm(value)
    catalog=zone_catalog()
    explicit=[region for region in catalog if re.search(r'(?<!\w)'+re.escape(region)+r'(?!\w)',value)]
    if len(explicit)==1:
        return explicit[0]
    if len(explicit)>1:
        return ''

    for region, towns in REGIONS.items():
        if norm(region) in value:
            return region
    for region, towns in REGIONS.items():
        if any(re.search(r'(?<!\w)' + re.escape(norm(town)) + r'(?!\w)', value) for town in towns):
            return region
    for towns in NOVOSIBIRSK_ZONES.values():
        if any(re.search(r'(?<!\w)' + re.escape(norm(town)) + r'(?!\w)', value) for town in towns if town!='северный район'):
            return 'новосибирская область'
    places={region for region,zones in catalog.items() for z in zones
            if any(re.search(r'(?<!\w)'+re.escape(place)+r'(?!\w)',value) for place in zone_places(z))}
    return next(iter(places)) if len(places)==1 else ''


def zone_places(zone):
    if not zone.get('aligned'):
        return []
    places=[]
    for value in [zone.get('center',''),*re.split(r'[,;]',zone.get('area',''))]:
        value=norm(value)
        if not value or value.startswith('территория'):
            continue
        value=re.sub(r'^(?:г|с|п|д|город|село|деревня|поселок|рабочий поселок|городской округ)\s+','',value)
        if len(value)>2:
            places.append(value)
    return places


def warehouse_zone(warehouse, supplier_region):
    zones=zone_catalog().get(supplier_region,[])
    if len(zones)==1:
        return str(zones[0]['number'])
    address=norm(warehouse)
    matches=set()
    for item in zones:
        places=zone_places(item)
        if supplier_region=='новосибирская область':
            places+=NOVOSIBIRSK_ZONES.get(item['number'],[])
        if any(re.search(r'(?<!\w)'+re.escape(place)+r'(?!\w)',address) for place in places):
            matches.add(item['number'])
    return str(next(iter(matches))) if len(matches)==1 else ''


def locality(warehouse, region, zone, supplier_region=None, supplier_zone=None):
    supplier_region=supplier_region or region_of(warehouse)
    if not supplier_region or not region:
        return 'unknown'
    if supplier_region!=region:
        return 'foreign'
    zones=zone_catalog().get(region,[])
    if len(zones)==1 or (not zones and region in SINGLE_ZONE):
        return 'local'
    supplier_zone=supplier_zone or warehouse_zone(warehouse,supplier_region)
    if supplier_zone and zone:
        return 'local' if supplier_zone==zone else 'foreign'
    return 'unknown'


def manifest_suppliers(manifest):
    for doc in (manifest or {}).get('documents', []):
        for supplier in doc.get('suppliers', []):
            yield doc.get('sha256',''), supplier


def matching_records(inn, kpp, warehouse, manifest):
    records = [s for _,s in manifest_suppliers(manifest) if s.get('inn') == inn and (not kpp or s.get('kpp') == kpp)]
    confirmed = [s for s in records if s.get('warehouse_address') and (not warehouse or norm(warehouse) in norm(s['warehouse_address']) or norm(s['warehouse_address']) in norm(warehouse))]
    return confirmed or (records if not warehouse else [])


def reference_addresses(data):
    if not data:
        return {}
    doc=Document(BytesIO(data))
    result=defaultdict(set)
    for table in doc.tables:
        for row in table.rows:
            cells=[]
            seen=set()
            for cell in row.cells:
                if cell._tc in seen:
                    continue
                seen.add(cell._tc)
                cells.append(clean(cell.text))
            if len(cells)!=7:
                continue
            kpp,inn,address=cells[3:6]
            if not re.fullmatch(r'\d{10}|\d{12}',inn) or not re.fullmatch(r'\d{9}',kpp) or not address:
                continue
            result[(inn,kpp)].add(address)
    return result


def confirmed_reference_address(addresses,warehouse):
    cleaned=set()
    for item in addresses:
        item=' '.join(item.split())
        # Preserve slashes within house and office numbers. Strip only a confirmed settlement suffix.
        if '/' in item:
            prefix,suffix=item.rsplit('/',1)
            def place(value):
                value=norm(value)
                value=re.sub(r'\bобл\b','область',value)
                value=re.sub(r'\bр н\b','район',value)
                value=re.sub(r'\bд\b','деревня',value)
                return value
            if place(suffix) and place(suffix)==place(warehouse):
                item=prefix.strip()
            elif re.match(r'^\s*(?:г[.]?|город|п[.]?|поселок|с[.]?)\s+',suffix,re.I):
                item=prefix.strip()
        if item:
            cleaned.add(item)
    if len(cleaned)==1:
        return next(iter(cleaned))
    def canonical(value):
        value=norm(value)
        value=re.sub(r'\b(?:дом|д)\b','',value)
        value=re.sub(r'\b(?:помещение|помещ|пом)\b','',value)
        value=re.sub(r'\b(?:обл|область)\b','область',value)
        return ' '.join(value.split())
    if cleaned and len({canonical(x) for x in cleaned})==1:
        return max(cleaned,key=len)
    return ''


def pdf_addresses(pdfs, suppliers):
    identifiers={(o['inn'],o['kpp']) for o in suppliers if re.fullmatch(r'\d{10}',o['inn'])}
    result=defaultdict(set)
    for _,data in pdfs:
        try:
            reader=PdfReader(BytesIO(data))
        except Exception:
            continue
        for page in reader.pages:
            try:
                text=page.extract_text() or ''
            except Exception:
                continue
            # Only identify the supplier using the precise INN and KPP in the source.
            matches=[(inn,kpp) for inn,kpp in identifiers
                     if re.search(r'(?<!\d)'+inn+r'(?!\d)',text)
                     and kpp and re.search(r'(?<!\d)'+kpp+r'(?!\d)',text)]
            if len(matches)!=1:
                continue
            inn,kpp=matches[0]
            candidates=[]
            for match in re.finditer(r'(?<!\d)'+inn+r'(?!\d)',text):
                before=text[max(0,match.start()-350):match.start()]
                after=text[match.end():match.end()+450]
                stop=r'(?i)\b(?:тел(?:ефон)?[.:]|тел\s*:|e-mail|www\.|р\s*/\s*с(?:чет|чёт)?|БИК|Покупатель|Заказчик|Согласовано|ОГРН|ИНН|КПП|Основание|Товары|Наименование|Коммерческое предложение|Объект)\b'
                label=re.search(r'(?is)(?:юридический|юр\.?)\s*адрес\s*[:：]?\s*(.+)',before)
                postal=re.search(r'(?<!\d)(\d{6})(?!\d|[-–]\d)\s*,?\s*',after)
                if label:
                    address=label.group(1)
                elif postal:
                    # The postal index must precede an address, not a buyer, bank or product line.
                    prefix=after[:postal.start()]
                    if re.search(r'(?i)покупатель|заказчик|банк|сч[её]т|товар|наименование',prefix):
                        continue
                    address=after[postal.start():]
                else:
                    continue
                address=re.split(stop,address,maxsplit=1)[0]
                address=re.split(r'(?i)\s+(?:тел[.:]|телефон|e-mail|www\.|\S+@\S+|согласовано)\s*',address,maxsplit=1)[0]
                address=re.split(r'(?i)_{3,}|\s+(?:\+7\s*\(|8\s*\(\d{3,5}\)|факс\b)',address,maxsplit=1)[0]
                address=re.sub(r'(?i)(город)\s*Поставщик\s*:',r'\1 ',address)
                address=' '.join(address.split()).strip(' ,;')
                street=re.search(r'(?i)(?:\bул(?:ица)?\.?\s|\bпроспект\s|\bпр-кт\s|\bшоссе\s|\bш\.\s|\bпер(?:еулок)?\.?\s|\bнаб\.?\s|\bул\s*,)',address)
                settlement=re.search(r'(?i)(?:\bг\.?\s|\bгород\s|\bобл(?:асть)?\.?\s|\bкрай\s|\bреспублика\s)',address)
                house=re.search(r'(?i)(?:\bд\.?|\bдом|\bстр\.?|\bстроение|\bофис|\bпомещ\.?|\bкв\.?)\s*№?\s*\d',address)
                if street and settlement and house and 15<len(address)<300 and not re.search(r'(?i)покупатель|заказчик|банк|сч[её]т|коммерческое предложение|наименование товаров|согласовано',address):
                    candidates.append(address)
            if len(set(candidates))==1:
                result[(inn,kpp)].add(candidates[0])
    return {key:next(iter(values)) for key,values in result.items() if len(values)==1}


def group_name(resources, sections):
    if len(resources)<2:
        return ''
    text=[norm(x) for x in resources]
    rules=[
        ('Опоры',r'^опор'),
        ('Шпалы',r'^шпал'),
        ('Профили резиновые',r'^профил.*резин'),
        ('Кабели оптические',r'^кабел.*оптическ'),
        ('Трубки термоусаживаемые',r'^трубк.*(?:термоусаж|тут)'),
        ('Деформационные швы',r'^деформационн.*шов'),
        ('Железобетонные конструкции',r'^балк.*бетон|^блок лежня'),
        ('Сигнальные гирлянды',r'^гирлянд.*(?:сигнальн|светодиодн)'),
        ('Водоотводные изделия и комплектующие',r'лоток|лотка|трап|водоотвод|^кронштейн'),
        ('Трубы и комплектующие',r'^труб|^муфт|^кольц|^заглуш|^отвод|^переход'),
    ]
    for title,pattern in rules:
        if all(re.search(pattern,x) for x in text):
            section=' '.join(sections).lower()
            return title+' контактной сети' if title=='Опоры' and re.search(r'контак(?:т)?н',section) else title
    if len(sections)==1:
        section=next(iter(sections))
        if re.search(r'контак(?:т)?н.*сет',section,re.I):
            return 'Арматура и комплектующие контактной сети'
        if 'видеонаблюдение' in section.lower():
            return 'Оборудование и комплектующие видеонаблюдения'
        return 'Материалы и оборудование — '+section
    return 'Материалы и комплектующие'


def analyze(data, overrides=None, zone_override='', manifest=None, reference=None, pdfs=(), enrich_addresses=True, region_override=''):
    try:
        book=load_workbook(BytesIO(data),data_only=True)
    except Exception as error:
        raise ValueError('Не удалось открыть Excel. Проверьте, что это исправный файл .xlsx, сохраненный в Excel.') from error
    aliases={
        'number':('номер по порядку','номер п п','п п','пп'),
        'resource':('наименование ресурса затрат в соответствии с проектной','наименование ресурса затрат'),
        'supplier':('наименования производителя поставщика','наименование производителя поставщика'),
        'kpp':('кпп организации','кпп'), 'inn':('инн организации','инн'),
        'warehouse':('расположения склада','населенный пункт склада'),
    }
    labels={'number':'№ п/п','resource':'Наименование ресурса','supplier':'Наименование поставщика','kpp':'КПП','inn':'ИНН','warehouse':'Расположение склада'}
    def columns_for(row):
        columns={}
        for key,terms in aliases.items():
            for cell in row:
                value=norm(cell.value)
                if any(value==term if key in ('number','resource') else term in value for term in terms) or (key=='resource' and value.startswith(terms[0])):
                    columns[key]=cell.column
                    break
        return columns
    best=None
    for sheet in book:
        for row in sheet.iter_rows(max_row=min(sheet.max_row,60)):
            columns=columns_for(row)
            if best is None or len(columns)>len(best[2]):
                best=(sheet,row,columns)
            if len(columns)==len(aliases):
                break
        if len(columns)==len(aliases):
            break
    if best is None or len(best[2])!=len(aliases):
        missing=[label for key,label in labels.items() if not best or key not in best[2]]
        raise ValueError('В Excel не найдены обязательные графы КАЦ: '+', '.join(missing)+'. Проверьте строку заголовков и наличие данных поставщиков.')
    sheet,header,columns=best
    region=''
    zone=''
    object_name=''
    object_address=''
    for row in sheet.iter_rows(max_row=header[0].row-1):
        for cell in row:
            value=norm(cell.value)
            if 'наименование субъекта российской федерации' in value:
                region=region_of(sheet.cell(cell.row,cell.column+1).value)
            if 'ценовая зона субъекта' in value:
                zone=clean(sheet.cell(cell.row,cell.column+1).value)
            if 'адрес объекта' in value or 'адрес строительства' in value or 'местоположение объекта' in value:
                object_address=clean(sheet.cell(cell.row,cell.column+1).value) or object_address
            if 'наименование объекта' in value and cell.row>1:
                object_name=clean(sheet.cell(cell.row-1,cell.column).value) or object_name
    if region_override:
        region=region_of(region_override)
        if not region:
            raise ValueError('Выберите регион строительства из справочника.')
    zone=zone_override or zone
    if not object_name:
        object_name=clean(sheet['A6'].value)
    region_source='Регион указан в КАЦ.' if region else ''
    if region_override:
        region_source='Регион выбран пользователем для старой формы КАЦ.'
    options=zone_catalog().get(region,[])
    if not zone and len(options)==1:
        zone=str(options[0]['number'])
    zone_number=re.fullmatch(r'\s*(\d+)\s*',zone) or re.search(r'(?i)\b(\d+)\s*(?:-?я|-?ая)?\s*зон',zone) or re.search(r'(?i)зон[аы]?\s*(?:№\s*)?(\d+)',zone)
    if zone_number and options and any(str(item['number'])==zone_number.group(1) for item in options):
        zone=zone_number.group(1)
    elif options and zone:
        zone=''
    zone_required=bool(region and len(options)>1 and not zone)
    resolved_address=object_address
    records = defaultdict(list)
    known_addresses=reference_addresses(reference)
    warnings = []
    warehouses = {}
    overrides = overrides or {}
    section=''
    for row in range(header[0].row+1, sheet.max_row+1):
        get = lambda key: clean(sheet.cell(row,columns[key]).value)
        number = get('number')
        match = re.fullmatch(r'(\d+)\.(\d+)', number.replace(',','.'))
        if not match or not get('supplier'):
            if number.lower().startswith('раздел'):
                section=re.sub(r'^Раздел\s*\d+[.\s-]*','',number,flags=re.I).split('_')[0].strip()
            continue
        warehouse = get('warehouse')
        inn, kpp, name = get('inn'), get('kpp'), get('supplier')
        matched = matching_records(inn,kpp,warehouse,manifest)
        addresses = {s.get('legal_address') for s in matched if s.get('legal_address')}
        warehouses_found = {s.get('warehouse_address') for s in matched if s.get('warehouse_address')}
        legal_address = next(iter(addresses)) if len(addresses)==1 else ''
        if not legal_address:
            legal_candidates={s.get('legal_address') for _,s in manifest_suppliers(manifest) if s.get('inn')==inn and (not kpp or s.get('kpp')==kpp) and s.get('legal_address')}
            if len(legal_candidates)==1:
                legal_address=next(iter(legal_candidates))
        if not legal_address:
            legal_address=confirmed_reference_address(known_addresses.get((inn,kpp),set()),warehouse)
        if not warehouse and len(warehouses_found)==1:
            warehouse=next(iter(warehouses_found))
        supplier_region=region_of(warehouse)
        source=''
        if warehouse and region and not supplier_region:
            registry_address,registry_note=legal_address_result(inn,kpp)
            hint=region_of(registry_address)
            candidates=settlement_regions(warehouse,hint) if hint else ()
            if {region_of(candidate) for candidate in candidates}=={hint} and hint:
                supplier_region=hint
                source=f'Регион предположен по реквизитам организации и справочнику адресов: {hint}. Расположение склада требует подтверждения.'
                if registry_note:
                    source+=' '+registry_note
                if source not in warnings: warnings.append(f'{name}: {source}')
        supplier_zone=warehouse_zone(warehouse,supplier_region) if supplier_region else ''
        # Distinguish identically named settlements in different regions, and unresolved locations of different suppliers.
        address_key=norm(warehouse)
        key='|'.join((address_key,supplier_region,supplier_zone))
        if not supplier_region:
            key+='|'+(inn or norm(name))+'|'+kpp
        status=overrides.get(key,locality(warehouse,region,zone,supplier_region,supplier_zone))
        if status not in ('local','foreign','unknown'):
            raise ValueError('Некорректный статус склада.')
        reason=''
        if status=='unknown':
            if not warehouse:
                reason='В КАЦ отсутствует населённый пункт склада.'
            elif not region:
                reason='Не удалось определить регион строительства из КАЦ.'
            elif not supplier_region:
                reason='По указанному населённому пункту не удалось однозначно определить субъект РФ. Уточните регион или расположение склада.'
            elif not zone:
                reason='Для региона строительства нужно выбрать ценовую зону.'
            else:
                reason='Не удалось сопоставить населённый пункт со справочником ценовых зон.'
        entry=warehouses.setdefault(key,{'key':key,'name':warehouse or 'Склад не указан','status':status,'reason':reason,'source':source,'region':supplier_region,'zone':supplier_zone,'suppliers':[]})
        if name not in entry['suppliers']:
            entry['suppliers'].append(name)
        identity = (inn or norm(name),kpp,key)
        records[match.group(1)].append({'resource':get('resource'),'section':section,'supplier':name,'inn':inn,'kpp':kpp,'warehouse':warehouse,'warehouse_region':supplier_region,'warehouse_zone':supplier_zone,'legal_address':legal_address,'status':status,'identity':identity,'selected':bool(sheet.cell(row,columns['resource']).font.bold),'row':row})
    if not records:
        raise ValueError("Графы найдены, но не обнаружены предложения поставщиков. Проверьте номера позиций (например, 1.1) и заполнение наименований поставщиков.")
    if not region:
        warnings.append("В КАЦ не указан регион строительства. Выберите регион или загрузите конечный КАЦ.")
    if zone_required:
        warnings.append('В КАЦ отсутствует или неверно указана ценовая зона региона с несколькими зонами. Уточните её в исходном КАЦ или выберите из списка.')
    groups = {}
    for number, offers in records.items():
        selected = [o for o in offers if o['selected']]
        if len(selected)!=1:
            warnings.append(f'Ресурс {number}: выбранный поставщик определяется неоднозначно.')
            continue
        if any(o['status']=='unknown' for o in offers):
            warnings.append(f'Ресурс {number}: необходимо уточнить местность склада.')
        if not any(o['status']=='foreign' for o in offers):
            continue
        key = (tuple(sorted(set(o['identity'] for o in offers))), selected[0]['identity'])
        if key not in groups:
            groups[key] = {'first_row':offers[0]['row'],'resources':[], 'sections':[], 'resource_sections':[], 'offers':offers, 'selected':selected[0]['supplier']}
        groups[key]['resources'].append(offers[0]['resource'])
        groups[key]['resource_sections'].append(offers[0]['section'])
        if offers[0]['section'] and offers[0]['section'] not in groups[key]['sections']:
            groups[key]['sections'].append(offers[0]['section'])
    if not enrich_addresses:
        return {'objectName':object_name,'regionSource':region_source,'objectAddress':resolved_address,'zoneRequired':zone_required,'region':region,'zone':zone,'zoneOptions':zone_catalog().get(region,[]),'resourceCount':len(records),'warehouses':list(warehouses.values()),'groups':list(groups.values()),'warnings':warnings,'suppliers':[o for offers in records.values() for o in offers]}
    groups=dict(sorted(groups.items(),key=lambda item:item[1]['first_row']))
    direct=pdf_addresses(pdfs,[o for group in groups.values() for o in group['offers'] if not o.get('legal_address')]) if pdfs else {}
    for group in groups.values():
        group['title']=group_name(group['resources'],group['sections'])
        for offer in group['offers']:
            if not offer.get('legal_address'):
                offer['legal_address']=direct.get((offer['inn'],offer['kpp']),'')
            if not offer.get('legal_address'):
                offer['legal_address'],note=legal_address_result(offer['inn'],offer['kpp'])
                if note:
                    warning=f"{offer['supplier']} (ИНН {offer['inn']}, КПП {offer['kpp']}): {note}"
                    if warning not in warnings: warnings.append(warning)
            offer['legal_address']=format_address(offer.get('legal_address',''))
    missing={(o['inn'],o['kpp'],o['supplier']) for group in groups.values() for o in group['offers'] if not o.get('legal_address')}
    warnings.extend(f'{name} (ИНН {inn}): полный адрес не подтверждён; указан склад.' for inn,kpp,name in sorted(missing))
    return {'objectName':object_name,'regionSource':region_source,'objectAddress':resolved_address,'zoneRequired':zone_required,'region':region,'zone':zone,'zoneOptions':zone_catalog().get(region,[]),'resourceCount':len(records),'warehouses':list(warehouses.values()),'groups':list(groups.values()),'warnings':warnings,
            'suppliers':[o for offers in records.values() for o in offers]}


def format_address(value):
    value=re.sub(r'^\s*\d{6}(?=\s|,)\s*[,]?\s*','',clean(value))
    value=' '.join(value.split())
    # Normalize all-capital address tokens while preserving house suffixes and abbreviations.
    abbreviations={'РФ','Г.О.','ГО','М.О.','МО','Р-Н','СНТ','ДНТ','ТСН','ЖК','МКР','ПГТ'}
    def normalize_token(match):
        word=match.group(0)
        if word.upper() in abbreviations:
            return word.upper()
        if word.isupper() and len(word)>1:
            return '-'.join(part.capitalize() for part in word.split('-'))
        return word
    value=re.sub(r'[А-ЯЁа-яё]+(?:-[А-ЯЁа-яё]+)*',normalize_token,value)
    value=re.sub(r'(?i)\b(?:г|ул|д|к|стр|пом|кв|оф|обл)\s*\.\s*',lambda m:m.group(0).strip().lower().rstrip('.')+'. ',value)
    value=re.sub(r'(?i)\b(?:г|ул|д|к|стр|пом|кв|оф|обл)(?=\s|,)\s*',lambda m:m.group(0).strip().lower()+'. ',value)
    value=re.sub(r'(?i)\b(?:город)\s+', 'г. ',value)
    value=re.sub(r'(?i)\b(?:улица)\s+', 'ул. ',value)
    value=re.sub(r'(?i)\b(?:дом)\s*(?=\d)', 'д. ',value)
    value=re.sub(r'(?i)\b(область|край|район|муниципальный|округ|корпус|помещение|офис|литера|этаж|строение)\b',lambda m:m.group(0).lower(),value)
    value=re.sub(r'\s*,\s*',', ',value)
    value=re.sub(r'\s{2,}',' ',value).strip(' ,')
    return value


def supplier_quotes(value):
    def normalize(match):
        prefix, organization = match.groups()
        organization=organization.strip().strip('«»"“”„').strip()
        organization=re.sub(r'[«»"“”„]+', '', organization).strip()
        return prefix+' «'+organization+'»' if organization else prefix
    result=re.sub(r'^(.*?)(?:\s*[«"“„])(.*)$',normalize,value)
    return result


def replace_letter_text(body, old, new):
    if not new or old==new:
        return
    for paragraph in body.iter(qn('w:p')):
        nodes=list(paragraph.iter(qn('w:t')))
        combined=''.join(node.text or '' for node in nodes)
        start=combined.find(old)
        if start<0:
            continue
        end=start+len(old)
        offset=0
        inserted=False
        for node in nodes:
            content=node.text or ''
            stop=offset+len(content)
            if offset<end and stop>start:
                left=content[:max(0,start-offset)]
                right=content[max(0,end-offset):]
                node.text=left+(new if not inserted else '')+right
                inserted=True
            offset=stop


def word(result, letter=None):
    if letter is None:
        import os
        private_template=Path(os.getenv('APPROVAL_DATA_DIR','/data'))/'letter-template-private.docx'
        letter=(private_template if private_template.is_file() else Path(__file__).with_name('letter-template.docx')).read_bytes()
    doc=Document()
    sec=doc.sections[0]
    sec.page_width,sec.page_height=Cm(21),Cm(29.7)
    sec.left_margin,sec.right_margin,sec.top_margin,sec.bottom_margin=Cm(2),Cm(1.5),Cm(2.25),Cm(1.25)
    sec.header_distance=Cm(1.25)
    sec.footer_distance=Cm(.47)
    sec.top_margin=Cm(2.25)
    sec.different_first_page_header_footer=False
    assets=Path(__file__).parent
    for header,image_name,width in (
        (sec.header,'letterhead-continuation.png',17.5),
    ):
        paragraph=header.paragraphs[0]
        paragraph.alignment=WD_ALIGN_PARAGRAPH.RIGHT
        paragraph.paragraph_format.space_after=Pt(0)
        paragraph.add_run().add_picture(str(assets/image_name),width=Cm(width))
    footer=sec.footer.paragraphs[0]
    footer.alignment=WD_ALIGN_PARAGRAPH.RIGHT
    field=OxmlElement('w:fldSimple')
    field.set(qn('w:instr'),'PAGE')
    footer._p.append(field)
    normal=doc.styles['Normal']
    normal.font.name='Times New Roman'
    normal.font.size=Pt(10)
    # Narrow rotated identifiers and proportional widths based on supplied letter.
    widths=[.86,5.0,3.15,.81,.81,3.7,3.17]
    def make_table(first):
        table=doc.add_table(rows=0,cols=7)
        table.style='Table Grid'
        tblw=table._tbl.tblPr.find(qn('w:tblW'))
        tblw.set(qn('w:type'),'dxa')
        tblw.set(qn('w:w'),str(round(sum(widths)*567)))
        margins=OxmlElement('w:tblCellMar')
        for side in ('top','bottom','left','right'):
            margin=OxmlElement('w:'+side)
            margin.set(qn('w:w'),'45')
            margin.set(qn('w:type'),'dxa')
            margins.append(margin)
        table._tbl.tblPr.append(margins)
        borders=OxmlElement('w:tblBorders')
        for side in ('top','left','bottom','right','insideH','insideV'):
            border=OxmlElement('w:'+side)
            border.set(qn('w:val'),'single')
            border.set(qn('w:sz'),'4')
            border.set(qn('w:color'),'000000')
            borders.append(border)
        table._tbl.tblPr.append(borders)
        table.autofit=False
        for c,w in zip(table.columns,widths): c.width=Cm(w)
        if first:
            add_row(table,HEADERS,False)
            for cell in table.rows[0].cells:
                cell.paragraphs[0].alignment=1
                for run in cell.paragraphs[0].runs: run.bold=False
        add_row(table,[str(i) for i in range(1,8)],not first)
        return table
    def add_row(table,values,header=False):
        row=table.add_row()
        for column,(cell,value,w) in enumerate(zip(row.cells,values,widths)):
            cell.width=Cm(w)
            cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p=cell.paragraphs[0]
            p.paragraph_format.space_after=Pt(0)
            p.paragraph_format.space_before=Pt(0)
            p.paragraph_format.line_spacing=1
            if column==1 and not header and ':\n' in value:
                title,materials=value.split('\n',1)
                title_run=p.add_run(title+'\n')
                title_run.bold=True
                title_run.font.name='Times New Roman'
                title_run.font.size=Pt(10)
                r=p.add_run(materials)
            else:
                r=p.add_run(value)
            r.bold=False
            r.font.name='Times New Roman'
            r.font.size=Pt(10)
            p.alignment=WD_ALIGN_PARAGRAPH.CENTER
            if column in (3,4) and not header and not (len(value)==1 and value.isdigit()):
                direction=OxmlElement('w:textDirection')
                direction.set(qn('w:val'),'btLr')
                cell._tc.get_or_add_tcPr().append(direction)
                cell._tc.get_or_add_tcPr().append(OxmlElement('w:noWrap'))
            if column==1 and not header and value not in HEADERS and '\n' in value:
                p.alignment=WD_ALIGN_PARAGRAPH.LEFT
        if not header and len(values[4])>=10 and values[4].isdigit():
            row.height=Pt(max(58,len(values[4])*5.1+8))
            row.height_rule=WD_ROW_HEIGHT_RULE.AT_LEAST
        trpr=row._tr.get_or_add_trPr()
        trpr.append(OxmlElement('w:cantSplit'))
        if header: trpr.append(OxmlElement('w:tblHeader'))
        return row
    font_path=next((str(p) for p in (Path('/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf'),Path('C:/Windows/Fonts/times.ttf')) if p.exists()),None)
    font=ImageFont.truetype(font_path,20) if font_path else None

    def line_count(text,width):
        capacity=(width*28.35-6)*2
        lines=0
        for line in text.splitlines() or ['']:
            current=''
            for token in line.split():
                proposed=(current+' '+token).strip()
                size=font.getlength(proposed) if font else len(proposed)*10
                if current and size>capacity:
                    lines+=1
                    current=token
                else:
                    current=proposed
                size=font.getlength(current) if font else len(current)*10
                if size>capacity:
                    extra=int(size//capacity)
                    lines+=extra
                    current=''
            lines+=1 if current or not line else 0
        return max(1,lines)

    def address_text(offer):
        legal=offer['legal_address']
        warehouse=format_address(offer['warehouse'])
        return legal.rstrip(' /')+'/\n'+warehouse if legal and warehouse else (legal or warehouse)

    def material_text(group,resources,continuation=False,offset=0):
        if len(group['resources'])==1:
            return resources[0]
        title=group.get('title','') or 'Материалы и комплектующие'
        if continuation:
            title+=' (продолжение)'
        result=[title+':']
        # Keep the entire technical name; shorten only an exactly repeated generic prefix.
        all_resources=group['resources']
        first_words=[x.split()[0].casefold() for x in all_resources if x.split()]
        shared_prefix=first_words[0] if first_words and len(set(first_words))==1 else ''
        allowed={'опора','шпала','профиль','кабель','трубка','балка','гирлянда'}
        previous_section=None
        multi_section=len(group['sections'])>1
        for position,resource in enumerate(resources):
            section=group['resource_sections'][offset+position]
            if multi_section and section and section!=previous_section:
                result.append(section.rstrip(':')+':')
                previous_section=section
            resource=' '.join(resource.split())
            if shared_prefix in allowed and resource.casefold().startswith(shared_prefix+' ') and shared_prefix in title.casefold():
                resource=resource[len(shared_prefix):].strip()
            result.append('- '+resource.rstrip(';')+';')
        return '\n'.join(result)

    def block_height(group,resources,continuation=False,offset=0):
        material=material_text(group,resources,continuation,offset)
        material_height=11.6*line_count(material,widths[1])+6
        supplier_height=0
        for offer in group['offers']:
            supplier_height+=max(58,len(offer['inn'])*5.1+8,
                10.8*line_count(offer['supplier'],widths[2])+4,
                10.8*line_count(address_text(offer),widths[5])+4)
        return max(material_height,supplier_height,11.6*line_count(group['selected'],widths[6])+6)+4

    if not letter:
        sec.different_first_page_header_footer=True
        first_header=sec.first_page_header.paragraphs[0]
        first_header.alignment=WD_ALIGN_PARAGRAPH.RIGHT
        first_header.add_run().add_picture(str(assets/'letterhead-first.png'),width=Cm(17.5))
        def letter_paragraph(value, alignment=WD_ALIGN_PARAGRAPH.JUSTIFY, bold=False):
            paragraph=doc.add_paragraph()
            paragraph.alignment=alignment
            paragraph.paragraph_format.space_after=Pt(10)
            paragraph.paragraph_format.line_spacing=1.15
            run=paragraph.add_run(value)
            run.font.name='Times New Roman'
            run.font.size=Pt(12)
            run.bold=bold
            return paragraph
        letter_paragraph('Исх. № __________    от __________', WD_ALIGN_PARAGRAPH.LEFT)
        letter_paragraph('Заказчику: __________________________', WD_ALIGN_PARAGRAPH.RIGHT)
        letter_paragraph('О согласовании поставщиков материалов и оборудования', WD_ALIGN_PARAGRAPH.LEFT, True)
        letter_paragraph('По объекту: '+(result.get('objectName') or '__________________________'))
        letter_paragraph('В рамках подготовки сметной документации выполнен конъюнктурный анализ цен на материальные ресурсы и оборудование. Просим согласовать поставщиков ресурсов, отсутствующих на территории строительства.')
        letter_paragraph('Ведомость составлена на основании результатов конъюнктурного анализа цен с учетом региона строительства и расположения складов поставщиков. Для определения транспортных затрат учитывается доставка материальных ресурсов и оборудования до объекта строительства.')
        doc.add_page_break()
    title=doc.add_paragraph("Ведомость отсутствующих на территории строительства поставщиков ресурсов")
    title.alignment=WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.keep_with_next=True
    title.paragraph_format.space_after=Pt(6)
    table=make_table(True)
    first=True
    remaining=650

    def new_page():
        nonlocal table,first,remaining
        first=False
        doc.add_page_break()
        table=make_table(False)
        remaining=704

    def render_block(index,group,resources,continuation,offset):
        start=len(table.rows)
        for i,offer in enumerate(group['offers']):
            row=add_row(table,[str(index) if i==0 else '', material_text(group,resources,continuation,offset) if i==0 else '',
                supplier_quotes(offer['supplier']),offer['kpp'],offer['inn'],address_text(offer),supplier_quotes(group['selected']) if i==0 else ''])
            if i<len(group['offers'])-1:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        paragraph.paragraph_format.keep_with_next=True
        if len(group['offers'])>1:
            for column in (0,1,6):
                cell=table.cell(start,column).merge(table.cell(len(table.rows)-1,column))
                for paragraph in list(cell.paragraphs)[1:]:
                    if not paragraph.text:
                        paragraph._element.getparent().remove(paragraph._element)
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.keep_with_next=False

    for index,group in enumerate(result['groups'],1):
        resources=list(group['resources'])
        continuation=False
        offset=0
        while resources:
            full_height=block_height(group,resources,continuation,offset)
            if full_height<=remaining:
                chunk=resources
            elif full_height<=704 and len(table.rows)>(2 if first else 1):
                new_page()
                continue
            else:
                chunk=[]
                for resource in resources:
                    candidate=chunk+[resource]
                    if block_height(group,candidate,continuation,offset)>remaining:
                        break
                    chunk=candidate
                if not chunk and len(table.rows)>(2 if first else 1):
                    new_page()
                    continue
                if not chunk:
                    chunk=[resources[0]]
            render_block(index,group,chunk,continuation,offset)
            remaining-=block_height(group,chunk,continuation,offset)
            resources=resources[len(chunk):]
            offset+=len(chunk)
            continuation=True
            if resources:
                new_page()
    if not letter:
        doc.add_page_break()
        letter_paragraph('Прошу направить в адрес АО «Кузбассдорфондпроект» согласования по вышеперечисленным поставщикам материальных ресурсов и оборудования в кратчайшие сроки.')
        letter_paragraph('Приложения:',bold=True)
        letter_paragraph('1. Ведомость отсутствующих на территории строительства поставщиков ресурсов.\n2. Конъюнктурный анализ цен.\n3. Прайс-листы и транспортные схемы (при наличии).')
        letter_paragraph('Главный инженер проекта                         __________________',WD_ALIGN_PARAGRAPH.LEFT)
        letter_paragraph('Исполнитель: __________________',WD_ALIGN_PARAGRAPH.LEFT)
    if letter:
        from copy import deepcopy
        source=Document(BytesIO(letter))
        body=source._element.body
        items=list(body)
        caption=next((i for i,e in enumerate(items) if 'Ведомость отсутствующих на территории строительства поставщиков ресурсов' in ''.join(e.itertext())),None)
        if caption is None:
            raise ValueError('В образце письма отсутствует название ведомости.')
        tables=[i for i,e in enumerate(items) if i>caption and e.tag==qn('w:tbl') and len(e.findall('./'+qn('w:tblGrid')+'/'+qn('w:gridCol')))==7]
        if not tables:
            raise ValueError('В образце письма отсутствует таблица из семи граф.')
        start,end=tables[0],tables[-1]
        for item in items[start:end+1]:
            body.remove(item)
        anchor=items[end+1]
        for item in list(doc._element.body)[1:-1]:
            anchor.addprevious(deepcopy(item))
        # Preserve the source letter and explicitly start its closing text on a new sheet.
        closing=next((e for e in items[end+1:] if e.tag==qn('w:p') and ''.join(e.xpath('.//w:t/text()')).strip()),None)
        if closing is not None:
            ppr=closing.get_or_add_pPr()
            ppr.append(OxmlElement('w:pageBreakBefore'))
        if result.get('objectName'):
            for element in items[:start]+items[end+1:]:
                replace_letter_text(element,'[ОБЪЕКТ]',result['objectName'])
        doc=source
    output=BytesIO()
    doc.save(output)
    return output.getvalue()


def approved_pdf(data, suppliers, role, name, manifest=None):
    reader=PdfReader(BytesIO(data))
    writer=PdfWriter()
    existing=added=skipped=local=0
    texts=[page.extract_text() or '' for page in reader.pages]
    def matches(text):
        return {s['identity'] for s in suppliers if s['inn'] and re.search(r'(?<!\d)'+re.escape(s['inn'])+r'(?!\d)',text)}
    all_ids=set().union(*(matches(t) for t in texts))
    digest=hashlib.sha256(data).hexdigest()
    linked=[s for sha,s in manifest_suppliers(manifest) if sha==digest]
    linked_ids={o['identity'] for o in suppliers for s in linked
                if s.get('inn')==o['inn'] and (not o['kpp'] or s.get('kpp')==o['kpp'])
                and s.get('warehouse_address') and (norm(o['warehouse']) in norm(s['warehouse_address']) or norm(s['warehouse_address']) in norm(o['warehouse']))}
    if linked:
        all_ids=linked_ids

    foreign={s['identity'] for s in suppliers if s['status']=='foreign'}
    local_ids={s['identity'] for s in suppliers if s['status']=='local'}
    font_file=next((p for p in [Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),Path('C:/Windows/Fonts/arial.ttf')] if p.exists()),None)
    if font_file: pdfmetrics.registerFont(TTFont('Approval',str(font_file)))
    rendered=pdfium.PdfDocument(data)
    for i,(page,text) in enumerate(zip(reader.pages,texts)):
        if 'согласовано' in norm(text) or 'согласованно' in norm(text):
            existing+=1
        else:
            ids=linked_ids if linked else (matches(text) or all_ids)
            # A PDF with ambiguous supplier or an occupied footer is left for review.
            if len(ids)==1 and ids <= local_ids:
                local+=1
            elif len(ids)==1 and ids <= foreign and font_file and page.rotation==0 and page.mediabox.left==0 and page.mediabox.bottom==0:
                width,height=float(page.mediabox.width),float(page.mediabox.height)
                image=rendered[i].render(scale=1).to_pil().convert('L')
                band=image.crop((20,max(0,image.height-85),image.width-20,image.height-15))
                occupied=sum(band.histogram()[:225]) > 10
                if not occupied:
                    buffer=BytesIO()
                    c=canvas.Canvas(buffer,pagesize=(width,height))
                    c.setFont('Approval',10)
                    c.drawString(35,65,'Согласовано:')
                    c.drawString(35,49,role[:100])
                    c.drawString(35,30,'________________________ '+name[:60])
                    c.save()
                    page.merge_page(PdfReader(buffer).pages[0])
                    added+=1
                else: skipped+=1
            else: skipped+=1
        writer.add_page(page)
    output=BytesIO()
    writer.write(output)
    rendered.close()
    return output.getvalue(),{'pages':len(texts),'existing':existing,'added':added,'review':skipped,'local':local}


def generate(data, pdfs, overrides, zone, role, name, manifest=None, reference=None, mode="combined", letter=None, region_override=""):
    result=analyze(data,overrides,zone,manifest,reference,pdfs,enrich_addresses=mode!="marks",region_override=region_override)
    if not result['region']:
        raise ValueError('В КАЦ не указан регион строительства. Выберите регион и повторите проверку.')
    if result.get('zoneRequired'):
        raise ValueError('В КАЦ не указана ценовая зона региона с несколькими зонами. Уточните её и повторите проверку.')
    doc=word(result,letter) if mode!="marks" else None
    archive=BytesIO()
    report=[]
    with ZipFile(archive,'w',ZIP_DEFLATED) as z:
        if doc is not None:
            z.writestr('Согласование поставщиков.docx',doc)
        for index,(filename,pdf) in enumerate(pdfs,1):
            try:
                output,stats=approved_pdf(pdf,result['suppliers'],role,name,manifest)
                z.writestr(f'{index:03d} - {Path(filename).name}',output)
                report.append({'name':filename,**stats})
            except Exception as error:
                report.append({'name':filename,'error':str(error)})
        import json
        z.writestr('Отчет.json',json.dumps({'pdf':report,'warnings':result['warnings']},ensure_ascii=False,indent=2))
    return result,doc,archive.getvalue(),report
