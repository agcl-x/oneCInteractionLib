from types import SimpleNamespace
"""ComGateway against the fake COM object: checks the calls it makes (no 1C database is available to the tests)."""
from unittest.mock import MagicMock

import pytest

from _fakes import FakeRef, make_conn
from oneCInteraction import OneCError
from oneCInteraction.catalog_com import ComGateway


def gateway(rows=None):
    conn = make_conn(rows, read_only=False)
    v8 = conn.c_v8
    v8.ChartsOfCharacteristicTypes = MagicMock()
    v8.InformationRegisters = MagicMock()
    v8.Catalogs.Номенклатура.GetRef.return_value = FakeRef("ref-n", s_uuid="u-n")
    v8.Catalogs.ЗначенияСвойствОбъектов.GetRef.return_value = FakeRef("ref-v", s_uuid="u-v")
    v8.ChartsOfCharacteristicTypes.СвойстваОбъектов.GetRef.return_value = FakeRef("ref-p", s_uuid="u-p")
    return conn, ComGateway(conn), v8


def test_nodes_by_codes_sends_an_array_and_builds_nodes():
    rows = [{"uuidRef": FakeRef(s_uuid="AAA"), "Code": " 00000010001 ", "Name": "Кросівки", "Deleted": False,
             "parentRef": FakeRef(s_uuid="BBB"), "IsGroup": False}]
    conn, gw, v8 = gateway(rows)
    out = gw.nodes_by_codes("nomenclature", ["00000010001"])
    n = out["00000010001"][0]
    assert n == {"uuid": "aaa", "code": "00000010001", "name": "Кросівки", "deleted": False, "parent_uuid": "bbb", "is_group": False}
    text, params = v8.l_queries[0]
    assert "Справочник.Номенклатура" in text and "Код В (&C)" in text and "C" in params


def test_create_group_uses_create_folder_and_sets_parent():
    conn, gw, v8 = gateway()
    folder = v8.Catalogs.Номенклатура.CreateFolder.return_value
    folder.Ссылка = FakeRef("new", s_uuid="NEW-UUID")
    folder.Код = "00000012345"
    folder.Наименование = "Нова"
    n = gw.create_group("Нова", "u-parent")
    assert n["code"] == "00000012345" and n["uuid"] == "new-uuid" and n["is_group"] and n["parent_uuid"] == "u-parent"
    folder.Write.assert_called_once()
    assert folder.Родитель is v8.Catalogs.Номенклатура.GetRef.return_value


def test_set_attr_parent_to_root_uses_empty_ref_and_writes_once():
    conn, gw, v8 = gateway()
    obj = v8.Catalogs.Номенклатура.GetRef.return_value = MagicMock(IsEmpty=lambda: False)
    gw.set_attr("nomenclature", "u1", "parent", "")
    assert obj.GetObject.return_value.Родитель is v8.Catalogs.Номенклатура.EmptyRef.return_value
    obj.GetObject.return_value.Write.assert_called_once_with()
    gw.set_attr("nomenclature", "u1", "deletion_mark", True)
    assert obj.GetObject.return_value.ПометкаУдаления is True


def test_set_attr_write_failure_becomes_onec_error():
    conn, gw, v8 = gateway()
    obj = v8.Catalogs.Номенклатура.GetRef.return_value = MagicMock(IsEmpty=lambda: False)
    obj.GetObject.return_value.Write.side_effect = Exception("мутабельне значення")
    with pytest.raises(OneCError, match="Не вдалося записати"):
        gw.set_attr("nomenclature", "u1", "name", "x")


class _Rec:
    def __init__(self, obj=None, prop=None, val=None):
        self.Объект, self.Свойство, self.Значение = obj, prop, val


class _Set:
    """RecordSet stand-in that refuses a filter on Свойство like the real 1C did."""
    def __init__(self, rows):
        self.rows, self.written, self.filter = rows, None, []
        outer = self

        class _F:
            def __getattr__(self, name):
                if name != "Объект":
                    raise AssertionError(f"filter on {name}")
                return SimpleNamespace(Set=lambda v: outer.filter.append(v))
        self.Filter = _F()

    def Read(self): pass
    def Count(self): return len(self.rows)
    def Get(self, i): return self.rows[i]
    def Add(self): self.rows.append(_Rec()); return self.rows[-1]
    def Delete(self, r): self.rows.remove(r)
    def Write(self, replace): self.written = (replace, list(self.rows))


def test_set_object_value_filters_by_object_only_and_rewrites_the_set(monkeypatch):
    conn, gw, v8 = gateway()
    monkeypatch.setattr("oneCInteraction.catalog_com.uuid_of", lambda c, r: getattr(r, "uid", "?"))
    monkeypatch.setattr(gw, "ref", lambda kind, u: SimpleNamespace(uid=u))
    other, mine = _Rec("o", SimpleNamespace(uid="u-other"), "keep"), _Rec("o", SimpleNamespace(uid="u-p"), "old")
    rs = _Set([other, mine])
    v8.InformationRegisters.ЗначенияСвойствОбъектов.CreateRecordSet.return_value = rs
    gw.set_object_value("nomenclature", "u-n", "u-p", 5)
    assert mine.Значение == 5 and other.Значение == "keep" and rs.written[0] is True and rs.written[1] == [other, mine]
    gw.set_object_value("nomenclature", "u-n", "u-p", None)
    assert rs.written[1] == [other]
    gw.set_object_value("nomenclature", "u-n", "u-p", "new")
    assert rs.written[1][-1].Значение == "new" and rs.written[1][-1].Свойство.uid == "u-p" and len(rs.written[1]) == 2


def test_variety_queries_do_not_use_a_code_field():
    conn, gw, v8 = gateway()
    assert "Код" not in gw._cols("variety").replace("Код AS", "X") and 'NULL AS Code' in gw._cols("variety")
    assert "Код AS Code" in gw._cols("nomenclature")
    from oneCInteraction.catalog_com import to_node
    assert to_node("variety", {"uuidRef": "u1", "Code": ""})["code"] == "u1"


def test_assignment_schema_reports_real_fields_when_names_differ():
    conn, gw, v8 = gateway()
    md = v8.Метаданные.РегистрыСведений.НазначенияСвойствОбъектов
    md.Измерения.Количество.return_value = 2
    md.Измерения.Получить.side_effect = lambda i: MagicMock(Имя=["Набор", "Группа"][i])
    md.Ресурсы.Количество.return_value = 0
    with pytest.raises(OneCError, match="Набор.*Группа"):
        gw.assignment_schema()
    conn.catalog_assignment_register = {"name": "НазначенияСвойствОбъектов", "property": "Набор", "object": "Группа"}
    assert gw.assignment_schema()["dimensions"] == ["Набор", "Группа"]


def test_no_query_has_an_empty_column_before_as():
    """A '"" AS Code' inside a Python string silently turned into ' AS Code' once: check the sources and the texts really sent."""
    import pathlib
    import re
    for f in pathlib.Path(__file__).parent.parent.joinpath("src", "oneCInteraction").glob("catalog_*.py"):
        assert not re.search(r",\s*AS\s", f.read_text(encoding="utf-8")), f.name
    conn, gw, v8 = gateway()
    gw.varieties_with_props("u-n")
    gw.varieties_using_value("u-v")
    gw.variety_names(["u-n"])
    assert v8.l_queries and all(not re.search(r"(^|,)\s*AS\s", q[0] if isinstance(q, tuple) else str(q)) for q in v8.l_queries)


def test_document_rows_probes_the_sections_and_maps_the_rows():
    def rows(text, params):
        if "WHERE Т.Номенклатура = &P" in text and "Документ.ЗаказПоставщику.Товары" in text:
            return [{"docRef": FakeRef(s_uuid="d1"), "Num": "00000000079", "Dt": "2022-02-10T18:31:42", "Posted": True, "Del": False, "Line": 11, "varRef": FakeRef(s_uuid="v1"), "VarName": "36",
                     "unitRef": FakeRef(s_uuid="u1"), "UnitName": "Пара", "UnitCoef": 1, "classRef": FakeRef(s_uuid="c1"), "Qty": 2, "Sum": 148}]
        return []
    conn, gw, v8 = gateway(rows)
    l_docs = gw.document_rows("u-n")
    assert len(l_docs) == 1 and l_docs[0]["doc"] == "ЗаказПоставщику" and l_docs[0]["posted"] is True
    assert l_docs[0]["lines"][0] == {"line": 11, "variety_uuid": "v1", "variety_name": "36", "unit_uuid": "u1", "unit_name": "Пара", "unit_coef": 1,
                                     "unit_class": "c1", "qty": 2, "sum": 148}
    assert any(s["doc"] == "УстановкаЦенНоменклатуры" and s["readonly"] for s in gw.doc_sections())


# ---------- what the storage holds: the COM connector has no TypeOf, so the type is found another way ----------
class _Strict:
    """COM object that exposes only the listed members (like a real dispatch object: unknown names raise)."""

    def __init__(self, *l_names):
        self._names = set(l_names)

    def __getattr__(self, s_name):
        if s_name in self._names:
            return lambda *a: None
        raise AttributeError(s_name)


class _NoTypeV8:
    """c_v8 without TypeOf / ТипЗнч, as the real connector."""

    def __init__(self, c_valIn):
        self.val = c_valIn

    def String(self, x):
        return str(x)


def _storage_gateway(c_valIn):
    conn, gw, v8 = gateway()
    ref = MagicMock()
    ref.IsEmpty = lambda: False
    ref.Хранилище.Get.return_value = c_valIn
    v8.Catalogs.ХранилищеДополнительнойИнформации.GetRef.return_value = ref
    conn.c_v8 = _Wrapped(v8, c_valIn)
    return gw


class _Wrapped:
    """The prepared fake v8 for everything except the type functions, which do not exist."""

    def __init__(self, c_v8In, c_valIn):
        self._v8, self.val = c_v8In, c_valIn

    def __getattr__(self, s_name):
        if s_name in ("TypeOf", "ТипЗнч"):
            raise AttributeError(s_name)
        return getattr(self._v8, s_name)


def test_image_storage_type_without_typeof_uses_members():
    for members, expect in ((("Write", "Size"), "binary"), (("Write", "Format", "Width"), "picture"), (("Write", "GetBinaryData"), "picture"), (("Write",), "unknown")):
        assert _storage_gateway(_Strict(*members)).image_storage_type("u")[0] == expect
    assert _storage_gateway(None).image_storage_type("u") == ("empty", "")


def test_image_storage_type_uses_type_name_when_available():
    conn, gw, v8 = gateway()
    ref = MagicMock()
    ref.IsEmpty = lambda: False
    ref.Хранилище.Get.return_value = object()
    v8.Catalogs.ХранилищеДополнительнойИнформации.GetRef.return_value = ref
    v8.TypeOf = lambda x: "type"
    v8.String = MagicMock(side_effect=lambda t: "Двоичные данные")
    assert gw.image_storage_type("u")[0] == "binary"
    v8.String = MagicMock(side_effect=lambda t: "Картинка")
    assert gw.image_storage_type("u")[0] == "picture"


def test_type_of_tries_the_russian_name():
    from oneCInteraction._com import type_of

    class V8:
        def ТипЗнч(self, x):
            return "T:" + str(x)
    assert type_of(V8(), 5) == "T:5"
    with pytest.raises(AttributeError):
        type_of(_Strict(), 5)
