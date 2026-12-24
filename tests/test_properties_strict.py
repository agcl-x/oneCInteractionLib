"""Strict property/value resolution (no silent creation) on fake COM objects; nothing touches a real base."""
import unittest
from unittest.mock import MagicMock

from _fakes import make_conn, FakeRef
from oneCInteraction import Characteristic, Nomenclature, Property, ReadOnlyError, ValidationError
from oneCInteraction._normalize import closest, norm
from oneCInteraction.structures import WriteResult


class Prod:
    def IsEmpty(self):
        return False


def typed_ref(s_name, s_tag="cat"):
    c = FakeRef(s_name, s_uuid=f"uuid-{s_name}")
    c.ТипЗначения = MagicMock()
    c.ТипЗначения.ContainsType = lambda t: t == s_tag
    return c


def make_world(l_extraRows=None, **kw):
    """Props: Колір (catalog: Чорний, Білий), Розмір (catalog: 42, XL latin, M), Вага (number)."""
    d_props = {"Колір": (typed_ref("Колір"), ["Чорний", "Білий"]),
               "Розмір": (typed_ref("Розмір"), ["42", "XL", "M"]),
               "Вага": (typed_ref("Вага", "num"), [])}
    d_vals = {n: [(FakeRef(v), v) for v in l] for n, (_, l) in d_props.items()}

    def handler(s_text, d_params):
        if "&SearchVal" in s_text:
            return [{"Ref": r, "DeletionMark": False, "Assignment": FakeRef(), "AssignmentName": "Справочник \"Характеристики номенклатуры\""}
                    for n, (r, _) in d_props.items() if n == d_params["SearchVal"]]
        if "ЗначенияСвойствОбъектов AS Значения" in s_text:
            return [{"Ref": r, "Name": v} for n, (pr, _) in d_props.items() if pr is d_params["Owner"] for r, v in d_vals[n]]
        if "СвойстваОбъектов AS Свойства" in s_text:
            return [{"Ref": r, "Name": n, "AssignmentName": "Справочник \"Характеристики номенклатуры\""} for n, (r, _) in d_props.items()]
        return (l_extraRows or (lambda t, p: []))(s_text, d_params)

    c = make_conn(handler, **kw)
    c.c_v8.TypeOf = lambda x: "bool" if x is True else "num" if isinstance(x, int) else "str" if isinstance(x, str) else "cat"
    c.c_v8.InformationRegisters, c.c_v8.ChartsOfCharacteristicTypes = MagicMock(), MagicMock()
    c.c_v8.rs = rs = MagicMock()
    rs.Count.return_value = 0
    c.c_v8.InformationRegisters.ЗначенияСвойствОбъектов.CreateRecordSet.return_value = rs
    return c


def nothing_created(c):
    c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.assert_not_called()
    c.c_v8.ChartsOfCharacteristicTypes.СвойстваОбъектов.CreateItem.assert_not_called()
    c.c_v8.rs.Add.assert_not_called()
    c.c_v8.rs.Write.assert_not_called()


class NormalizeTestCase(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(norm("  Чорний\u00a0 "), norm("чорний"))
        self.assertEqual(norm("XL"), norm("ХL"))  # Latin X vs Cyrillic Х
        self.assertEqual(norm("42.0"), norm("42,0"))
        self.assertEqual(norm("42,0"), "42")
        self.assertEqual(norm("Мʼяч"), norm("М'яч"))
        self.assertEqual(norm("Ёлка"), norm("елка"))
        self.assertEqual(norm("Ко\u200bлір"), "колір")

    def test_closest(self):
        self.assertEqual(closest("Чорный", ["Білий", "Чорний"])[0], "Чорний")
        self.assertEqual(closest("zzz", ["Білий"]), [])


class StrictWriteTestCase(unittest.TestCase):
    def write(self, c, l_props, **kw):
        return c.properties.write_batch(Prod(), l_props, b_createMissingIn=kw.pop("b_createMissingIn", False), **kw)

    def test_1_typo_in_property_name(self):
        c = make_world(read_only=False)
        r = self.write(c, [{"name": "Колiр", "value": "Чорний"}])  # Latin i
        self.assertEqual(r.d_fields["properties"], [{"name": "Колір", "value": "Чорний"}])
        c.c_v8.ChartsOfCharacteristicTypes.СвойстваОбъектов.CreateItem.assert_not_called()
        c.c_v8.rs.Write.assert_called_once()

    def test_2_case_of_value_uses_canonical(self):
        c = make_world(read_only=False)
        r = self.write(c, [{"name": "Колір", "value": "чорний"}])
        self.assertEqual(r.d_fields["properties"][0]["value"], "Чорний")
        self.assertEqual(r.d_fields["created"], [])
        c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.assert_not_called()

    def test_3_cyrillic_x_vs_latin(self):
        c = make_world(read_only=False)
        r = self.write(c, [{"name": "Розмір", "value": "ХL"}])
        self.assertEqual(r.d_fields["properties"][0]["value"], "XL")
        c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.assert_not_called()

    def test_4_numbers(self):
        c = make_world(read_only=False)
        for s_val in ("42.0", "42,0"):
            r = self.write(c, [{"name": "Розмір", "value": s_val}])
            self.assertEqual(r.d_fields["properties"][0]["value"], "42")
        c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.assert_not_called()

    def test_5_unknown_value_is_atomic_error(self):
        c = make_world(read_only=False)
        with self.assertRaises(ValidationError) as ctx:
            self.write(c, [{"name": "Колір", "value": "Чорний"}, {"name": "Розмір", "value": "Чорний-99"}])
        self.assertIn("Чорний-99", str(ctx.exception))
        self.assertIn("42", str(ctx.exception))  # suggestions
        nothing_created(c)
        with self.assertRaises(ValidationError) as ctx:  # unknown property
            self.write(c, [{"name": "Колір", "value": "Чорний"}, {"name": "Колор", "value": "x"}])
        self.assertIn("Колір", str(ctx.exception))
        nothing_created(c)

    def test_6_create_allowed_reports_created(self):
        c = make_world(read_only=False)
        r = self.write(c, [{"name": "Колір", "value": "Зелений"}, {"name": "Новина", "value": "так"}], b_createMissingIn=True)
        self.assertEqual([(d["kind"], d["name"]) for d in r.d_fields["created"]],
                         [("value", "Колір"), ("property", "Новина"), ("value", "Новина")])
        self.assertEqual(c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.call_count, 2)
        c.c_v8.ChartsOfCharacteristicTypes.СвойстваОбъектов.CreateItem.assert_called_once()

    def test_legacy_none_creates_and_returns_list(self):
        c = make_world(read_only=False)
        r = c.properties.write_batch(Prod(), [{"name": "Колір", "value": "Зелений"}])
        self.assertEqual(r, [{"name": "Колір", "value": "Зелений"}])
        c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.assert_called_once()

    def test_7_number_property_written_as_number(self):
        c = make_world(read_only=False)
        r = self.write(c, [{"name": "Вага", "value": "4,50"}])
        self.assertEqual(r.d_fields["properties"][0]["value"], "4,50")
        self.assertEqual(c.c_v8.rs.Add.return_value.Значение, 4.5)
        c.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem.assert_not_called()
        with self.assertRaises(ValidationError):
            self.write(c, [{"name": "Вага", "value": "важкий"}])

    def test_9_read_only_and_dry_run(self):
        c = make_world()  # read_only=True
        with self.assertRaises(ReadOnlyError):
            self.write(c, [{"name": "Колір", "value": "Чорний"}])
        r = self.write(c, [{"name": "Колір", "value": "чорний"}, {"name": "Розмір", "value": "99"}], b_dryRunIn=True)
        self.assertIsInstance(r, WriteResult)
        self.assertEqual(r.d_resolved["properties"][0]["value"], "Чорний")
        self.assertEqual(len(r.l_errors), 1)
        nothing_created(c)

    def test_resolve_and_list_values(self):
        c = make_world()
        r = c.properties.resolve("колiр", "чорний")
        self.assertEqual((r["property"]["found"], r["property"]["name"], r["value"]["found"], r["value"]["name"], r["value"]["value_type"]),
                         (True, "Колір", True, "Чорний", "catalog"))
        r = c.properties.resolve("Колір", "Чорный")
        self.assertFalse(r["value"]["found"])
        self.assertEqual(r["value"]["suggestions"], ["Чорний"])
        self.assertEqual(c.properties.resolve("Кольр", "x")["property"]["suggestions"], ["Колір"])
        self.assertEqual(c.properties.resolve("Вага", "3")["value"]["value_type"], "number")
        self.assertEqual(c.properties.list_values("Розмір"), ["42", "M", "XL"])


class CreateAndVarietyTestCase(unittest.TestCase):
    def test_create_dry_run_shows_missing_with_suggestions(self):
        c = make_world(read_only=False)
        c.c_v8.found("КлассификаторЕдиницИзмерения")
        n = Nomenclature("Футболка", "A-1", [], s_unitIn="шт.", l_propertiesIn=[Property("Колір", "чорний"), Property("Розмір", "L")])
        r = c.nomenclature.create(n, b_dryRunIn=True)
        self.assertEqual(r.d_resolved["properties"][0]["value"], "Чорний")
        self.assertEqual(len(r.l_errors), 1)
        self.assertIn("'L'", r.l_errors[0])
        with self.assertRaises(ValidationError):
            c.nomenclature.create(n)
        c.c_v8.Catalogs.Номенклатура.CreateItem.assert_not_called()

    def test_8_variety_other_order_reuses_existing(self):
        def extra(s_text, d_params):
            if "ХарактеристикиНоменклатуры AS Х" in s_text:
                return [{"Code": "7", "Name": "Колір: Чорний, Розмір: 42", "uuidRef": FakeRef(s_uuid="u7"), "PropName": "Колір", "ValName": "Чорний"},
                        {"Code": "7", "Name": "Колір: Чорний, Розмір: 42", "uuidRef": FakeRef(s_uuid="u7"), "PropName": "Розмір", "ValName": "42.0"}]
            return []
        c = make_world(extra, read_only=False)
        c.nomenclature._product_ref = lambda s: Prod()
        r = c.nomenclature.add_variety("A", [Characteristic("Розмір", "42"), Characteristic("колір", "чорний")], {"Розничная": 5})
        self.assertEqual((r.s_uuid, r.s_code), ("u7", "u7"))
        self.assertIn("наявну", r.l_warnings[-2])
        c.c_v8.Catalogs.ХарактеристикиНоменклатуры.CreateItem.assert_not_called()
        c.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument.assert_not_called()
        self.assertEqual(r.d_fields["name"], "Чорний, 42")
        with self.assertRaises(ValidationError):
            c.nomenclature.add_variety("A", [Characteristic("Розмір", "42"), Characteristic("Колір", "Чорний")], b_reuseExistingIn=False)

    def test_variety_missing_value_is_error(self):
        c = make_world(read_only=False)
        c.nomenclature._product_ref = lambda s: Prod()
        with self.assertRaises(ValidationError):
            c.nomenclature.add_variety("A", [Characteristic("Колір", "Бірюзовий")])
        c.c_v8.Catalogs.ХарактеристикиНоменклатуры.CreateItem.assert_not_called()

    def test_list_for_product(self):
        def extra(s_text, d_params):
            return [{"Code": "7", "Name": "n", "uuidRef": FakeRef(s_uuid="u7"), "PropName": "Колір", "ValName": "Чорний"}] if "ХарактеристикиНоменклатуры AS Х" in s_text else []
        c = make_world(extra)
        c.nomenclature._product_ref = lambda s: Prod()
        self.assertEqual(c.characteristics.list_for_product("A"),
                         [{"code": "u7", "name": "n", "uuid": "u7", "properties": [{"name": "Колір", "value": "Чорний"}]}])


if __name__ == "__main__":
    unittest.main()


class CharacteristicAssignmentTestCase(unittest.TestCase):
    """A property of the same name exists twice: for the card («Номенклатура») and for characteristics. A variety must get the second one."""
    def _conn(self):
        r_card, r_char = FakeRef(s_uuid="p-card"), FakeRef(s_uuid="p-char")

        def handler(s_text, d_params):
            if "&SearchVal" in s_text:
                return [{"Ref": r_card, "DeletionMark": False, "Assignment": FakeRef(), "AssignmentName": 'Справочник "Номенклатура"'},
                        {"Ref": r_char, "DeletionMark": False, "Assignment": FakeRef(), "AssignmentName": 'Справочник  "Характеристики номенклатуры"'}]
            return []
        return make_conn(handler), r_card, r_char

    def test_a_variety_gets_the_characteristic_property_a_card_the_card_one(self):
        c, r_card, r_char = self._conn()
        self.assertIs(c.properties._resolve_property_ref("Колір", None, True)[0], r_char)
        self.assertIs(c.properties._resolve_property_ref("Колір", None, False)[0], r_card)
        self.assertIs(c.properties._find_property("Колір", None, {}, True)["ref"], r_char)

    def test_without_a_characteristic_property_nothing_is_found_for_a_variety(self):
        c = make_conn(lambda t, p: [{"Ref": FakeRef(), "DeletionMark": False, "Assignment": FakeRef(), "AssignmentName": 'Справочник "Номенклатура"'}]
                      if "&SearchVal" in t else [])
        self.assertIsNone(c.properties._resolve_property_ref("Колір", None, True)[0])
