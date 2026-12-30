"""LibreOffice rendering and fail-closed release gate for the KDFP skill.

prepare never publishes DOCX. release requires automatic checks AND a complete
visual review bound to the exact candidate and PDF hashes.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import signal
import time
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile
from PIL import Image, UnidentifiedImageError
import check_pd as core

CATEGORIES = ['титулы', 'стили', 'шрифты', 'текст', 'рисунки_и_подписи',
              'таблицы_и_заливки', 'информация_об_исполнителе', 'колонтитулы_и_оглавление']


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


LARGE_DOCX = 128 * 1024 * 1024


def libreoffice_source(source, folder, check_cancel=None):
    # LibreOffice adds the caption prefix when updating a Word REF with \t.
    # Its rendering copy uses the same cached number Word displays.
    modified = {}
    with ZipFile(source) as archive:
        if b"_KdfpRef" in archive.read(core.MAIN):
            tree = core.read(archive, core.MAIN)
            fields = core.xp(tree, ".//w:fldSimple[contains(@w:instr,'REF _KdfpRef')]")
            for field in fields:
                for run in list(field):
                    field.addprevious(run)
                field.getparent().remove(field)
            if fields:
                modified[core.MAIN] = core.serialize(tree)

        if source.stat().st_size >= LARGE_DOCX:
            # Keep raster proportions and physical size in the rendering copy.
            for entry in archive.infolist():
                if not entry.filename.startswith("word/media/") or entry.file_size < 256 * 1024:
                    continue
                if Path(entry.filename).suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                    continue
                if check_cancel is not None:
                    check_cancel()
                try:
                    with Image.open(io.BytesIO(archive.read(entry))) as image:
                        if getattr(image, "is_animated", False) or image.getexif().get(274, 1) != 1:
                            continue
                        width, height = image.size
                        if max(width, height) <= 2000:
                            continue
                        dpi = image.info.get("dpi", (96, 96))
                        image.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
                        options = {"dpi": (dpi[0] * image.width / width, dpi[1] * image.height / height)}
                        if image.info.get("icc_profile"):
                            options["icc_profile"] = image.info["icc_profile"]
                        data = io.BytesIO()
                        image.save(data, format=image.format, **options)
                        if data.tell() < entry.file_size:
                            modified[entry.filename] = data.getvalue()
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                    continue

        if not modified:
            return source
        path = folder / source.name
        core.write_package(archive, path, modified)
        return path


def render(soffice, source, output, profile, check_cancel=None):
    output.mkdir(parents=True, exist_ok=True)
    profile.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=profile.parent) as temp:
        rendering_source = libreoffice_source(source, Path(temp), check_cancel)
        timeout = 900 if source.stat().st_size >= LARGE_DOCX else 300
        command = [soffice, '-env:UserInstallation='+profile.resolve().as_uri(),
                   '--headless', '--nologo', '--nodefault', '--nofirststartwizard',
                   '--convert-to', 'pdf:writer_pdf_Export', '--outdir', str(output.resolve()),
                   str(rendering_source.resolve())]
        if check_cancel is not None:
            check_cancel()
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=os.name == "posix") as process:
            try:
                deadline = time.monotonic() + timeout
                while True:
                    if check_cancel is not None:
                        check_cancel()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        _, stderr = process.communicate(timeout=min(0.5, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException:
                if os.name == "posix":
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                elif process.poll() is None:
                    process.kill()
                process.communicate()
                raise
            returncode = process.returncode
    pdf = output / (source.stem+'.pdf')
    if returncode or not pdf.is_file() or pdf.stat().st_size == 0:
        raise RuntimeError('LibreOffice не создал PDF: '+stderr.decode('utf-8',errors='replace')[-1000:])
    return pdf


def norm(text):
    return ''.join(text.split()).casefold()


def pdf_checks(pdf_path, candidate, check_cancel=None, inspect_pages=None):
    import pdfplumber
    errors = []
    with pdfplumber.open(pdf_path) as pdf:
        texts = []
        for page in pdf.pages:
            if check_cancel is not None:
                check_cancel()
            texts.append(norm(page.extract_text() or ''))
        # Match complete company block endpoints, excluding incidental TOC entries.
        starts = [i for i,t in enumerate(texts) if norm('Настоящий проект разработан') in t]
        ends = [i for i,t in enumerate(texts) if norm('E-mail: mail@kdfp.ru') in t]
        if len(starts)!=1 or len(ends)!=1 or starts[0]!=ends[0]:
            errors.append('Информация об исполнителе не помещается на одной странице или не распознана')
        with ZipFile(candidate) as z:
            tree=core.read(z,core.MAIN)
            tables=core.xp(tree,'./w:body/w:tbl')[:2]
            for index,table in enumerate(tables):
                dates=[core.plain(p) for p in core.xp(table,'.//w:p') if 'КЕМЕРОВО' in core.title(p)]
                if len(dates)!=1 or len(texts)<=index or norm(dates[0]) not in texts[index]:
                    errors.append(f'Титульная страница {index+1}: город и год не на своём листе')
            if len(texts)<2 or norm('Заказчик:') not in texts[1]:
                errors.append('Титульный лист не распознан на странице 2')
            for p in core.xp(tree,'./w:body/w:p'):
                if core.style(p)!='CtrlAltR' or not core.plain(p).strip():
                    continue
                before=core.neighbor(p,-1)
                while core.empty_p(before):before=core.neighbor(before,-1)
                if core.xp(p,'.//w:drawing|.//w:pict') or before is None or not core.xp(before,'.//w:drawing|.//w:pict'):
                    errors.append('Подпись не находится после рисунка: '+core.plain(p)[:80])
        for i,page in enumerate(pdf.pages):
            if check_cancel is not None:
                check_cancel()
            if any(c['x0'] < -1 or c['x1'] > page.width+1 or c['top'] < -1 or c['bottom'] > page.height+1 for c in page.chars):
                errors.append(f'Текст выходит за границы листа {i+1}')
        if inspect_pages is not None:
            inspect_pages(pdf.pages)
        return {'pages':len(pdf.pages),'errors':errors,
                'fonts':sorted({c['fontname'] for p in pdf.pages for c in p.chars})}


def prepare(args):
    out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    status={'версия':core.VERSION,'готово':False,'результат':None,'ошибки':[]}
    try:
        executable=args.soffice or shutil.which('soffice') or shutil.which('libreoffice')
        if not executable or not Path(executable).is_file():
            raise RuntimeError('LibreOffice отсутствует. Укажите установленный soffice через --soffice. DOCX не выпущен.')
        import pdfplumber  # dependency failure blocks preparation before mutation
        work=out/'internal';work.mkdir()
        findings,candidate=core.checks(args.input.resolve(strict=True),work,'fix',args.stage)
        if candidate is None:raise RuntimeError('Исправленная копия не создана')
        # Never expose the internal draft as a downloadable result in stdout.
        with contextlib.redirect_stdout(io.StringIO()):
            core.report(work,args.input,'fix',args.stage,findings,candidate)
        pdf=render(executable,candidate,work/'pdf',work/'lo-profile')
        template_pdf=render(executable,core.TEMPLATE,work/'template-pdf',work/'lo-template-profile')
        automatic=pdf_checks(pdf,candidate)
        review={key:{'passed':False,'evidence':''} for key in CATEGORIES}
        unresolved=[{'rule':f.rule,'where':f.where,'before':f.before,'expected':f.expected}
                    for f in findings if f.status in ('нужно решение','не проверено','ошибка','можно исправить')]
        state={'candidate':str(candidate.relative_to(out)),'candidate_sha256':digest(candidate),
               'pdf':str(pdf.relative_to(out)),'pdf_sha256':digest(pdf),
               'template_pdf':str(template_pdf.relative_to(out)),'template_pdf_sha256':digest(template_pdf),
               'automatic':automatic,'unresolved':unresolved}
        write(out/'state.json',state)
        write(out/'review.json',{'candidate_sha256':state['candidate_sha256'],
              'pdf_sha256':state['pdf_sha256'],'reviewed_pages':[], 'checks':review,
              'resolutions':[{'index':i,'passed':False,'evidence':''} for i in range(len(unresolved))]})
        status['ошибки']=automatic['errors']
        status['следующий_шаг']='Проверить все страницы PDF и шаблон; заполнить review.json фактическими результатами. Затем release.'
    except Exception as exc:
        status['ошибки']=[str(exc)]
    write(out/'Статус.json',status)
    print(json.dumps(status,ensure_ascii=False))
    return 2 if status['ошибки'] else 0


def release(args):
    out=args.out.resolve()
    status={'версия':core.VERSION,'готово':False,'результат':None,'ошибки':[]}
    try:
        state=json.loads((out/'state.json').read_text(encoding='utf-8'))
        review=json.loads((out/'review.json').read_text(encoding='utf-8'))
        paths={}
        for key in ('candidate','pdf','template_pdf'):
            path=(out/state[key]).resolve()
            if not path.is_relative_to(out) or digest(path)!=state[key+'_sha256']:
                raise ValueError('Файл изменился после проверки: '+key)
            paths[key]=path
        if any(review.get(k)!=state[k] for k in ('candidate_sha256','pdf_sha256')):
            raise ValueError('Визуальная проверка относится к другой версии')
        automatic=pdf_checks(paths['pdf'],paths['candidate'])
        if automatic['errors']:raise ValueError('; '.join(automatic['errors']))
        if sorted(review.get('reviewed_pages',[])) != list(range(1,automatic['pages']+1)):
            raise ValueError('Проверены не все страницы')
        for key in CATEGORIES:
            entry=review.get('checks',{}).get(key,{})
            if entry.get('passed') is not True or not str(entry.get('evidence','')).strip():
                raise ValueError('Не пройдена проверка: '+key)
        resolutions=review.get('resolutions',[])
        if sorted(x.get('index',-1) for x in resolutions)!=list(range(len(state['unresolved']))):
            raise ValueError('Не разобраны все замечания обработчика')
        if any(x.get('passed') is not True or not str(x.get('evidence','')).strip() for x in resolutions):
            raise ValueError('Остались неподтверждённые замечания')
        with ZipFile(paths['candidate']) as z,ZipFile(core.TEMPLATE) as t:
            if z.read(core.STYLES)!=t.read(core.STYLES):raise ValueError('Каталог стилей не совпадает с шаблоном')
        destination=out/'ПД — проверено.docx'
        shutil.copyfile(paths['candidate'],destination)
        status.update({'готово':True,'результат':str(destination),'sha256':digest(destination)})
    except Exception as exc:
        status['ошибки']=[str(exc)]
    write(out/'Статус.json',status)
    print(json.dumps(status,ensure_ascii=False))
    return 0 if status['готово'] else 2


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('prepare');p.add_argument('input',type=Path);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--soffice');p.add_argument('--stage',choices=tuple(core.EXPERTISE_STAGES))
    p=sub.add_parser('release');p.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    sys.exit(prepare(args) if args.command=='prepare' else release(args))
