import os
import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock

from _fakes import make_conn, FakeRef
from oneCInteraction import Nomenclature, Characteristic, Property, ReadOnlyError, ValidationError, NotFoundError

EXIST = {"Code": "00001", "Name": "Існуючий", "uuidRef": FakeRef("e")}


def rows_for(d_map):
    """Query handler: first marker found in the query text wins."""
    def fn(s_text, d_params):
        for s_mark, l_rows in d_map.items():
            if s_mark in s_text:
                return l_rows
        return []
    return fn


def new_n(**kw):
    return Nomenclature("Мʼяч", "A-1", [], s_descriptionIn="опис", s_unitIn="шт.", **kw)


class CreateTestCase(unittest.TestCase):
    def test_read_only_blocks_before_1c(self):
        c = make_conn()
        with self.assertRaises(ReadOnlyError):
            c.nomenclature.create(new_n())
        self.assertEqual(c.c_v8.l_queries, [])

    def test_dry_run_reports_duplicate_and_missing_unit(self):
        c = make_conn(rows_for({"Артикул = &A": [EXIST]}))
        c.c_v8.Catalogs.КлассификаторЕдиницИзмерения.FindByDescription.return_value = FakeRef(b_empty=True)
        r = c.nomenclature.create(new_n(), b_dryRunIn=True)
        self.assertTrue(r.b_dry_run)
        self.assertEqual(len(r.l_errors), 2)
        self.assertEqual(r.d_resolved["existing"]["code"], "00001")
        self.assertEqual(r.d_fields["article"], "A-1")
        c.c_v8.Catalogs.Номенклатура.CreateItem.assert_not_called()

    def test_real_run_duplicate_raises_with_existing(self):
        c = make_conn(rows_for({"Артикул = &A": [EXIST]}), read_only=False)
        c.c_v8.found("КлассификаторЕдиницИзмерения")
        with self.assertRaises(ValidationError) as ctx:
            c.nomenclature.create(new_n())
        self.assertIn("00001", str(ctx.exception))
        self.assertEqual(ctx.exception.d_existing["code"], "00001")
        c.c_v8.Catalogs.Номенклатура.CreateItem.assert_not_called()

    def test_create_success_writes_and_properties(self):
        c = make_conn(rows_for({}), read_only=False)
        c.c_v8.found("КлассификаторЕдиницИзмерения")
        c.properties.write_batch = MagicMock(return_value=[])
        c.nomenclature.get = MagicMock(return_value="stored")
        n = new_n(l_propertiesIn=[Property("Колір", "Червоний")])
        self.assertEqual(c.nomenclature.create(n, b_createMissingPropertiesIn=True), "stored")
        c_item = c.c_v8.Catalogs.Номенклатура.CreateItem.return_value
        self.assertEqual((c_item.Наименование, c_item.Артикул), ("Мʼяч", "A-1"))
        c_item.Write.assert_called_once()
        c.properties.write_batch.assert_called_once()
        self.assertTrue(c.properties.write_batch.call_args.kwargs["b_createMissingIn"])


class UpdateTestCase(unittest.TestCase):
    def setUp(self):
        self.c = make_conn(rows_for({"Ссылка AS Ref": [{"Ref": FakeRef("p")}]}), read_only=False)
        self.obj = self.c.c_v8.Catalogs  # unused
        self.ref = FakeRef("p")
        o = MagicMock(Наименование="Старий", Артикул="A-1", Код="00001")
        self.ref.GetObject = lambda: o
        self.o = o
        self.c.nomenclature._product_ref = lambda s: self.ref

    def test_read_only(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().nomenclature.update("A-1", {"name": "x"})

    def test_unknown_field(self):
        with self.assertRaises(ValidationError):
            self.c.nomenclature.update("A-1", {"price": 1})

    def test_dry_run_diff_no_write(self):
        r = self.c.nomenclature.update("A-1", {"name": "Новий"}, b_dryRunIn=True)
        self.assertEqual(r.d_fields, {"name": {"was": "Старий", "now": "Новий"}})
        self.o.Write.assert_not_called()

    def test_real_update_writes_only_changed(self):
        r = self.c.nomenclature.update("A-1", {"name": "Новий", "article": "A-1"})
        self.assertEqual(list(r.d_fields), ["name"])
        self.assertEqual(self.o.Наименование, "Новий")
        self.o.Write.assert_called_once()


class PricesVarietyImageTestCase(unittest.TestCase):
    def conn(self, d_map=None):
        c = make_conn(rows_for(d_map or {}), read_only=False)
        c.c_v8.found("ТипыЦенНоменклатуры", "Валюты")
        ref = MagicMock()
        ref.IsEmpty.return_value = False
        c.nomenclature._product_ref = lambda s: ref
        return c

    def test_set_prices(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().nomenclature.set_prices("A", {"Розничная": 1})
        c = self.conn()
        r = c.nomenclature.set_prices("A", {"Розничная": 100}, b_dryRunIn=True)
        self.assertEqual(r.d_fields["prices"], {"Розничная": 100.0})
        c.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument.assert_not_called()
        with self.assertRaises(ValidationError):
            c.nomenclature.set_prices("A", {"Розничная": -1})
        r = c.nomenclature.set_prices("A", {"Розничная": 100})
        doc = c.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument.return_value
        doc.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Write)  # not posted
        self.assertFalse(r.b_posted)

    def test_set_prices_batch(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().nomenclature.set_prices_batch([{"code": "1", "prices": {"Розничная": 1}}])
        c = self.conn()
        c.nomenclature._price_target = lambda plan, code, var: (MagicMock(), None) if code != "bad" else (plan.l_errors.append("нема") or None, None)
        rows = c.nomenclature.set_prices_batch([{"code": "1", "prices": {"Розничная": 340, "Закупочная": 205.43}}, {"code": "bad", "prices": {"Розничная": 1}}, {"prices": {}}],
                                              b_dryRunIn=True)
        self.assertEqual([r["status"] for r in rows], ["dry_run", "error", "error"])
        self.assertEqual(rows[0]["prices"], {"Розничная": 340.0, "Закупочная": 205.43})
        c.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument.assert_not_called()
        rows = c.nomenclature.set_prices_batch([{"code": "1", "prices": {"Розничная": 340}}])
        self.assertEqual(rows[0]["status"], "ok")
        self.assertTrue(rows[0]["posted"])
        c.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument.return_value.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Posting)
        with self.assertRaises(ValidationError):
            c.nomenclature.set_prices_batch([])

    def test_add_variety(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().nomenclature.add_variety("A", [Characteristic("Розмір", "42")])
        c = self.conn({"ХарактеристикиНоменклатуры": [{"Code": "7"}]})
        r = c.nomenclature.add_variety("A", [Characteristic("Розмір", "42")], b_dryRunIn=True, b_createMissingValuesIn=True, b_reuseExistingIn=False)
        self.assertEqual(r.d_fields["name"], "42")
        self.assertIn("вже існує", r.l_errors[0])
        with self.assertRaises(ValidationError):
            c.nomenclature.add_variety("A", [])
        c2 = self.conn()
        c2.properties.write_batch = MagicMock()
        c2.nomenclature.add_variety("A", [{"name": "Розмір", "value": "42"}], {"Розничная": 5}, b_createMissingValuesIn=True)
        c2.c_v8.Catalogs.ХарактеристикиНоменклатуры.CreateItem.return_value.Write.assert_called_once()
        c2.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument.return_value.Write.assert_called_once_with(c2.c_v8.DocumentWriteMode.Posting)  # the price document is POSTED

    def test_attach_image(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().nomenclature.attach_image("A", "x.jpg")
        c = self.conn()
        with self.assertRaises(ValidationError):
            c.nomenclature.attach_image("A", "no_such.jpg")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "1.jpg")
            open(p, "wb").write(b"x")
            self.assertEqual(c.nomenclature.attach_image("A", p, b_dryRunIn=True).d_fields["file"], "1.jpg")
            c.c_v8.Catalogs.ХранилищеДополнительнойИнформации.CreateItem.assert_not_called()
            c.nomenclature.attach_image("A", p, b_mainIn=True)
            item = c.c_v8.Catalogs.ХранилищеДополнительнойИнформации.CreateItem.return_value
            self.assertEqual(item.Наименование, "1.jpg")
            item.Write.assert_called_once()


class SuggestAndGroupsAndCustomersTestCase(unittest.TestCase):
    def test_suggest_duplicates(self):
        c = make_conn([{"Code": "1", "Article": "A-1", "Name": "Футбольний мʼяч", "uuidRef": FakeRef()},
                       {"Code": "2", "Article": "B", "Name": "Рюкзак", "uuidRef": FakeRef()}])
        r = c.nomenclature.suggest_duplicates("Футбольний мʼяч Nike", "A-1")
        self.assertEqual([x["code"] for x in r], ["1"])
        self.assertEqual(c.nomenclature.suggest_duplicates("", ""), [])

    def test_groups_create(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().groups.create("Нова")
        c = make_conn(read_only=False)
        r = c.groups.create("Нова", b_dryRunIn=True)
        self.assertTrue(r.b_ok)
        c.c_v8.Catalogs.Номенклатура.CreateFolder.assert_not_called()
        c.groups.create("Нова")
        c.c_v8.Catalogs.Номенклатура.CreateFolder.return_value.Write.assert_called_once()
        d = make_conn([{"Ref": FakeRef()}], read_only=False)
        with self.assertRaises(ValidationError):
            d.groups.create("Нова")

    def test_customers_search(self):
        row = {"Code": "000001", "Name": "Іваненко", "Edrpou": "", "Inn": "", "Comment": "ID: 1\nPhone: +38 (067) 123-45-67", "uuidRef": FakeRef()}
        c = make_conn(rows_for({"ПОДОБНО \"%Phone:%\"": [row]}))
        r = c.customers.search("0671234567")
        self.assertEqual(r[0]["code"], "000001")
        with self.assertRaises(ValidationError):
            c.customers.search("  ")


if __name__ == "__main__":
    unittest.main()
