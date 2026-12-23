import unittest
from datetime import datetime

from _fakes import make_conn, FakeRef
from oneCInteraction import Connection, ReadOnlyError, NotFoundError, ValidationError, OneCError
from oneCInteraction._com import sanitize_select, clamp_limit


class InfraTestCase(unittest.TestCase):
    def test_read_only_default_and_guard(self):
        c = Connection("fake_path")
        self.assertTrue(c.read_only)
        with self.assertRaises(ReadOnlyError):
            c.guard_write()
        c.guard_write(b_dryRunIn=True)  # dry run never writes
        Connection("fake_path", read_only=False).guard_write()

    def test_no_connection_raises_onec_error(self):
        with self.assertRaises(OneCError):
            Connection("fake_path").query_rows("SELECT 1")

    def test_context_manager_closes(self):
        c = Connection("fake_path")
        c.initiate_connection = lambda: setattr(c, "c_v8", object())
        with c as conn:
            self.assertIsNotNone(conn.c_v8)
        self.assertIsNone(c.c_v8)

    def test_context_manager_connect_failure(self):
        c = Connection("fake_path")
        c.initiate_connection = lambda: None
        with self.assertRaises(OneCError):
            with c:
                pass

    def test_query_rows_simple_types_limit_and_uuid(self):
        c = make_conn([{"Name": "a", "Qty": 1.5, "uuidRef": FakeRef()}, {"Name": "b", "Qty": 2, "uuidRef": FakeRef()}])
        rows = c.query_rows("SELECT 1", {"D": datetime(2026, 1, 1)}, n_limitIn=1)
        self.assertEqual(rows, [{"Name": "a", "Qty": 1.5, "uuidRef": "11111111-1111-1111-1111-111111111111"}])

    def test_other_thread_rejected(self):
        c = make_conn()
        c._owner_thread = -1
        with self.assertRaises(OneCError):
            c.require_connection()

    def test_health_check(self):
        c = make_conn([{"One": 1}])
        self.assertEqual(c.health_check(), {"ok": True, "reconnected": False, "error": ""})
        d = Connection("fake_path")
        self.assertFalse(d.health_check(b_reconnectIn=False)["ok"])

    def test_get_catalog_and_unknown(self):
        c = make_conn([{"Code": "001", "Name": "Основний"}])
        self.assertEqual(c.get_catalog("warehouses"), [{"code": "001", "name": "Основний"}])
        with self.assertRaises(ValidationError):
            c.get_catalog("nope")

    def test_describe_metadata_validation(self):
        with self.assertRaises(ValidationError):
            make_conn().describe_metadata("Отчеты")

    def test_describe_metadata_happy_path(self):
        from unittest.mock import MagicMock

        def coll(*names):
            items = []
            for n in names:
                m = MagicMock()
                m.Имя, m.Синоним = n, n + "_syn"
                items.append(m)
            c = MagicMock()
            c.Количество.return_value = len(items)
            c.Получить.side_effect = lambda i: items[i]
            return c
        reg = MagicMock()
        reg.Имя, reg.Синоним = "Продажи", "Продажі"
        reg.Реквизиты, reg.Измерения, reg.Ресурсы = coll("Склад"), coll("Номенклатура"), coll("Количество")
        kind = MagicMock()
        kind.Количество.return_value = 1
        kind.Получить.side_effect = lambda i: reg
        c = make_conn()
        c.c_v8.Метаданные.РегистрыНакопления = kind
        r = c.describe_metadata("РегистрыНакопления", "Продажи")
        self.assertEqual(r[0]["dimensions"], [{"name": "Номенклатура", "synonym": "Номенклатура_syn"}])
        self.assertEqual(r[0]["resources"][0]["name"], "Количество")
        with self.assertRaises(NotFoundError):
            c.describe_metadata("РегистрыНакопления", "Нема")

    def test_sanitize_select(self):
        self.assertIn("ПЕРВЫЕ 5", sanitize_select("ВЫБРАТЬ А ИЗ Б", 5))
        self.assertIn("ПЕРВЫЕ 5", sanitize_select("select top 100 a from b", 5))  # lowered
        self.assertIn("ПЕРВЫЕ 3", sanitize_select("ВЫБРАТЬ ПЕРВЫЕ 3 А ИЗ Б", 5))
        self.assertIn("РАЗЛИЧНЫЕ ПЕРВЫЕ 5", sanitize_select("ВЫБРАТЬ РАЗЛИЧНЫЕ А ИЗ Б", 5))
        for s_bad in ("УДАЛИТЬ Б", "ВЫБРАТЬ А ПОМЕСТИТЬ Т ИЗ Б", "ВЫБРАТЬ А ИЗ Б; ВЫБРАТЬ В ИЗ Г",
                      "ВЫБРАТЬ А ИЗ Б;УНИЧТОЖИТЬ Т"):
            with self.assertRaises(ValidationError, msg=s_bad):
                sanitize_select(s_bad, 5)
        sanitize_select('ВЫБРАТЬ "a;b" КАК X, УдалитьКонтактноеЛицо ИЗ Б', 5)  # ';' in literal / similar field names are fine

    def test_clamp_limit(self):
        self.assertEqual(clamp_limit(None), 1000)
        self.assertEqual(clamp_limit(10**9), 10000)
        with self.assertRaises(ValidationError):
            clamp_limit(0)


if __name__ == "__main__":
    unittest.main()


class SanitizeSelectHardeningTestCase(unittest.TestCase):
    def test_comment_marker_inside_literal_is_not_a_comment(self):
        s = sanitize_select('ВЫБРАТЬ "http://x" КАК U ИЗ Б', 5)
        self.assertIn('"http://x"', s)
        self.assertIn("ПЕРВЫЕ 5", s)

    def test_real_comment_removed(self):
        self.assertNotIn("DROP", sanitize_select("ВЫБРАТЬ А ИЗ Б // DROP everything\n", 5))

    def test_keyword_inside_literal_is_allowed_but_outside_is_not(self):
        sanitize_select('ВЫБРАТЬ "DELETE" КАК D ИЗ Б', 5)
        with self.assertRaises(ValidationError):
            sanitize_select("ВЫБРАТЬ А ИЗ Б // x\nПОМЕСТИТЬ Т", 5)

    def test_every_union_part_is_limited(self):
        s = sanitize_select("ВЫБРАТЬ А ИЗ Б ОБЪЕДИНИТЬ ВСЕ ВЫБРАТЬ РАЗЛИЧНЫЕ В ИЗ Г ОБЪЕДИНИТЬ ВЫБРАТЬ ПЕРВЫЕ 100 Д ИЗ Е", 7)
        self.assertEqual(s.count("ПЕРВЫЕ 7"), 3)

    def test_subquery_is_left_alone(self):
        s = sanitize_select("ВЫБРАТЬ А ИЗ (ВЫБРАТЬ Б КАК А ИЗ В) КАК Т", 7)
        self.assertEqual(s.count("ПЕРВЫЕ"), 1)

    def test_unclosed_literal_rejected(self):
        with self.assertRaises(ValidationError):
            sanitize_select('ВЫБРАТЬ "abc ИЗ Б', 5)


def test_query_column_named_like_a_selection_method_is_read_by_index():
    """`SELECT ... AS Количество` came back as '<bound method Количество of <COMObject ...>>' because the selection has a method of that name."""
    from _fakes import FakeV8, make_conn

    class Sel:
        def __init__(self):
            self.done = False

        def Next(self):
            r, self.done = not self.done, True
            return r

        def Количество(self):             # the method that shadowed the column
            raise AssertionError("must not be read as a column")

        def Get(self, i):
            return [5.0, "Товар"][i]

    class Res:
        Columns = type("C", (), {"Count": lambda s: 2, "Get": lambda s, i: type("N", (), {"Name": ["Количество", "Name"][i]})()})()

        def IsEmpty(self):
            return False

        def Select(self):
            return Sel()

    c = make_conn()
    q = type("Q", (), {"Text": "", "SetParameter": lambda s, k, v: None, "Execute": lambda s: Res()})()
    c.c_v8.NewObject = lambda name, *a: q
    assert c.query_rows("SELECT 1") == [{"Количество": 5.0, "Name": "Товар"}]


def test_no_query_reads_a_code_of_the_characteristics_catalog():
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "oneCInteraction"
    bad = []
    for f in root.glob("*.py"):
        t = f.read_text(encoding="utf8")
        for m in re.finditer(r"ХарактеристикиНоменклатуры[^\"]*", t):
            seg = t[max(0, m.start() - 160): m.end() + 160]
            if re.search(r"\bХ\.Код\b|SELECT\s+TOP\s+1\s+Код\b|Chars\.Код\b", seg):
                bad.append(f.name)
    assert not bad, bad
