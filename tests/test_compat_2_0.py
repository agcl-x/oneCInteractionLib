"""2.0 contract and the compatibility layer kept from 1.x."""
import json
import unittest
import warnings
from datetime import datetime, timezone

from _fakes import make_conn
from oneCInteraction import (Connection, NotFoundError, OneCError, ReadOnlyError, ValidationError, Nomenclature, Variety,
                             Price, Characteristic, Property, Order, OrderItem, Customer, Group, Category, DiscountGroup,
                             WriteResult)
from oneCInteraction._com import escape_like
from oneCInteraction.connection import mask_connection_string


class StrictErrorsTestCase(unittest.TestCase):
    def test_getters_raise_by_default(self):
        c = make_conn([])
        with self.assertRaises(NotFoundError):
            c.nomenclature.get(s_articleIn="NOPE")
        with self.assertRaises(ValidationError):
            c.nomenclature.get()
        with self.assertRaises(NotFoundError):
            c.groups.get_by_name("NOPE")

    def test_no_connection(self):
        c = Connection("fake_path")
        for fn in (lambda: c.orders.get_by_date(datetime.now()), lambda: c.discounts.get_active_groups(),
                   lambda: c.customers.get("1"), lambda: c.groups.get_tree([])):
            with self.assertRaises(OneCError):
                fn()

    def test_empty_search_is_not_an_error(self):
        self.assertEqual(make_conn([]).nomenclature.search("abc"), [])

    def test_transition_switch_restores_1x_values(self):
        c = make_conn([], legacy_errors=True)
        with warnings.catch_warnings(record=True) as l_w:
            warnings.simplefilter("always")
            self.assertIsNone(c.nomenclature.get(s_articleIn="NOPE"))
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in l_w))


class ReadOnlyTestCase(unittest.TestCase):
    def test_legacy_writers_raise_in_read_only(self):
        c = Connection("fake_path")
        for fn in (lambda: c.orders.push(Order()), lambda: c.orders.update_info(Order()), lambda: c.categories.create("X"),
                   lambda: c.customers.create(Customer("1")), lambda: c.orders.create_or_post_realization("1"),
                   lambda: c.orders.create_or_post_invoice("1")):
            with self.assertRaises(ReadOnlyError):
                fn()

    def test_write_enabled_reaches_connection_check(self):
        with self.assertRaises(OneCError):
            Connection("fake_path", read_only=False).orders.push(Order())


class SearchQueryTestCase(unittest.TestCase):
    def test_limit_and_escaping(self):
        c = make_conn([])
        c.nomenclature.search("50%_off[1]", n_limitIn=25)
        s_text, d_params = c.c_v8.l_queries[-1]
        self.assertIn("TOP 25", s_text)
        self.assertIn('СПЕЦСИМВОЛ "~"', s_text)
        self.assertEqual(d_params["SearchPattern"], "%50~%~_off~[1~]%")

    def test_escape_like(self):
        self.assertEqual(escape_like("a~b"), "a~~b")


class ConnectionTestCase(unittest.TestCase):
    def test_quotes_are_escaped(self):
        c = Connection("C:\\db", "user", "pa'ss;Usr='admin")
        self.assertEqual(c.s_connection_string, "File='C:\\db';Usr='user';Pwd='pa''ss;Usr=''admin';")
        self.assertEqual(mask_connection_string(c.s_connection_string), "File='C:\\db';Usr='user';Pwd='***';")

    def test_tz_kiev_keeps_pytz_style_api(self):
        z = Connection.tz_kiev
        self.assertEqual(z.localize(datetime(2026, 7, 1, 12)).utcoffset().total_seconds(), 3 * 3600)
        self.assertEqual(datetime(2026, 1, 1, 12, tzinfo=timezone.utc).astimezone(z).hour, 14)

    def test_old_private_names_still_work(self):
        c = Connection("fake_path")
        self.assertEqual(c.nomenclature._fetch_batch_details, c.nomenclature.fetch_batch_details)
        self.assertEqual(c.orders._find_order_ref, c.orders.find_order_ref)
        self.assertEqual(c.orders._resolve_characteristic, c.orders.resolve_characteristic)
        self.assertEqual(c.orders._print_document_object, c.orders.print_document)


class DtoTestCase(unittest.TestCase):
    def test_clean_names_and_legacy_aliases(self):
        v = Variety(Price(120.5, datetime(2026, 1, 2), "Розничная"), Price(100.0, type="Оптовая"), {"Склад": 3},
                    [Characteristic("Розмір", "L")], char_uuid="u1")
        n = Nomenclature("Мʼяч", "A1", [v], s_codeIn="001")
        self.assertEqual((n.name, n.article, n.code), ("Мʼяч", "A1", "001"))
        self.assertEqual((n.s_name, n.s_article, n.s_code, n.l_variety[0].c_priceRetail.n_value), ("Мʼяч", "A1", "001", 120.5))
        n.s_name = "X"
        self.assertEqual(n.name, "X")
        self.assertEqual(v.c_pricePurchase.s_type, "Закупочная")
        self.assertEqual(v.s_char_uuid, "u1")

    def test_1x_constructor_keywords_and_positions(self):
        p = Price(n_value=1, dt_assigned=None, s_type="Оптовая")
        v = Variety(c_priceRetailIn=p, c_priceOptIn=p, d_countIn={}, l_characteristicsIn=[], c_pricePurchaseIn=p)
        self.assertIs(v.price_retail, p)
        c = Customer(s_customerIdIn="7", s_customerNameIn="Іван", s_roleIn="x")
        self.assertEqual((c.id, c.name, c.role, c.s_customerName), ("7", "Іван", "x", "Іван"))
        o = Order(c_orderCustomerIn=c, l_orderItemsListIn=[OrderItem(s_productCodeIn="1", n_productCountIn=3)],
                  n_orderCodeIn=5, s_price_typeIn="Оптовая", s_commentIn="k", dt_dateIn=datetime(2026, 1, 1, 10, 5))
        self.assertEqual((o.number, o.items[0].count, o.s_price_type, o.date_text), (5, 3, "Оптовая", "10:05 01.01.2026"))
        o.s_TTN = "123"
        self.assertEqual(o.ttn, "123")
        self.assertEqual(Group(s_groupNameIn="G", c_refIn=1).name, "G")
        self.assertEqual(Category(s_categoryNameIn="C").name, "C")
        self.assertEqual(Property("a", "b").s_value, "b")
        self.assertEqual(DiscountGroup("n", "d", "B2B", 10, []).discount_percent, 10.0)
        with self.assertRaises(TypeError):
            Customer("1", name="a", s_customerNameIn="b")

    def test_order_without_date_keeps_s_date_fallback(self):
        o = Order()
        self.assertEqual(o.date_text, "")
        self.assertRegex(o.s_date, r"^\d\d:\d\d \d\d\.\d\d\.\d{4}$")

    def test_identity_semantics_like_1x(self):
        a, b = Characteristic("a", "b"), Characteristic("a", "b")
        self.assertNotEqual(a, b)
        self.assertEqual(len({a, b}), 2)

    def test_to_dict(self):
        v = Variety(Price(120.5, datetime(2026, 1, 2), "Розничная"), Price(100.0), {"Склад": 3}, [Characteristic("Розмір", "L")])
        d = Nomenclature("Мʼяч", "A1", [v], code="001").to_dict()
        json.dumps(d)
        self.assertEqual(d["varieties"][0]["price_retail"], {"value": 120.5, "assigned": "2026-01-02T00:00:00", "type": "Розничная"})
        self.assertEqual(d["varieties"][0]["price_purchase"]["value"], 0.0)
        self.assertNotIn("ref", Group("G", ref=object()).to_dict())

    def test_write_result(self):
        r = WriteResult("x", True)
        r.l_errors.append("e")
        self.assertEqual((r.errors, r.b_ok, r.ok, r.b_dry_run), (["e"], False, False, True))
        self.assertEqual(set(r.to_dict()), {"action", "dry_run", "fields", "resolved", "errors", "warnings", "uuid", "code", "number", "posted"})


if __name__ == "__main__":
    unittest.main()
