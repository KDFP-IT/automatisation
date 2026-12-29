"""Run with python -m unittest test_marks inside the supplier service image with sources mounted."""
import unittest
from io import BytesIO

from pypdf import PdfReader, PdfWriter

from approval import archive_name
from marks import process, resolve


class MarkTests(unittest.TestCase):
    def test_scanned_inn_needs_valid_digits_and_corroboration(self):
        from requisites import select_record, valid_inn
        rows=[
            dict(inn='4205233532', kpp='420501001', supplier='ООО ГДК'),
            dict(inn='2308273205', kpp='231101001', supplier='ООО Пример'),
        ]
        self.assertTrue(valid_inn('4205233532'))
        self.assertFalse(valid_inn('4205233533'))
        self.assertEqual(select_record('ИНН/КПП 4205233532/420501001',rows,'КП ГДК.pdf')['kpp'],'420501001')
        self.assertIsNone(select_record('ИНН 4205233533',rows,'КП ГДК.pdf'))
        text='ИНН 4205233532\nИНН 2308273205'
        self.assertIsNone(select_record(text,rows,'КП.pdf'))
        self.assertEqual(select_record(text,rows,'КП ГДК.pdf')['inn'],'4205233532')

    def test_model_requisites_require_matching_supplier(self):
        from requisite_model import parse_answer
        from requisites import validate_model_record
        rows=[dict(inn='4205233532', kpp='420501001', supplier='ООО ГДК')]
        record=parse_answer('```json\n{"supplier":"ООО ГДК","inn":"4205233532","kpp":"420501001","warehouse_address":""}\n```')
        self.assertEqual(validate_model_record(record,rows)['inn'],'4205233532')
        self.assertIsNone(validate_model_record(dict(record,supplier='Другая организация'),rows))
        self.assertIsNone(validate_model_record(dict(record,inn='4205233533'),rows))
        self.assertIsNone(validate_model_record(dict(record,kpp='1234'),rows))
        self.assertIsNone(parse_answer('Нет данных'))

    def test_model_only_for_unresolved_scan(self):
        from unittest.mock import patch
        from requisites import prepare
        writer=PdfWriter()
        writer.add_blank_page(595,842)
        stream=BytesIO()
        writer.write(stream)
        raw=stream.getvalue()
        rows=[dict(inn='4205233532', kpp='420501001', supplier='ООО ГДК',
                   identity='warehouse', warehouse='Кемерово', status='local')]
        record=dict(inn='4205233532',kpp='420501001',supplier='ООО ГДК',warehouse_address='')
        with patch('requisites.recognize',return_value=None), patch('requisite_model.RequisiteModel.read',return_value=(record,'answered')) as model:
            result=prepare([('КП.pdf',raw)],rows,{})
            self.assertTrue(result['documents'][0]['model_used'])
            self.assertEqual(result['documents'][0]['suppliers'],[record])
            model.assert_called_once()
        with patch('requisites.recognize',return_value=record), patch('requisite_model.RequisiteModel.read') as model:
            result=prepare([('КП.pdf',raw)],rows,{})
            self.assertEqual(result['documents'][0]['suppliers'],[record])
            model.assert_not_called()
        with patch('requisites.recognize',return_value=None), patch('requisite_model.RequisiteModel.read',return_value=(None,'unavailable')):
            result=prepare([('КП.pdf',raw)],rows,{})
            self.assertEqual(result['documents'][0]['model_state'],'unavailable')
            self.assertEqual(result['documents'][0]['suppliers'],[])

    def test_extra_evidence_and_exclusions(self):
        from requisites import extra_evidence
        rows=[dict(inn='5404082738', supplier='ООО Поставщик',sites=['https://test.example/'])]
        text='Поставщик: Общество с ограниченной ответственностью «Поставщик», ИНН 5404082738, КПП 540401001\nПокупатель ИНН 4205235988'
        self.assertEqual(extra_evidence(text,'счет.pdf',rows)['suppliers'][0]['inn'],'5404082738')
        self.assertFalse(extra_evidence('Покупатель ИНН 4205235988','счет.pdf',rows))
        self.assertFalse(extra_evidence('Поставщик','КП Поставщик.pdf',rows))
        self.assertFalse(extra_evidence('www.other-test.example','КП Поставщик.pdf',rows))
        self.assertTrue(extra_evidence('www.test.example','КП Поставщик.pdf',rows)['suppliers'])
        notice='Информируем об изменении юридического адреса'
        self.assertTrue(extra_evidence(notice,'письмо.pdf',rows)['information'])
        self.assertFalse(extra_evidence(notice+' Коммерческое предложение','письмо.pdf',rows))
        outside=extra_evidence('Компания «Сибирь» ИНН 4205215558','счет.pdf',rows)
        self.assertEqual(resolve(rows,outside['suppliers'],'','')[0],'outside')

    def test_written_pages_and_repeat(self):
        writer = PdfWriter()
        for rotation in (0, 90, 180, 270):
            writer.add_blank_page(595, 842).rotate(rotation)
        stream = BytesIO()
        writer.write(stream)
        def run(data):
            return process(data, [], 'Заместитель Главы города, начальник управления городского развития',
                           'А. А. Пример', choice={'action': 'include', 'position': 'middle'})
        output, stats = run(stream.getvalue())
        self.assertEqual(stats['added'], 4)
        for page in PdfReader(BytesIO(output)).pages:
            self.assertIn('А. А. Пример', page.extract_text())
        repeated, stats = run(output)
        self.assertEqual(stats['existing'], 4)
        self.assertEqual(repeated, output)

    def test_rotated_scan_not_just_heading(self):
        import numpy as np
        import cv2
        from marks import LABEL, score
        scan = np.full((1200, 850), 255, dtype=np.uint8)
        pattern = cv2.resize(LABEL, (173, 53), interpolation=cv2.INTER_AREA)
        scan[970:987, 80:253] = pattern[:17]
        self.assertLess(score(scan), .55)
        scan[970:1023, 80:253] = pattern
        for turns in range(4):
            self.assertGreaterEqual(score(np.rot90(scan, turns)), .62)

    def test_thin_table_rules_and_lower_right_space(self):
        import numpy as np
        from marks import locate
        scan = np.full((842, 595), 255, dtype=np.uint8)
        scan[420:842:24, :] = 100
        scan[768:, 274:] = 255
        x,y = locate(scan, 595, 842, 300, 'auto')
        self.assertGreaterEqual(x, 274)
        self.assertGreaterEqual(y, 768)
        scan[420:842:24, :] = 100
        self.assertIsNone(locate(scan, 595, 842, 300, 'bottom'))
        self.assertLess(locate(scan,595,842,300,'auto')[1],280)
        scan[:300,:]=100
        self.assertIsNone(locate(scan,595,842,300,'auto'))
        self.assertIsNone(locate(scan,595,842,300,{'x':.5,'y':.2}))
        self.assertEqual(locate(scan,595,842,300,{'x':.5,'y':.42}),(148,335))

    def test_spaced_customer_role_in_text(self):
        from reportlab.pdfgen.canvas import Canvas
        stream = BytesIO()
        c = Canvas(stream)
        c.setFont('Approval', 10)
        c.drawString(40, 80, 'С о г л а с о в а н о   начальник управ ления городского развития')
        c.showPage()
        c.save()
        data = stream.getvalue()
        output, stats = process(data, [], 'Начальник управления', 'И. Пример',
                                choice={'action': 'include'})
        self.assertEqual(stats['existing'], 1)
        self.assertEqual(output, data)

    def test_export_after_scanning(self):
        import numpy as np
        import pypdfium2 as pdfium
        from marks import printed_score
        role = 'Заместитель Главы города, начальник управления городского развития'
        name = 'А. А. Пример'
        writer = PdfWriter()
        writer.add_blank_page(595,842)
        buf = BytesIO()
        writer.write(buf)
        output,stats = process(buf.getvalue(), [], role, name, choice={'action':'include'})
        self.assertEqual(stats['added'], 1)
        with pdfium.PdfDocument(output) as doc:
            scan = np.asarray(doc[0].render(scale=1.6,grayscale=True).to_pil()).copy()
        for turns in range(4):
            self.assertGreaterEqual(printed_score(np.rot90(scan,turns),role,name,1.6),.62)

    def test_region_hint_does_not_authorize_printing_or_call_fns(self):
        from unittest.mock import patch
        import address_lookup as lookup
        import approval
        import json
        inn,kpp='1234567890','123456789'
        region='Кемеровская область - Кузбасс'
        def party(qc,region=region,code=kpp):
            return dict(data=dict(inn=inn,kpp=code,address=dict(
                value='Непроверенный адрес',data=dict(qc=qc,region_with_type=region))))
        self.addCleanup(lookup._party.cache_clear)
        with patch.dict('os.environ',DADATA_API_KEY='test'), patch.object(
                lookup.urllib.request,'urlopen') as request, patch.object(
                approval,'settlement_regions',return_value=(region,)) as places, patch.object(
                lookup,'fns_address',side_effect=AssertionError):
            for rows in ([party('1')],[party(1)]):
                lookup._party.cache_clear()
                request.return_value.__enter__.return_value.read.return_value=json.dumps(dict(suggestions=rows))
                hint=approval.warehouse_hint('п. Дмитриевка',inn,kpp)
                self.assertEqual(hint,'кемеровская область')
                self.assertEqual(approval.warehouse_zone('п. Дмитриевка',hint),'1')
                self.assertEqual(lookup.dadata_address(inn,kpp),'')
            for rows in ([party(3)],[party(1,code='000000000')],
                         [party(1),party(1,'Томская область')],[party(1,'')]):
                lookup._party.cache_clear()
                request.return_value.__enter__.return_value.read.return_value=json.dumps(dict(suggestions=rows))
                self.assertFalse(approval.warehouse_hint('п. Дмитриевка',inn,kpp))
            lookup._party.cache_clear()
            request.return_value.__enter__.return_value.read.return_value=json.dumps(dict(suggestions=[party(0)]))
            self.assertTrue(lookup.dadata_address(inn,kpp))
            for candidates in ((),('Томская область',),(region,'Томская область')):
                places.return_value=candidates
                self.assertFalse(approval.warehouse_hint('п. Дмитриевка',inn,kpp))

    def test_ambiguous_price_zone_requires_review(self):
        import approval
        from unittest.mock import patch
        region='новосибирская область'
        with patch.object(approval,'company_region',return_value=region), patch.object(
                approval,'settlement_regions',return_value=(region,)):
            place='п. Берёзки'
            self.assertEqual(approval.warehouse_hint(place,'1234567890','123456789'),region)
            self.assertEqual(approval.locality(place,region,'1',region),'unknown')
            self.assertEqual(approval.warehouse_zone('Новосибирск, Купино',region),'')
            self.assertEqual(approval.locality('Купино',region,'1',region),'foreign')

    def test_warehouse(self):
        vendor = dict(inn='1234567890', kpp='123456789')
        rows = [dict(**vendor, identity=(vendor['inn'], vendor['kpp'], place),
                     status=status, warehouse=place, heading=code, resource=material)
                for place,status,code,material in [
                    ('Кемерово','local','ТКР9.1','Кабель силовой медный'),
                    ('Новосибирск','foreign','ТКР4','Опора контактной сети')]]
        self.assertEqual(resolve(rows,[vendor],'','КП.pdf')[0],'unknown')
        self.assertEqual(resolve(rows,[vendor],'','КП ТКР4.pdf')[0],'foreign')
        self.assertEqual(resolve(rows,[{}],'1234567890 Кабель силовой медный','КП.pdf')[0],'local')
        self.assertEqual(resolve(rows,[dict(vendor,kpp='999999999')],'','КП ТКР4.pdf')[0],'unknown')

    def test_paths(self):
        used=set()
        self.assertEqual(archive_name('../Раздел/КП.pdf',used),'Раздел/КП.pdf')
        self.assertEqual(archive_name('Раздел/КП.pdf',used),'Раздел/КП (2).pdf')
        self.assertEqual(archive_name('Другой/КП.pdf',used),'Другой/КП.pdf')

    def test_conflicting_registration(self):
        row=dict(inn='2308273205', kpp='231101001', supplier='ООО «Пример»',
                 warehouse='г Краснодар', identity=('a','b','c'),status='foreign')
        doc=dict(inn=row['inn'], kpp='230801001', supplier='Пример')
        self.assertEqual(resolve([row],[doc],'','')[0],'foreign')
        self.assertEqual(resolve([row],[dict(doc,supplier='Другой')],'','')[0],'unknown')
        self.assertEqual(resolve([row],[dict(doc,inn='4205215558',supplier='Другой')],'','')[0],'outside')
        self.assertEqual(resolve([row],[dict(doc,inn='4205215559',supplier='Другой')],'','')[0],'unknown')

    def test_same_zone(self):
        row=dict(inn='4205295747', kpp='420501001', warehouse='Кемерово',
                 warehouse_region='кемеровская область',warehouse_zone='1',
                 identity=('a','b','c'),status='local')
        doc=dict(inn=row['inn'], kpp=row['kpp'], warehouse_address='Кемеровская область, поселок Пригородный')
        self.assertEqual(resolve([row],[doc],'','')[0],'local')
        self.assertEqual(resolve([row],[dict(doc,warehouse_address='Томск')],'','')[0],'unknown')
