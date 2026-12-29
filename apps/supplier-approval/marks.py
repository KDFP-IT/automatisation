import cv2
import numpy as np
from pathlib import Path
import pypdfium2 as pdfium
cv2.setNumThreads(1)
LABEL=cv2.imread(str(Path(__file__).with_name('approval-label.png')),0)
SERIF=cv2.imread(str(Path(__file__).with_name('approval-serif.png')),0)
def upright_score(gray):
    ratio=850/gray.shape[1]
    small=cv2.resize(gray,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_AREA)
    best=0
    for source, scale in [(LABEL,x) for x in (1,.96,1.04,.92,1.08,.88,.84,.8,.76,.72,.68,1.12)]+[(SERIF,x) for x in (1.07,1.03,1.11,.99)]:
        t=cv2.resize(source,(round(173*scale),round(53*scale)),interpolation=cv2.INTER_AREA)
        if small.shape[0]<len(t):continue
        val=cv2.minMaxLoc(cv2.matchTemplate(small,t,cv2.TM_CCOEFF_NORMED))[1]
        best=max(best,val)
        if best>.63:break
    return best

def score(gray):
    # A scan may contain rotated pixels even when the PDF rotation is zero.
    best=upright_score(gray)
    if best>=.62:
        return best
    for turns in (2,1,3):
        rotated=np.rot90(gray,turns)
        # Screen at half resolution, confirm the full three lines at normal size.
        ratio=425/rotated.shape[1]
        small=cv2.resize(rotated,None,fx=ratio,fy=ratio,interpolation=cv2.INTER_AREA)
        if small.shape[0]<32:
            continue
        if any(cv2.minMaxLoc(cv2.matchTemplate(
                small,cv2.resize(template,(width,round(width*53/173)),interpolation=cv2.INTER_AREA),
                cv2.TM_CCOEFF_NORMED))[1]>.41
                for template,widths in ((LABEL,(87,80,73,66,59,94)),(SERIF,(92,86,96))) for width in widths):
            best=max(best,upright_score(rotated))
            if best>=.62:
                break
    return best


import hashlib
import re
from io import BytesIO
from functools import lru_cache
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from pypdf import PdfReader, PdfWriter

for font in ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf','C:/Windows/Fonts/arial.ttf'):
    if Path(font).exists():
        pdfmetrics.registerFont(TTFont('Approval',font))
        break

def words(value):
    return re.findall(r'[а-яa-z0-9]+',str(value or '').casefold().replace('ё','е'))

def warehouses(rows):
    return {r['identity'] for r in rows}

def valid_company_inn(value):
    weights=(2,4,10,3,5,9,4,6,8)
    return bool(re.fullmatch(r'[0-9]{10}',value)) and len(set(value))>1 and (
        sum(int(x)*w for x,w in zip(value,weights))%11%10==int(value[-1]))

def company(value):
    return ' '.join(x for x in words(value) if x not in {'ооо','ао','пао','зао','ип'})

def resolve(rows, linked, text, filename):
    # The legal address alone never identifies the warehouse.
    inns={str(s.get('inn')) for s in linked if s.get('inn')}
    known={r['inn'] for r in rows if r['inn']}
    found=known.intersection(re.findall(r'(?<!\d)(?:\d{10}|\d{12})(?!\d)',text))
    if len(inns)==1 and not inns & known:
        inn=next(iter(inns))
        # Never substitute a buyer's INN for a known vendor.
        names={company(s.get('supplier')) for s in linked}
        if (valid_company_inn(inn) and not found and names and '' not in names and
                rows and all(r['inn'] for r in rows) and
                not any(company(r.get('supplier')) in names for r in rows)):
            return 'outside',f'ИНН {inn} отсутствует в КАЦ. КП оставлено без отметки'
        return 'unknown','ИНН из КП не найден в КАЦ. Проверьте реквизиты'
    keys=inns & known or found
    if len(keys)!=1 or len(inns)>1:
        return 'unknown','Нет однозначного ИНН в КАЦ и КП'
    inn=next(iter(keys))
    candidates=[r for r in rows if r['inn']==inn]
    docs=[s for s in linked if s.get('inn')==inn or not s.get('inn')]
    kpps={s['kpp'] for s in docs if s.get('kpp')}
    exact=[r for r in candidates if r['kpp'] in kpps]
    reason='ИНН и КПП' if exact else 'ИНН'
    if len(kpps)>1:return 'unknown','Разные КПП в одном документе'
    if exact:
        candidates=exact
    elif kpps and any(r['kpp'] for r in candidates):
        proof=set(re.findall(r'(?<!\d)\d{9}(?!\d)',text))
        exact=[r for r in candidates if r['kpp'] in proof]
        if exact:
            candidates=exact
            reason='КПП из текста PDF'
        elif (len(warehouses(candidates))==1 and valid_company_inn(inn)
              and all(company(d.get('supplier'))==company(candidates[0].get('supplier')) and
                      company(d.get('supplier')) for d in docs)
              and all(not d.get('warehouse_address') for d in docs)):
            reason=f"ИНН и название совпали, один склад. КПП в КП {next(iter(kpps))}, в КАЦ {candidates[0]['kpp']}"
        else:
            return 'unknown','КПП отличается от КАЦ. Уточните склад'
    addresses=[set(words(s['warehouse_address'])) for s in docs if s.get('warehouse_address')]
    if addresses:
        matched=[]
        for r in candidates:
            tokens={x for x in words(r['warehouse']) if len(x)>3}
            tokens-=set(words('область край район город село поселок деревня улица республика округ'))
            if tokens and all(tokens & a for a in addresses):
                matched.append(r)
        if not matched:
            from approval import region_of, warehouse_zone
            row=candidates[0]
            region=row.get('warehouse_region')
            zone=str(row.get('warehouse_zone') or '')
            if (len(warehouses(candidates))==1 and region and zone and
                all(region_of(d['warehouse_address'])==region and
                    warehouse_zone(d['warehouse_address'],region)==zone
                    for d in docs if d.get('warehouse_address'))):
                return row['status'],f"Адреса различаются, совпадают регион и зона {zone} · {row['warehouse']}"
            return 'unknown','Адрес склада расходится с КАЦ'
        candidates=matched
    if len(warehouses(candidates))>1:
        code=r'(?<![а-яa-z])(?:ткр\s*\d+(?:\.\d+)?|пос|подд|оос)(?![а-яa-z0-9])'
        codes=lambda v:{x.replace(' ','') for x in re.findall(code,v.lower())}
        sections=[r for r in candidates if codes(r.get('heading','')) & codes(filename)]
        if sections:
            candidates=sections
            reason+=' и раздел КАЦ'
        if len(warehouses(candidates))>1:
            terms=set(words(text))
            materials=[r for r in candidates if len({w for w in words(r['resource']) if len(w)>=4} & terms)>=3]
            if materials:
                candidates=materials
                reason+=' и материалы КП'
    if len(warehouses(candidates))!=1:
        return 'unknown','Несколько складов. Проверьте раздел и материалы'
    row=candidates[0]
    return row['status'],reason+' · '+row['warehouse']

def block(role,name):
    first,comma,second=role.partition(',')
    lines=['Согласовано:',first.strip()+comma,(second.strip()+'  ' if second.strip() else '')+'_________________ '+name.strip()]
    size=min(10,4650/max(pdfmetrics.stringWidth(s,'Approval',1) for s in lines))
    if size<8 or not first.strip():
        raise ValueError('Уточните или сократите должность и ФИО')
    return lines,size,int(max(pdfmetrics.stringWidth(s,'Approval',size) for s in lines))+5

def locate(gray,width,height,length,position):
    # Search all blank bands, including beside short footers.
    if length+20>width or height<60:return
    # Retain thin table rules and light stamps. Ignore isolated scan noise only.
    ink=(gray<235).astype(np.uint8)
    _,labels,stats,_=cv2.connectedComponentsWithStats(ink)
    # Preserve long faint rules and small dark marks, ignore pale paper grain.
    area=stats[:,cv2.CC_STAT_AREA]
    dark=np.bincount(labels[gray<225],minlength=len(stats))>0
    span=np.maximum(stats[:,cv2.CC_STAT_WIDTH],stats[:,cv2.CC_STAT_HEIGHT])
    keep=(area>=4) & (dark | (area>=30) | (span>=10))
    keep[0]=False
    mask=cv2.dilate(keep[labels].astype(np.uint8),np.ones((5,5),np.uint8))
    sx,sy=gray.shape[1]/width,gray.shape[0]/height
    # Coordinates are measured from the top of the original visible page.
    height_needed=38
    last=int(height)-height_needed-6
    if isinstance(position,dict):
        x,y=position.get('x'),position.get('y')
        if not all(type(v) in (float,int) and 0<=v<=1 for v in (x,y)):
            return None
        x=max(10,min(int(width)-length-10,round(x*width-length/2)))
        y=max(6,min(last,round(y*height-height_needed/2)))
        area=mask[int(y*sy):int(np.ceil((y+height_needed)*sy)),int(x*sx):int(np.ceil((x+length)*sx))]
        return None if area.any() else (x,y)
    bands={'bottom':range(last,int(height*.67)-1,-1),
           'top':range(6,int(height*.33)-height_needed+1),
           'middle':range(int(height*.33),int(height*.67)-height_needed+1)}
    order=('bottom','top') if position=='auto' else (position,)
    right=int(width)-length-10
    preferred=min(58,right)
    totals=[]
    for x in dict.fromkeys([preferred,10,right,*range(10,right,12)]):
        counts=np.count_nonzero(mask[:,int(x*sx):int(np.ceil((x+length)*sx))],axis=1)
        totals.append((x,np.cumsum(np.r_[0,counts])))
    for band in order:
        for y in bands.get(band,()):
            a,b=int(y*sy),int(np.ceil((y+height_needed)*sy))
            for x,total in totals:
                if total[b]==total[a]:
                    return x,y


def label(page,spot,lines,size):
    if page.rotation:page.transfer_rotation_to_content()
    box=page.cropbox
    buf=BytesIO()
    c=canvas.Canvas(buf,pagesize=(float(box.width),float(box.height)))
    c.setFont('Approval',size)
    for i,line in enumerate(lines):
        c.drawString(spot[0]+2,float(box.height)-spot[1]-11-12*i,line)
    c.save()
    page.merge_translated_page(PdfReader(buf).pages[0],float(box.left),float(box.bottom))

@lru_cache(maxsize=24)
def printed_template(role, name, scale):
    # Rasterize the same typeface and spacing as the export. Omit the signature
    # line so handwriting over the line does not hide the customer's job title.
    lines,size,_=block(role,name)
    buf=BytesIO()
    c=canvas.Canvas(buf,pagesize=(135,40))
    c.setFont('Approval',size)
    for i,line in enumerate(lines):
        c.drawString(2,29-12*i,line)
    c.save()
    with pdfium.PdfDocument(buf.getvalue()) as doc:
        return np.asarray(doc[0].render(scale=scale,grayscale=True).to_pil()).copy()


def printed_score(gray,role,name,scale):
    if not role.strip() or not name.strip():
        return 0
    try:
        template=printed_template(role,name,round(scale,3))
    except ValueError:
        return 0
    if min(gray.shape)<max(template.shape) or min(template.shape)<12:
        return 0
    best=0
    for turns in (0,2,1,3):
        value=cv2.minMaxLoc(cv2.matchTemplate(gray,np.rot90(template,turns),
                                              cv2.TM_CCOEFF_NORMED))[1]
        best=max(best,value)
        if best>=.62:
            break
    return best


def process(data,suppliers,role,name,manifest=None,filename='',choice=None,preview=False):
    from approval import manifest_suppliers
    choice=choice or {}
    digest=hashlib.sha256(data).hexdigest()
    linked=[s for sha,s in manifest_suppliers(manifest) if sha==digest]
    reader=PdfReader(BytesIO(data))
    writer=None if preview else PdfWriter(clone_from=reader)
    texts=[p.extract_text() or '' for p in reader.pages]
    text='\n'.join(texts)
    status,reason=resolve(suppliers,linked,text,filename)
    metadata=next((d for d in (manifest or {}).get('documents',[]) if d.get('sha256')==digest and d.get('ocr_attempted')), {})
    ocr_attempted=bool(metadata)
    source='scan' if ocr_attempted and linked else 'saved' if linked else 'text' if status!='unknown' else 'unresolved'
    if not linked and status=='unknown' and not ocr_attempted and suppliers:
        from requisites import recognize
        found=recognize(data,suppliers,filename,text,len(texts))
        if found:
            status,reason=resolve(suppliers,[found],text,filename)
            source='scan'
        ocr_attempted=True
    if metadata.get('information'):
        status,reason,source='information','Уведомление о смене юридического адреса. Отметка не требуется','document'
    elif metadata.get('evidence') and linked and not metadata.get('model_used'):
        reason=metadata['evidence']+' · '+reason
        source='evidence'
    elif metadata.get('model_used') and linked:
        source='model'
        reason='Реквизиты уточнены моделью · '+reason
    elif source=='scan':
        reason='Реквизиты распознаны на скане · '+reason
    elif ocr_attempted and not linked and source=='unresolved':
        reason='Не удалось однозначно распознать реквизиты на скане · '+reason
    if status=='unknown' and metadata.get('diagnostic'):
        reason+=' · '+metadata['diagnostic']
    if metadata.get('model_state')=='unavailable' and status=='unknown':
        reason+=' · Модель недоступна, требуется проверка'
    stats=dict(modelState=metadata.get('model_state',''),pages=len(texts),existing=0,added=0,review=0,local=0,skipped=0,status=status,reason=reason,requisiteSource=source,details=[])
    signed=bool(re.search(rb'/ByteRange\s*\[',data))
    with pdfium.PdfDocument(data) as rendered:
        for i,(page,text) in enumerate(zip(reader.pages,texts)):
            action=choice.get('action','auto')
            why=reason
            plain=' '.join(words(text))
            roles=['управления городского развития',' '.join(words(role))]
            # A supplier's own approval heading alone is not the customer's block.
            compact=plain.replace(' ','')
            existing=any(r and re.search(r'согласованн?о.{0,150}'+re.escape(r.replace(' ','')),compact)
                         for r in roles)
            point=None
            if not existing:
                p=rendered[i]
                w,h=p.get_size()
                if min(w,h)<50 or max(w,h)/min(w,h)>10:raise ValueError('Нестандартные размеры страницы')
                gray=np.asarray(p.render(scale=min(1.6,2200/max(w,h))).to_pil().convert('L'))
                confidence=printed_score(gray,role,name,min(1.6,2200/max(w,h)))
                if confidence<.62:
                    confidence=max(confidence,score(gray))
                existing=confidence>=.62
            if existing:
                key,why='existing','Уже есть блок согласования'
            elif action=='skip':
                key,why='skipped','Пропущено вручную'
            elif status in ('outside','information') and action!='include':
                key='skipped'
            elif status=='local' and action!='include':
                key='local'
            elif signed:
                key,why='review','Электронная подпись. Оригинал сохранён'
            elif status!='foreign' and action!='include':
                key='review'
            elif confidence>=.55:
                key,why='review','Возможна существующая отметка'
            else:
                lines,size,length=block(role,name)
                manual=choice.get('placements',{}).get(str(i+1))
                position=manual if manual is not None else choice.get('position','auto')
                point=locate(gray,w,h,length,position)
                if point:
                    key='added'
                    why='Положение выбрано вручную' if manual else 'Место найдено'
                    if not preview:label(writer.pages[i],point,lines,size)
                else:
                    key='review'
                    why=('Выбранное место занято. Укажите свободную область.' if manual else
                         'Нет свободного места для блока. Выберите место в предпросмотре.')
            stats[key]+=1
            stats['details'].append(dict(page=i+1,state=key,message=why,point=point))
    if preview or not stats['added']:return data,stats
    output=BytesIO()
    writer.write(output)
    return output.getvalue(),stats

