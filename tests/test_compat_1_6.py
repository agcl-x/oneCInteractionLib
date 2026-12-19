"""1.6 compatibility layer: legacy managers keep their old return values by default, strict mode raises,
legacy write methods only warn in read_only mode, DTOs export clean dicts."""
import json
import unittest
import warnings
from datetime import datetime

from _fakes import make_conn
from oneCInteraction import (Connection, NotFoundError, OneCError, ValidationError, Nomenclature, Variety, Price,
                             Characteristic, Order, OrderItem, Customer, Group)
from oneCInteraction._compat import ReadOnlyWarning
from oneCInteraction._com import escape_like
from oneCInteraction.connection import mask_connection_string


class LegacyErrorsTestCase(unittest.TestCase):
    def test_default_is_legacy_with_deprecation_warning(self):
        c = make_conn([])
        with warnings.catch_warnings(record=True) as l_w:
            warnings.simplefilter("always")
            self.assertIsNone(c.nomenclature.get(s_articleIn="NOPE"))
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in l_w))

    def test_strict_mode_raises_not_found(self):
        c = make_conn([], legacy_errors=False)
        with self.assertRaises(NotFoundError):
            c.nomenclature.get(s_articleIn="NOPE")
        with self.assertRaises(ValidationError):
            c.nomenclature.get()
        with self.assertRaises(NotFoundError):
            c.groups.get_by_name("NOPE")

    def test_strict_mode_no_connection(self):
        c = Connection("fake_path", legacy_errors=False)
        for fn in (lambda: c.orders.get_by_date(datetime.now()), lambda: c.discounts.get_active_groups(),
                   lambda: c.customers.get("1"), lambda: c.groups.get_tree([])):
            with self.assertRaises(OneCError):
                fn()

    def test_empty_search_is_not_an_error(self):
        c = make_conn([], legacy_errors=False)
        self.assertEqual(c.nomenclature.search("abc"), [])


class SearchQueryTestCase(unittest.TestCase):
    def test_limit_and_escaping(self):
        c = make_conn([])
        c.nomenclature.search("50%_off[1]", n_limitIn=25)
        s_text, d_params = c.c_v8.l_queries[-1]
        self.assertIn("TOP 25", s_text)
        self.assertIn('СПЕЦСИМВОЛ "~"', s_text)
        self.assertEqual(d_params["SearchPattern"], "%50~%~_off~[1~]%")

    def test_no_limit_keeps_legacy_query(self):
        c = make_conn([])
        c.nomenclature.search("abc")
        self.assertNotIn("TOP", c.c_v8.l_queries[-1][0])

    def test_escape_like(self):
        self.assertEqual(escape_like("a~b"), "a~~b")


class LegacyWriteGuardTestCase(unittest.TestCase):
    def test_read_only_warns_but_still_runs(self):
        c = Connection("fake_path")  # read_only=True by default, no COM -> legacy empty result
        with warnings.catch_warnings(record=True) as l_w:
            warnings.simplefilter("always")
            self.assertEqual(c.orders.push(Order()), "")
            self.assertEqual(c.orders.update_info(Order()), False)
            self.assertEqual(c.categories.create("X"), None)
        self.assertEqual(sum(issubclass(w.category, ReadOnlyWarning) for w in l_w), 3)

    def test_write_enabled_is_silent(self):
        c = Connection("fake_path", read_only=False)
        with warnings.catch_warnings(record=True) as l_w:
            warnings.simplefilter("always")
            c.orders.push(Order())
        self.assertFalse(any(issubclass(w.category, ReadOnlyWarning) for w in l_w))

    def test_legacy_dict_api_kept(self):
        c = Connection("fake_path")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            d = c.orders.create_or_post_realization("ЗП-1")
        self.assertFalse(d["success"])


class ConnectionStringTestCase(unittest.TestCase):
    def test_quotes_are_escaped(self):
        c = Connection("C:\\db", "user", "pa'ss;Usr='admin")
        self.assertEqual(c.s_connection_string, "File='C:\\db';Usr='user';Pwd='pa''ss;Usr=''admin';")
        self.assertEqual(mask_connection_string(c.s_connection_string), "File='C:\\db';Usr='user';Pwd='***';")

    def test_plain_values_unchanged(self):
        self.assertEqual(Connection.create_server("srv", "base", "u", "p").s_connection_string,
                         "Srvr='srv';Ref='base';Usr='u';Pwd='p';")

    def test_assignment_still_works(self):
        c = Connection("C:\\db")
        c.s_connection_string = "File='X';"
        self.assertEqual(c.s_connection_string, "File='X';")


class ToDictTestCase(unittest.TestCase):
    def test_prices_survive_serialisation(self):
        v = Variety(Price(120.5, datetime(2026, 1, 2), "Розничная"), Price(100.0, s_type="Оптовая"), {"Склад": 3},
                    [Characteristic("Розмір", "L")], Price(80.0, s_type="Закупочная"), "char-uuid")
        d = Nomenclature("Мʼяч", "A1", [v], s_codeIn="001").to_dict()
        json.dumps(d)
        d_v = d["varieties"][0]
        self.assertEqual(d_v["price_retail"], {"value": 120.5, "assigned": "2026-01-02T00:00:00", "type": "Розничная"})
        self.assertEqual(d_v["price_opt"]["value"], 100.0)
        self.assertEqual(d_v["price_purchase"]["value"], 80.0)
        self.assertEqual(d_v["characteristics"], [{"name": "Розмір", "value": "L"}])
        self.assertEqual(d["code"], "001")

    def test_order_keeps_customer_and_no_com_refs(self):
        d = Order(Customer("42", s_customerNameIn="Іван"), [OrderItem("001", None, 2)], n_orderCodeIn="ЗП-1").to_dict()
        self.assertEqual(d["customer"]["name"], "Іван")
        self.assertEqual(d["items"][0]["count"], 2)
        self.assertNotIn("ref", Group("G", c_refIn=object()).to_dict())


if __name__ == "__main__":
    unittest.main()
