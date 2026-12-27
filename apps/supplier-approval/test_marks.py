"""Run with python -m unittest test_marks inside the supplier service image with sources mounted."""
import unittest
from io import BytesIO

from pypdf import PdfReader, PdfWriter

from approval import archive_name
from marks import process, resolve


class MarkTests(unittest.TestCase):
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
