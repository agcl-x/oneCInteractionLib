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


def test_set_object_value_replaces_clears_and_adds():
    conn, gw, v8 = gateway()
    rs = v8.InformationRegisters.ЗначенияСвойствОбъектов.CreateRecordSet.return_value
    rs.Count.return_value = 1
    rec = rs.Get.return_value
    gw.set_object_value("nomenclature", "u-n", "u-p", {"uuid": "u-v"})
    rs.Filter.Объект.Set.assert_called_once()
    rs.Filter.Свойство.Set.assert_called_once()
    assert rec.Значение is v8.Catalogs.ЗначенияСвойствОбъектов.GetRef.return_value
    rs.Write.assert_called_with(True)
    gw.set_object_value("nomenclature", "u-n", "u-p", None)
    rs.Clear.assert_called_once()
    rs.Count.return_value = 0
    gw.set_object_value("nomenclature", "u-n", "u-p", 5)
    assert rs.Add.return_value.Значение == 5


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
