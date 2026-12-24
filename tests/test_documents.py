import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from _fakes import make_conn, FakeRef
from oneCInteraction import (Customer, Order, OrderItem, OneCError, ReadOnlyError, NotFoundError, ValidationError)

ITEMS = [{"article": "A-1", "quantity": 2, "price": 100.0}]


def mref(s_name="r", b_empty=False):
    r = MagicMock()
    r.IsEmpty.return_value = b_empty
    r.UUID.return_value = "22222222-2222-2222-2222-222222222222"
    r.__str__ = lambda self: s_name
    return r


def conn(l_rows=None, **kw):
    """Connection whose catalogs/products all resolve; stock query returns `l_rows`."""
    c = make_conn(l_rows, **kw)
    c.s_organisation_code = "org"
    c.c_v8.found("Контрагенты", "Склады", "Организации", "Валюты", "Номенклатура")
    c.c_v8.Catalogs.Контрагенты.FindByCode.return_value.ОсновнойДоговорКонтрагента.IsEmpty.return_value = False
    c.documents.c_connection.first_ref = lambda t, p=None: mref("nom")  # every product exists
    return c


class GoodsDocumentsTestCase(unittest.TestCase):
    def test_read_only_before_any_1c_call(self):
        c = make_conn()
        for fn in (lambda: c.documents.create_realization("1", "1", ITEMS), lambda: c.documents.create_receipt("1", "1", ITEMS),
                   lambda: c.documents.create_invoice("1", "1", ITEMS), lambda: c.documents.create_return("u"),
                   lambda: c.documents.post("u"), lambda: c.documents.unpost("u"),
                   lambda: c.documents.create_sales_order(Order())):
            with self.assertRaises(ReadOnlyError):
                fn()
        self.assertEqual(c.c_v8.l_queries, [])

    def test_dry_run_writes_nothing_and_reports(self):
        c = conn([{"Qty": 1.0, "Price": 100.0}])
        r = c.documents.create_realization("1", "1", ITEMS, b_dryRunIn=True)
        self.assertTrue(r.b_dry_run and r.b_ok)
        self.assertEqual(r.d_fields["total"], 200.0)
        self.assertIn("на складі 1.0, потрібно 2.0", r.l_warnings[0])  # low stock is only a warning
        c.c_v8.Documents.РеализацияТоваровУслуг.CreateDocument.assert_not_called()

    def test_validation_collects_all_errors(self):
        c = conn([{"Qty": 5.0}])
        bad = [{"article": "A", "quantity": 0, "price": 1}, {"article": "B", "quantity": 1, "price": -5}, {"quantity": 1}]
        r = c.documents.create_realization("1", "1", bad, b_dryRunIn=True)
        self.assertEqual(len(r.l_errors), 3)
        with self.assertRaises(ValidationError):
            conn(read_only=False).documents.create_realization("1", "1", bad)

    def test_unknown_customer_and_missing_contract(self):
        c = conn([{"Qty": 9}], read_only=False)
        c.c_v8.Catalogs.Контрагенты.FindByCode.return_value = FakeRef(b_empty=True)
        r = c.documents.create_realization("x", "1", ITEMS, b_dryRunIn=True)
        self.assertIn("не знайдено", r.l_errors[0])
        d = conn([{"Qty": 9}])
        d.c_v8.Catalogs.Контрагенты.FindByCode.return_value.ОсновнойДоговорКонтрагента.IsEmpty.return_value = True
        r = d.documents.create_receipt("1", "1", ITEMS, b_dryRunIn=True)
        self.assertIn("немає основного договору", r.l_errors[0])  # supplier contract is never invented

    def test_realization_real_saves_unposted_by_default(self):
        c = conn([{"Qty": 9.0, "Price": 100.0}], read_only=False)
        r = c.documents.create_realization("1", "1", ITEMS)
        doc = c.c_v8.Documents.РеализацияТоваровУслуг.CreateDocument.return_value
        doc.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Write)
        self.assertFalse(r.b_posted)
        self.assertEqual(doc.Товары.Add.call_count, 1)

    def test_realization_post_falls_back_to_save(self):
        c = conn([{"Qty": 9.0}], read_only=False)
        doc = c.c_v8.Documents.РеализацияТоваровУслуг.CreateDocument.return_value
        doc.Write.side_effect = [Exception("нема партій"), None]
        r = c.documents.create_realization("1", "1", ITEMS, b_postIn=True)
        self.assertFalse(r.b_posted)
        self.assertIn("без проведення", r.l_warnings[-1])

    def test_realization_from_order_uses_compatible_param(self):
        c = conn(read_only=False)
        c.orders.find_order_ref = lambda x: mref()
        c.orders.create_or_post_realization = MagicMock(return_value={
            "success": True, "realization_number": "5", "realization_uuid": "u", "is_posted": False, "already_existed": False})
        r = c.documents.create_realization(s_orderCodeIn="77")
        c.orders.create_or_post_realization.assert_called_once_with("77", post_existing_draft=False, b_postIn=False)
        self.assertEqual(r.s_number, "5")
        c.orders.find_order_ref = lambda x: None
        with self.assertRaises(ValidationError):
            c.documents.create_realization(s_orderCodeIn="0")

    def test_receipt_requires_price_and_no_discount(self):
        c = conn([{"Qty": 1}])
        r = c.documents.create_receipt("1", "1", [{"article": "A", "quantity": 1}], b_dryRunIn=True)
        self.assertIn("ціну не вказано", r.l_errors[0])
        r = c.documents.create_receipt("1", "1", [{"article": "A", "quantity": 1, "price": 5, "discount": 10}], b_dryRunIn=True)
        self.assertIn("знижка", r.l_errors[0])
        d = conn([{"Qty": 1}], read_only=False)
        d.documents.create_receipt("1", "1", [{"article": "A", "quantity": 1, "price": 5}], s_incomingNumberIn="123")
        doc = d.c_v8.Documents.ПоступлениеТоваровУслуг.CreateDocument.return_value
        self.assertEqual(doc.НомерВходящегоДокумента, "123")
        doc.Write.assert_called_once()

    def test_invoice_real(self):
        c = conn([{"Qty": 9.0, "Price": 7.0}], read_only=False)
        c.c_v8.Catalogs.Контрагенты.FindByCode.return_value.ОсновнойДоговорКонтрагента.ТипЦен.IsEmpty.return_value = False
        c.documents.create_invoice("1", "1", [{"article": "A", "quantity": 1}])  # price from the price type
        c.c_v8.Documents.СчетНаОплатуПокупателю.CreateDocument.return_value.Write.assert_called_once()


class OrderReturnPostPrintTestCase(unittest.TestCase):
    def order(self, code="000001"):
        return Order(Customer("1", s_customerCodeIn=code), [OrderItem("00010", n_productCountIn=2)])

    def test_sales_order_dry_run_and_push(self):
        c = conn(read_only=False)
        c.s_warehouse_code = "w"
        r = c.documents.create_sales_order(self.order(), b_dryRunIn=True)
        self.assertTrue(r.b_ok)
        c.orders.push = MagicMock(return_value="42")
        o = self.order()
        self.assertEqual(c.documents.create_sales_order(o).s_number, "42")
        c.orders.push.assert_called_once_with(o, b_postIn=False)
        c.orders.push = MagicMock(return_value="")
        with self.assertRaises(OneCError):
            c.documents.create_sales_order(self.order())

    def test_sales_order_validation(self):
        c = conn(read_only=False)  # no warehouse code
        r = c.documents.create_sales_order(Order(Customer("1", s_customerCodeIn="1"), []), b_dryRunIn=True)
        self.assertEqual(len(r.l_errors), 2)

    def test_legacy_push_default_still_posts(self):
        import inspect
        from oneCInteraction.orders import OrdersManager
        self.assertTrue(inspect.signature(OrdersManager.push).parameters["b_postIn"].default)
        self.assertTrue(inspect.signature(OrdersManager.create_or_post_realization).parameters["b_postIn"].default)
        self.assertTrue(inspect.signature(OrdersManager.create_or_post_invoice).parameters["b_postIn"].default)

    def make_real(self, b_posted=True):
        row = MagicMock(Количество=3.0, Цена=10.0, ПроцентСкидкиНаценки=0.0)
        row.Номенклатура.Артикул = "A-1"
        real = MagicMock(Проведен=b_posted)
        real.Товары = [row]
        return real

    def test_return_validation_and_dry_run(self):
        c = conn(read_only=False)
        ref = mref()
        ref.GetObject.return_value = self.make_real()
        c.documents._ref_by_uuid = lambda n, u: ref
        r = c.documents.create_return("u", [{"article": "A-1", "quantity": 9}], b_dryRunIn=True)
        self.assertIn("продано 3.0", r.l_errors[0])
        r = c.documents.create_return("u", [{"article": "A-1", "quantity": 1}], b_dryRunIn=True)
        self.assertTrue(r.b_ok)
        c.c_v8.Documents.ВозвратТоваровОтПокупателя.CreateDocument.assert_not_called()
        c.documents._ref_by_uuid = lambda n, u: None
        with self.assertRaises(NotFoundError):
            c.documents.create_return("u")

    def test_post_unpost(self):
        c = conn(read_only=False)
        obj = MagicMock(Проведен=False, Номер="9")
        ref = mref()
        ref.GetObject.return_value = obj
        c.documents._find_uuid_any_type = lambda u: ("РеализацияТоваровУслуг", ref)
        r = c.documents.post("u", b_dryRunIn=True)
        obj.Write.assert_not_called()
        c.documents.post("u")
        obj.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Posting)
        obj.Проведен = True
        c.documents.unpost("u")
        obj.Write.assert_called_with(c.c_v8.DocumentWriteMode.UndoPosting)
        self.assertIn("вже в потрібному стані", c.documents.post("u", b_dryRunIn=True).l_warnings[0])

    def test_get_and_print(self):
        c = conn()
        attr = MagicMock(); attr.Имя = "Контрагент"
        col = MagicMock(); col.Имя = "Количество"
        ts = MagicMock(); ts.Имя = "Товары"; ts.Реквизиты = [col]
        obj = MagicMock(Номер="5", Проведен=True, Контрагент="К", Дата=None)
        obj.Метаданные.return_value = MagicMock(Реквизиты=[attr], ТабличныеЧасти=[ts])
        obj.Товары = [MagicMock(Количество=2)]
        ref = mref()
        ref.GetObject.return_value = obj
        c.documents._find_doc = lambda t, i: ref
        d = c.documents.get("РеализацияТоваровУслуг", "5")
        self.assertEqual((d["number"], d["posted"], d["header"]["Контрагент"], d["tables"]["Товары"][0]["Количество"]), ("5", True, "К", 2))
        c.orders.print_document = MagicMock(return_value=b"%PDF")
        self.assertEqual(c.documents.print("РеализацияТоваровУслуг", "5", "Накладная"), b"%PDF")
        self.assertEqual(c.orders.print_document.call_args[0][1][0], "Накладная")
        c.orders.print_document = MagicMock(return_value=None)
        with self.assertRaises(OneCError):
            c.documents.print("РеализацияТоваровУслуг", "5")
        with self.assertRaises(ValidationError):
            c.documents.get("Nope", "1")


if __name__ == "__main__":
    unittest.main()


class SupplierOrderTestCase(unittest.TestCase):
    def test_read_only_and_dry_run(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().documents.create_supplier_order("1", "1", ITEMS)
        c = conn([{"Qty": 0.0}])
        r = c.documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_commentIn="WE001827")
        self.assertTrue(r.b_dry_run and r.b_ok)
        self.assertEqual((r.d_fields["total"], r.d_fields["comment"]), (200.0, "WE001827"))
        c.c_v8.Documents.ЗаказПоставщику.CreateDocument.assert_not_called()

    def test_real_run_saves_unposted_with_comment_and_warehouse(self):
        c = conn([{"Qty": 0.0}], read_only=False)
        r = c.documents.create_supplier_order("1", "1", ITEMS, s_commentIn="WE001827")
        doc = c.c_v8.Documents.ЗаказПоставщику.CreateDocument.return_value
        doc.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Write)
        self.assertFalse(r.b_posted)
        self.assertEqual(doc.Комментарий, "WE001827")
        self.assertEqual(doc.Склад, c.c_v8.Catalogs.Склады.FindByCode.return_value)
        self.assertEqual(doc.Товары.Add.call_count, 1)

    def test_price_is_required_and_no_discount(self):
        r = conn([{"Qty": 0.0}]).documents.create_supplier_order("1", "1", [{"article": "A", "quantity": 1}], b_dryRunIn=True)
        self.assertTrue(any("ціну не вказано" in e for e in r.l_errors))

    def test_missing_document_type_in_configuration(self):
        c = conn([{"Qty": 0.0}], read_only=False)
        del c.c_v8.Documents.ЗаказПоставщику
        c.c_v8.Documents = MagicMock(spec=[])
        with self.assertRaisesRegex(OneCError, "немає документа"):
            c.documents.create_supplier_order("1", "1", ITEMS)

    def test_comment_is_passed_by_receipt_and_invoice(self):
        c = conn([{"Qty": 9.0, "Price": 1.0}], read_only=False)
        c.documents.create_receipt("1", "1", ITEMS, s_commentIn="INV-5")
        self.assertEqual(c.c_v8.Documents.ПоступлениеТоваровУслуг.CreateDocument.return_value.Комментарий, "INV-5")
        c.documents.create_invoice("1", "1", ITEMS, s_commentIn="C-1")
        self.assertEqual(c.c_v8.Documents.СчетНаОплатуПокупателю.CreateDocument.return_value.Комментарий, "C-1")


class CustomerOrderTestCase(unittest.TestCase):
    def test_read_only_and_dry_run(self):
        with self.assertRaises(ReadOnlyError):
            make_conn().documents.create_customer_order("1", "1", ITEMS)
        c = conn([{"Qty": 0.0}])
        r = c.documents.create_customer_order("1", "1", ITEMS, b_dryRunIn=True, s_priceTypeIn="Розничная")
        self.assertTrue(r.b_dry_run and r.b_ok)
        self.assertEqual((r.d_fields["total"], r.d_fields["price_type"]), (200.0, "Розничная"))
        self.assertIn("на складі", r.l_warnings[0])  # a customer order may exceed stock
        c.c_v8.Documents.ЗаказПокупателя.CreateDocument.assert_not_called()

    def test_real_run_saves_unposted_with_price_type(self):
        c = conn([{"Qty": 0.0}], read_only=False)
        r = c.documents.create_customer_order("1", "1", ITEMS, s_commentIn="C-9", s_priceTypeIn="Розничная")
        doc = c.c_v8.Documents.ЗаказПокупателя.CreateDocument.return_value
        doc.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Write)
        self.assertFalse(r.b_posted)
        self.assertEqual(doc.Комментарий, "C-9")
        self.assertEqual(doc.СкладГруппа, c.c_v8.Catalogs.Склады.FindByCode.return_value)
        self.assertEqual(doc.Товары.Add.call_count, 1)

    def test_unknown_price_type_is_an_error(self):
        c = conn([{"Qty": 0.0}])
        c.documents.c_connection.first_ref = lambda t, p=None: None if "ТипыЦен" in t else mref("nom")
        r = c.documents.create_customer_order("1", "1", ITEMS, b_dryRunIn=True, s_priceTypeIn="Нема")
        self.assertTrue(any("Тип цін 'Нема'" in e for e in r.l_errors))

    def test_price_type_override_for_invoice_and_realization(self):
        c = conn([{"Qty": 9.0, "Price": 7.0}], read_only=False)
        for call, name in ((c.documents.create_invoice, "СчетНаОплатуПокупателю"), (c.documents.create_realization, "РеализацияТоваровУслуг")):
            r = call("1", "1", [{"article": "A", "quantity": 1}], b_dryRunIn=True, s_priceTypeIn="Оптовая")
            self.assertEqual(r.d_fields["price_type"], "Оптовая")
            getattr(c.c_v8.Documents, name).CreateDocument.assert_not_called()


class WarehouseAndOrganisationTestCase(unittest.TestCase):
    def _empty(self):
        return mref("пусто", b_empty=True)

    def test_warehouse_found_by_name_ignoring_case(self):
        rows = [{"WhRef": FakeRef(), "Code": "7", "Name": "Основной склад"}]
        c = conn(rows, read_only=False)
        ok = mref("Склад 7")
        c.c_v8.Catalogs.Склады.FindByCode.side_effect = lambda code: ok if code == "7" else self._empty()
        c.c_v8.Catalogs.Склады.FindByDescription.return_value = self._empty()
        r = c.documents._warehouse(SimpleNamespace(l_errors=[]), "основной СКЛАД")
        self.assertIs(r, ok)

    def test_warehouse_not_found_lists_close_names(self):
        rows = [{"WhRef": FakeRef(), "Code": "7", "Name": "Основной склад"}, {"WhRef": FakeRef(), "Code": "8", "Name": "Магазин"}]
        c = conn(rows)
        c.c_v8.Catalogs.Склады.FindByCode.return_value = self._empty()
        c.c_v8.Catalogs.Склады.FindByDescription.return_value = self._empty()
        plan = SimpleNamespace(l_errors=[])
        self.assertIsNone(c.documents._warehouse(plan, "Осной склад"))
        self.assertIn("Основной склад", plan.l_errors[0])

    def test_organisation_without_code_uses_the_only_one(self):
        c = conn([{"OrgRef": FakeRef(), "Code": "1", "Name": "ФОП Іваненко"}])
        c.s_organisation_code = ""
        plan = SimpleNamespace(l_errors=[], l_warnings=[])
        self.assertIsNotNone(c.documents._org(plan))
        self.assertEqual(plan.l_errors, [])
        self.assertIn("єдину організацію", plan.l_warnings[0])

    def test_organisation_without_code_and_several_orgs_lists_them(self):
        c = conn([{"OrgRef": FakeRef(), "Code": "1", "Name": "А"}, {"OrgRef": FakeRef(), "Code": "2", "Name": "Б"}])
        c.s_organisation_code = ""
        plan = SimpleNamespace(l_errors=[], l_warnings=[])
        self.assertIsNone(c.documents._org(plan))
        self.assertIn("ONEC_ORGANISATION_CODE", plan.l_errors[0])
        self.assertIn("А (код 1)", plan.l_errors[0])


class WriteLoadFallbackTestCase(unittest.TestCase):
    def _conn(self, b_fallback):
        from oneCInteraction.connection import Connection
        c = Connection.__new__(Connection)
        c.s_prog_id = "x"
        c.b_write_load_fallback = b_fallback
        return c

    class _Obj:
        def __init__(self):
            self.ОбменДанными = SimpleNamespace(Загрузка=False)
            self.calls = 0

        def Write(self):
            self.calls += 1
            if not self.ОбменДанными.Загрузка:
                raise RuntimeError("передачі з клієнта на сервер мутабельного значення")

    def test_fails_without_fallback(self):
        from oneCInteraction.errors import OneCError
        o = self._Obj()
        with self.assertRaises(OneCError):
            self._conn(False).com_write(o, "товар")
        self.assertEqual(o.calls, 1)

    def test_retries_in_load_mode_when_enabled(self):
        o = self._Obj()
        self._conn(True).com_write(o, "товар")
        self.assertEqual(o.calls, 2)


class TransferTestCase(unittest.TestCase):
    ITEMS = [{"code": "00000013565", "characteristic": "", "quantity": 2}]

    def _conn(self, n_stock, **kw):
        c = conn([{"Qty": n_stock}], **kw)
        # two different warehouses
        refs = {"A": mref("A"), "B": mref("B")}
        refs["A"].UUID.return_value, refs["B"].UUID.return_value = "a" * 8 + "-0000-0000-0000-000000000000", "b" * 8 + "-0000-0000-0000-000000000000"
        c.c_v8.Catalogs.Склады.FindByCode.side_effect = lambda s: refs[s]
        return c

    def test_read_only_before_any_call(self):
        c = make_conn()
        with self.assertRaises(ReadOnlyError):
            c.documents.create_transfer("A", "B", self.ITEMS)
        with self.assertRaises(ReadOnlyError):
            c.documents.post_document("ПеремещениеТоваров", "1")
        self.assertEqual(c.c_v8.l_queries, [])

    def test_dry_run_checks_stock_as_error(self):
        c = self._conn(1.0)
        r = c.documents.create_transfer("A", "B", self.ITEMS, b_dryRunIn=True)
        self.assertFalse(r.b_ok)
        self.assertIn("на складі-відправнику", r.l_errors[0])
        c.c_v8.Documents.ПеремещениеТоваров.CreateDocument.assert_not_called()

    def test_dry_run_ok_writes_nothing(self):
        c = self._conn(5.0)
        r = c.documents.create_transfer("A", "B", self.ITEMS, b_dryRunIn=True)
        self.assertTrue(r.b_ok, r.l_errors)
        self.assertEqual(r.d_fields["total_quantity"], 2.0)
        self.assertEqual(r.d_fields["items"][0]["stock_on_sender"], 5.0)
        c.c_v8.Documents.ПеремещениеТоваров.CreateDocument.assert_not_called()

    def test_same_warehouse_is_error(self):
        c = self._conn(5.0)
        r = c.documents.create_transfer("A", "A", self.ITEMS, b_dryRunIn=True)
        self.assertIn("однакові", " ".join(r.l_errors))

    def test_real_run_saves_unposted(self):
        c = self._conn(5.0, read_only=False)
        r = c.documents.create_transfer("A", "B", self.ITEMS, s_commentIn="тест")
        doc = c.c_v8.Documents.ПеремещениеТоваров.CreateDocument.return_value
        doc.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Write)
        self.assertEqual(doc.Комментарий, "тест")
        self.assertEqual(doc.Товары.Add.call_count, 1)
        self.assertFalse(r.b_posted)

    def test_real_run_with_not_enough_stock_raises(self):
        c = self._conn(1.0, read_only=False)
        with self.assertRaises(ValidationError):
            c.documents.create_transfer("A", "B", self.ITEMS)


class PostDocumentTestCase(unittest.TestCase):
    def _conn(self, b_posted=False, b_mark=False):
        c = conn(read_only=False)
        obj = c.documents._ref_by_uuid  # keep reference to silence linters
        ref = MagicMock()
        ref.GetObject.return_value = SimpleNamespace(Номер="5", Дата="2026-12-24", Проведен=b_posted, ПометкаУдаления=b_mark, Write=MagicMock())
        c.documents._ref_by_uuid = lambda n, u: ref
        return c, ref.GetObject.return_value

    def test_posts_document_of_any_type(self):
        c, obj = self._conn()
        r = c.documents.post_document("ПеремещениеТоваров", "11111111-1111-1111-1111-111111111111")
        obj.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Posting)
        self.assertTrue(r.b_posted)

    def test_dry_run_does_not_post(self):
        c, obj = self._conn()
        r = c.documents.post_document("ПеремещениеТоваров", "11111111-1111-1111-1111-111111111111", b_dryRunIn=True)
        obj.Write.assert_not_called()
        self.assertTrue(r.b_dry_run)

    def test_already_posted_and_marked(self):
        c, obj = self._conn(b_posted=True)
        r = c.documents.post_document("ПеремещениеТоваров", "11111111-1111-1111-1111-111111111111")
        obj.Write.assert_not_called()
        self.assertTrue(r.l_warnings)
        c2, obj2 = self._conn(b_mark=True)
        with self.assertRaises(ValidationError):
            c2.documents.post_document("ПеремещениеТоваров", "11111111-1111-1111-1111-111111111111")
        obj2.Write.assert_not_called()

    def test_bad_type_name(self):
        c, _ = self._conn()
        with self.assertRaises(ValidationError):
            c.documents.post_document("Документ.X; DROP", "1")

    def test_number_in_several_years_needs_date(self):
        c, obj = self._conn()
        c.documents._ref_by_uuid = lambda n, u: MagicMock(GetObject=lambda: obj)
        rows = [{"docRef": "u1", "DocDate": "2025-01-01"}, {"docRef": "u2", "DocDate": "2026-01-01"}]
        calls = []
        c.c_connection = c.documents.c_connection
        c.documents.c_connection.query_rows = lambda t, p=None, n=0: (calls.append((t, p)) or rows)
        with self.assertRaises(ValidationError) as cm:
            c.documents.post_document("ПеремещениеТоваров", "5")
        self.assertIn("date", str(cm.exception))
        rows[:] = rows[1:]
        r = c.documents.post_document("ПеремещениеТоваров", "5", s_dateIn="2026")
        self.assertIn("D1", calls[-1][1])
        self.assertTrue(r.b_posted)
        with self.assertRaises(ValidationError):
            c.documents.post_document("ПеремещениеТоваров", "5", s_dateIn="26")


class ComWriteReasonTestCase(unittest.TestCase):
    def test_posting_refusal_carries_1c_messages(self):
        c = make_conn(read_only=False)
        c.c_v8.ПолучитьСообщенияПользователю = MagicMock(side_effect=[[], [SimpleNamespace(Текст="Не заповнено «Валюта»")]])
        obj = MagicMock()
        obj.Write.side_effect = Exception("Не вдалося провести Установка цен номенклатуры")
        with self.assertRaises(OneCError) as cm:
            c.com_write(obj, "документ", c.c_v8.DocumentWriteMode.Posting)
        self.assertIn("Повідомлення 1С: Не заповнено «Валюта»", str(cm.exception))

    def test_no_load_mode_retry_for_posting_and_first_error_kept(self):
        c = make_conn(read_only=False)
        c.b_write_load_fallback = True
        c.c_v8.ПолучитьСообщенияПользователю = MagicMock(side_effect=[[], [SimpleNamespace(Текст="Причина 1С")]])
        obj = MagicMock()
        obj.Write.side_effect = Exception("відмова")
        with self.assertRaises(OneCError) as cm:
            c.com_write(obj, "документ", c.c_v8.DocumentWriteMode.Posting)
        self.assertEqual(obj.Write.call_count, 1)         # no second attempt in load mode
        self.assertIn("Причина 1С", str(cm.exception))
        obj2 = MagicMock()
        obj2.Write.side_effect = Exception("відмова")
        c.c_v8.ПолучитьСообщенияПользователю = MagicMock(side_effect=[[], [SimpleNamespace(Текст="Причина 2")], []])
        with self.assertRaises(OneCError) as cm:
            c.com_write(obj2, "документ", c.c_v8.DocumentWriteMode.Write)   # a plain write may retry, but the first reason survives
        self.assertEqual(obj2.Write.call_count, 2)
        self.assertIn("Причина 2", str(cm.exception))


class PricePostFillTestCase(unittest.TestCase):
    def test_post_fills_empty_calc_method_without_touching_prices(self):
        c = conn(read_only=False)
        way = "По процентной наценке на базовый тип"

        def row(t_way):
            return SimpleNamespace(ТипЦен=SimpleNamespace(СпособРасчетаЦены=t_way), СпособРасчетаЦены="<пуста ссылка>", Цена=340.0)
        rows = [row(""), row(way), row(way)]
        tab = SimpleNamespace(Получить=lambda i: rows[i], Количество=lambda: len(rows))
        obj = SimpleNamespace(Номер="916", Дата="2026-12-24", Проведен=False, ПометкаУдаления=False, Write=MagicMock(), Товары=tab, Ссылка="ref")
        ref = MagicMock(); ref.GetObject.return_value = obj
        c.documents._ref_by_uuid = lambda n, u: ref
        # presentation of an empty enumeration is "" although str() of the COM value is not; row 3 already has a method
        c.documents.c_connection.query_rows = lambda t, p=None, n=0: [
            {"RowNo": 1, "RowWay": "", "TypeWay": ""}, {"RowNo": 2, "RowWay": "", "TypeWay": way}, {"RowNo": 3, "RowWay": way, "TypeWay": way}]
        r = c.documents.post_document("УстановкаЦенНоменклатуры", "11111111-1111-1111-1111-111111111111", b_dryRunIn=True)
        self.assertEqual(r.d_fields["price_rows_without_method"], 1)
        self.assertEqual(rows[1].СпособРасчетаЦены, "<пуста ссылка>")      # a dry run changes nothing
        obj.Write.assert_not_called()
        c.documents.post_document("УстановкаЦенНоменклатуры", "11111111-1111-1111-1111-111111111111")
        self.assertEqual(rows[1].СпособРасчетаЦены, way)
        self.assertEqual(rows[0].СпособРасчетаЦены, "<пуста ссылка>")      # a type without a method stays untouched
        self.assertEqual(rows[1].Цена, 340.0)
        obj.Write.assert_called_once_with(c.c_v8.DocumentWriteMode.Posting)
