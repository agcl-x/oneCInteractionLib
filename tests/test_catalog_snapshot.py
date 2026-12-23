from unittest.mock import MagicMock

import pytest

from _fakes import FakeRef, make_conn
from oneCInteraction import OneCError
from oneCInteraction.catalog_com import ComGateway
from oneCInteraction.catalog_edit import CatalogEditManager
from oneCInteraction.catalog_snapshot import HEADERS, iter_snapshot


def R(u):
    return FakeRef(u, s_uuid=u)


def conn_with(handler):
    conn = make_conn(handler, read_only=True)
    v8 = conn.c_v8
    v8.ChartsOfCharacteristicTypes = MagicMock()
    v8.InformationRegisters = MagicMock()
    for coll, name in ((v8.Catalogs, "Номенклатура"), (v8.Catalogs, "ХарактеристикиНоменклатуры"), (v8.ChartsOfCharacteristicTypes, "СвойстваОбъектов")):
        getattr(coll, name).GetRef.side_effect = lambda u: FakeRef("r", s_uuid=str(u))
    v8.NewObject = MagicMock(wraps=v8.NewObject)
    conn.catalog = CatalogEditManager(conn, ComGateway(conn))
    return conn, v8


def handler(text, params):
    if "ЭтоГруппа = ИСТИНА" in text:
        return [{"uuidRef": R("g1"), "Code": "00000000001", "Name": "Взуття", "Deleted": False, "parentRef": FakeRef(b_empty=True), "IsGroup": True},
                {"uuidRef": R("gf"), "Code": "00000004525", "Name": "Заборонена", "Deleted": False, "parentRef": FakeRef(b_empty=True), "IsGroup": True}]
    if "FROM ПланВидовХарактеристик.СвойстваОбъектов" in text:
        return [{"uuidRef": R("pr1"), "Code": "000000001", "Name": "Колір", "Deleted": False, "assignmentRef": R("a"), "AssignmentName": "Номенклатура"}]
    if "FROM Справочник.ЗначенияСвойствОбъектов" in text:
        return [{"uuidRef": R("v1"), "Code": "000000947", "Name": "M", "Deleted": False, "ownerRef": R("pr1"), "OwnerCode": "000000001"}] if params["Last"] == "" else []
    if "FROM Справочник.Номенклатура" in text and "Код > &Last" in text:
        return [{"uuidRef": R("p1"), "Code": "00000010001", "Article": "A1", "Name": "Мʼяч", "groupRef": R("g1"), "Deleted": False, "Unit": "шт."}] if params["Last"] == "" else []
    if "FROM Справочник.ХарактеристикиНоменклатуры" in text:
        return [{"uuidRef": R("c1"), "Code": "00000000101", "Name": "Розмір: M", "ownerRef": R("p1"), "Deleted": False}]
    if "З.Объект В (&O)" in text:
        return [{"objRef": R(o), "PropCode": "000000001", "PropName": "Колір", "ValText": "Білий", "valRef": R("v1"), "ValCode": "000000947"} for o in ("p1", "c1")]
    if "ТоварыНаСкладах" in text:
        return [{"prodRef": R("p1"), "charRef": R("c1"), "WhCode": "1", "Wh": "Основной", "Qty": 3.0}]
    if "ЦеныНоменклатуры" in text:
        return [{"prodRef": R("p1"), "charRef": R("c1"), "PT": "Розничная", "Price": 100.0, "Cur": "980"}]
    if "Штрихкоды" in text:
        return [{"prodRef": R("p1"), "charRef": R("c1"), "Code": "482000"}]
    return []


def test_snapshot_yields_every_table_with_codes_and_uuids_and_skips_forbidden():
    conn, v8 = conn_with(handler)
    conn.properties._value_kind = lambda ref: "catalog"
    pages = {}
    for table, header, rows in iter_snapshot(conn):
        assert header == HEADERS[table] and all(len(r) == len(header) for r in rows)
        pages.setdefault(table, []).extend(rows)
    assert set(pages) == set(HEADERS)
    assert [r[0] for r in pages["groups"]] == ["00000000001"]                       # forbidden group left out
    assert pages["products"][0][:3] == ["00000010001", "p1", "A1"] and pages["products"][0][4] == "00000000001"
    assert pages["varieties"][0][3] == "00000010001" and pages["stock"][0][-1] == 3.0
    assert {r[0] for r in pages["object_properties"]} == {"product", "variety"}
    assert pages["prices"][0][3:] == ["Розничная", 100.0, "980"] and pages["barcodes"][0][-1] == "482000"
    sent = [p for t, p in v8.l_queries if "Родитель В (&F)" in t]
    assert sent, "cards are filtered by the forbidden groups"


def test_snapshot_reports_a_truncated_page_instead_of_silently_losing_rows():
    conn, _ = conn_with(lambda t, p: [{"uuidRef": R("g1"), "Code": "1", "Name": "x", "Deleted": False, "parentRef": FakeRef(b_empty=True), "IsGroup": True}]
                        if "ЭтоГруппа = ИСТИНА" in t else [{"uuidRef": R("v"), "Code": "1", "Name": "x", "Deleted": False, "ownerRef": R("p"), "OwnerCode": "1"}] * 10000)
    with pytest.raises(OneCError, match="page_size"):
        list(iter_snapshot(conn, ["property_values"]))


def test_unknown_table_is_rejected():
    conn, _ = conn_with(handler)
    with pytest.raises(OneCError):
        list(iter_snapshot(conn, ["nope"]))
