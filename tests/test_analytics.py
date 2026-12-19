import unittest
from datetime import date, datetime

from _fakes import make_conn, FakeRef
from oneCInteraction import NotFoundError, ValidationError

D1, D2 = date(2026, 1, 1), date(2026, 1, 31)


class AnalyticsTestCase(unittest.TestCase):
    def test_sales_report_by_product(self):
        c = make_conn([{"KeyName": "Мʼяч", "KeyCode": "A1", "Qty": 3.0, "Amount": 300.0, "Cost": 200.0, "Profit": 100.0}])
        rows = c.analytics.sales_report(D1, D2)
        self.assertEqual(rows, [{"key": "Мʼяч", "code": "A1", "quantity": 3.0, "amount": 300.0, "cost": 200.0, "profit": 100.0}])
        s_text, d_params = c.c_v8.l_queries[-1]
        self.assertIn("РегистрНакопления.Продажи КАК S", s_text)
        self.assertIn("РегистрНакопления.ПродажиСебестоимость КАК C", s_text)
        self.assertNotIn(".Обороты(", s_text)  # physical tables only
        self.assertNotIn("Мʼяч", s_text)  # values only via parameters
        self.assertEqual(d_params["D2"].day, 31)
        self.assertEqual((d_params["D2"].hour, d_params["D2"].minute), (23, 59))

    def test_sales_report_month_key_and_validation(self):
        c = make_conn([{"KeyName": "2026-01-01T00:00:00", "KeyCode": "2026-01-01T00:00:00", "Qty": 1, "Amount": 1, "Cost": 0, "Profit": 1}])
        self.assertEqual(c.analytics.sales_report(D1, D2, "month")[0]["key"], "2026-01")
        with self.assertRaises(ValidationError):
            c.analytics.sales_report(D1, D2, "weird")
        with self.assertRaises(ValidationError):
            c.analytics.sales_report(D2, D1)

    def test_sales_report_group_filter_not_found(self):
        c = make_conn()
        c.c_v8.Catalogs.Номенклатура.FindByCode.return_value = FakeRef(b_empty=True)
        with self.assertRaises(NotFoundError):
            c.analytics.sales_report(D1, D2, s_groupCodeIn="X")

    def test_top_products(self):
        c = make_conn([{"KeyName": "a", "KeyCode": "1", "Qty": 1, "Amount": 1, "Cost": 0, "Profit": 1}])
        c.analytics.top_products(D1, D2, "profit")
        self.assertIn("Profit УБЫВ", c.c_v8.l_queries[-1][0])
        with self.assertRaises(ValidationError):
            c.analytics.top_products(D1, D2, "bad")

    def test_stock_report_with_reserve_and_degraded(self):
        c = make_conn([{"WhCode": "1", "Warehouse": "Осн", "Code": "9", "Article": "A", "Name": "n", "Characteristic": "", "Qty": 5.0}])
        orig0 = c.query_rows
        c.query_rows = lambda t, p=None, n=None: [] if "Резерве" in t else orig0(t, p, n)  # nothing reserved
        r = c.analytics.stock_report("1")[0]
        self.assertEqual((r["quantity"], r["reserve"], r["available"]), (5.0, 0.0, 5.0))
        self.assertEqual(c.c_v8.l_queries[0][1], {"W": "1"})
        d = make_conn([{"WhCode": "1", "Warehouse": "Осн", "Code": "9", "Article": "A", "Name": "n", "Characteristic": "", "Qty": 5.0}])
        orig = d.query_rows
        d.query_rows = lambda t, p=None, n=None: (_ for _ in ()).throw(Exception("x")) if "Резерве" in t else orig(t, p, n)
        self.assertIsNone(d.analytics.stock_report()[0]["reserve"])

    def test_slow_movers(self):
        c = make_conn([{"code": "1", "article": "A", "name": "n", "quantity": 4.0}])
        self.assertEqual(c.analytics.slow_movers(30)[0]["quantity"], 4.0)
        with self.assertRaises(ValidationError):
            c.analytics.slow_movers(0)

    def test_price_history(self):
        c = make_conn([{"Code": "1", "date": "2026-01-01T00:00:00", "price": 10.0}])
        self.assertEqual(c.analytics.price_history("A1", "Розничная")[0]["price"], 10.0)
        self.assertEqual(c.c_v8.l_queries[-1][1], {"A": "A1", "T": "Розничная"})
        with self.assertRaises(NotFoundError):
            make_conn([]).analytics.price_history("none")

    def test_customer_summary(self):
        c = make_conn([{"Qty": 2.0, "Amount": 200.0, "Docs": 2, "D": "2026-01-05T00:00:00", "Bal": 50.0}])
        c.c_v8.Catalogs.Контрагенты.FindByCode.return_value = FakeRef()
        r = c.analytics.customer_summary("000001", D1, D2)
        self.assertEqual((r["average_check"], r["balance"], r["last_purchase"]), (100.0, 50.0, "2026-01-05T00:00:00"))
        c.c_v8.Catalogs.Контрагенты.FindByCode.return_value = FakeRef(b_empty=True)
        with self.assertRaises(NotFoundError):
            c.analytics.customer_summary("0", D1, D2)

    def test_documents_list(self):
        c = make_conn([{"uuidRef": FakeRef(), "number": "1", "date": "d", "counteragent": "k", "amount": 1.0, "posted": True}])
        r = c.analytics.documents_list("ЗаказКлиента", D1, D2, "posted")[0]
        self.assertEqual(r["uuid"], "11111111-1111-1111-1111-111111111111")
        self.assertIn("Документ.ЗаказПокупателя", c.c_v8.l_queries[-1][0])
        with self.assertRaises(ValidationError):
            c.analytics.documents_list("Nope", D1, D2)
        with self.assertRaises(ValidationError):
            c.analytics.documents_list("ЗаказПокупателя", D1, D2, "draft")

    def test_run_query_guard_and_limit(self):
        c = make_conn([{"A": i} for i in range(5)])
        self.assertEqual(len(c.analytics.run_query("ВЫБРАТЬ 1 КАК A", n_limitIn=2)), 2)
        self.assertIn("ПЕРВЫЕ 2", c.c_v8.l_queries[-1][0])
        with self.assertRaises(ValidationError):
            c.analytics.run_query("ВЫБРАТЬ 1 КАК A ПОМЕСТИТЬ T")
        self.assertEqual(len(c.c_v8.l_queries), 1)  # rejected query never reached 1C


if __name__ == "__main__":
    unittest.main()
