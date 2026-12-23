"""Snapshot of the catalog 'before' a migration: cards, groups, properties, values, varieties, their property values,
stock per warehouse, prices and barcodes. Codes and UUIDs in every row; forbidden groups (with subgroups) are left out.
Read only. `iter_snapshot` yields (table, header, rows) pages so a caller can write CSV files and report progress."""
from .errors import OneCError

TABLES = ("groups", "properties", "property_values", "products", "varieties", "object_properties", "stock", "prices", "barcodes")
HEADERS = {
    "groups": ["code", "uuid", "name", "parent_code", "parent_uuid", "deleted"],
    "properties": ["code", "uuid", "name", "assignment", "value_type", "deleted"],
    "property_values": ["code", "uuid", "property_code", "property_uuid", "name", "deleted"],
    "products": ["code", "uuid", "article", "name", "group_code", "group_uuid", "unit", "deleted"],
    "varieties": ["uuid", "code", "name", "product_code", "product_uuid", "deleted"],
    "object_properties": ["object_type", "object_code", "object_uuid", "product_code", "property_code", "property_name", "value_code", "value_uuid", "value_text"],
    "stock": ["product_code", "product_uuid", "variety_uuid", "warehouse_code", "warehouse", "quantity"],
    "prices": ["product_code", "product_uuid", "variety_uuid", "price_type", "price", "currency"],
    "barcodes": ["product_code", "product_uuid", "variety_uuid", "barcode"],
}
_MAX_ROWS = 10000


def _q(c_connIn, s_textIn: str, d_paramsIn: dict, n_pageIn: int) -> list:
    l_rows = c_connIn.query_rows(s_textIn, d_paramsIn, _MAX_ROWS)
    if len(l_rows) >= _MAX_ROWS:
        raise OneCError(f"Сторінка вивантаження дала {_MAX_ROWS}+ рядків і могла обрізатись: зменште page_size (зараз {n_pageIn}).")
    return l_rows


def iter_snapshot(c_connIn, l_tablesIn=None, n_pageIn: int = 1000):
    """Yields (table, header, [row lists]) pages. Tables: see TABLES (default all)."""
    l_tables = [t for t in TABLES if not l_tablesIn or t in l_tablesIn]
    bad = [t for t in (l_tablesIn or []) if t not in TABLES]
    if bad:
        raise OneCError(f"Невідомі таблиці знімка {bad}. Допустимі: {list(TABLES)}.")
    c_mgr = c_connIn.catalog
    c_gw = c_mgr.gw
    from .catalog_edit import _Ctx
    c_ctx = _Ctx(c_mgr)
    s_forbidden = sorted(c_ctx.forbidden)

    def forb():
        return c_gw._array([c_gw.ref("nomenclature", u) for u in s_forbidden])

    def gcode(s_uuid):
        return c_ctx.groups.get(s_uuid, {}).get("code", "")

    if "groups" in l_tables:
        yield "groups", HEADERS["groups"], [[g["code"], g["uuid"], g["name"], gcode(g["parent_uuid"]), g["parent_uuid"], g["deleted"]]
                                            for g in c_ctx.groups.values() if g["uuid"] not in c_ctx.forbidden]
    if "properties" in l_tables:
        l_rows = []
        for p in c_gw.properties_all():
            try:
                s_kind = c_gw.property_kind(p["uuid"])
            except Exception:  # noqa: BLE001
                s_kind = ""
            l_rows.append([p["code"], p["uuid"], p["name"], p["assignment_name"], s_kind, p["deleted"]])
        yield "properties", HEADERS["properties"], l_rows
    if "property_values" in l_tables:
        s_last = ""
        while True:
            l_r = _q(c_connIn, f"SELECT TOP {n_pageIn * 5} Ссылка AS uuidRef, Код AS Code, Наименование AS Name, ПометкаУдаления AS Deleted, Владелец AS ownerRef, "
                               "Владелец.Код AS OwnerCode FROM Справочник.ЗначенияСвойствОбъектов WHERE Код > &Last ORDER BY Код", {"Last": s_last}, n_pageIn)
            if not l_r:
                break
            yield "property_values", HEADERS["property_values"], [[r["Code"], r["uuidRef"], r["OwnerCode"], r["ownerRef"], r["Name"], r["Deleted"]] for r in l_r]
            s_last = l_r[-1]["Code"]
    need_cards = [t for t in ("products", "varieties", "object_properties", "stock", "prices", "barcodes") if t in l_tables]
    if not need_cards:
        return
    s_last = ""
    while True:
        l_cards = _q(c_connIn,
                     f"SELECT TOP {n_pageIn} Ссылка AS uuidRef, Код AS Code, Артикул AS Article, Наименование AS Name, Родитель AS groupRef, "
                     "ПометкаУдаления AS Deleted, ISNULL(БазоваяЕдиницаИзмерения.Наименование, \"\") AS Unit FROM Справочник.Номенклатура "
                     "WHERE ЭтоГруппа = ЛОЖЬ AND Код > &Last AND НЕ Родитель В (&F) ORDER BY Код", {"Last": s_last, "F": forb()}, n_pageIn)
        if not l_cards:
            break
        s_last = l_cards[-1]["Code"]
        d_code = {r["uuidRef"]: str(r["Code"]).strip() for r in l_cards}
        c_refs = c_gw._array([c_gw.ref("nomenclature", u) for u in d_code])
        if "products" in l_tables:
            yield "products", HEADERS["products"], [[d_code[r["uuidRef"]], r["uuidRef"], r["Article"], r["Name"], gcode(r["groupRef"]), r["groupRef"], r["Unit"], r["Deleted"]]
                                                    for r in l_cards]
        l_vars = []
        if any(t in l_tables for t in ("varieties", "object_properties", "stock", "prices", "barcodes")):
            l_vars = _q(c_connIn, "SELECT Ссылка AS uuidRef, \"\" AS Code, Наименование AS Name, Владелец AS ownerRef, ПометкаУдаления AS Deleted "
                                  "FROM Справочник.ХарактеристикиНоменклатуры WHERE Владелец В (&O)", {"O": c_refs}, n_pageIn)
        if "varieties" in l_tables:
            yield "varieties", HEADERS["varieties"], [[r["uuidRef"], str(r["Code"]).strip(), r["Name"], d_code.get(r["ownerRef"], ""), r["ownerRef"], r["Deleted"]] for r in l_vars]
        if "object_properties" in l_tables:
            d_vc = {r["uuidRef"]: (str(r["Code"]).strip(), d_code.get(r["ownerRef"], "")) for r in l_vars}
            for s_type, d_obj in (("product", {u: (c, c) for u, c in d_code.items()}), ("variety", d_vc)):
                if not d_obj:
                    continue
                l_pr = _q(c_connIn,
                          "SELECT З.Объект AS objRef, З.Свойство.Код AS PropCode, З.Свойство.Наименование AS PropName, PRESENTATION(З.Значение) AS ValText, "
                          "ВЫБОР КОГДА З.Значение ССЫЛКА Справочник.ЗначенияСвойствОбъектов ТОГДА З.Значение ИНАЧЕ NULL КОНЕЦ AS valRef, "
                          "ВЫБОР КОГДА З.Значение ССЫЛКА Справочник.ЗначенияСвойствОбъектов ТОГДА З.Значение.Код ИНАЧЕ NULL КОНЕЦ AS ValCode "
                          "FROM РегистрСведений.ЗначенияСвойствОбъектов AS З WHERE З.Объект В (&O)",
                          {"O": c_gw._array([c_gw.ref("nomenclature" if s_type == "product" else "variety", u) for u in d_obj])}, n_pageIn)
                yield "object_properties", HEADERS["object_properties"], [
                    [s_type, d_obj[r["objRef"]][0], r["objRef"], d_obj[r["objRef"]][1], str(r["PropCode"]).strip(), r["PropName"],
                     r.get("ValCode") or "", r.get("valRef") or "", r["ValText"]] for r in l_pr if r["objRef"] in d_obj]
        if "stock" in l_tables:
            l_s = _q(c_connIn, "SELECT О.Номенклатура AS prodRef, О.ХарактеристикаНоменклатуры AS charRef, О.Склад.Код AS WhCode, О.Склад.Наименование AS Wh, "
                               "О.КоличествоОстаток AS Qty FROM РегистрНакопления.ТоварыНаСкладах.Остатки(, Номенклатура В (&O)) AS О WHERE О.КоличествоОстаток <> 0",
                     {"O": c_refs}, n_pageIn)
            yield "stock", HEADERS["stock"], [[d_code.get(r["prodRef"], ""), r["prodRef"], r["charRef"], str(r["WhCode"]).strip(), r["Wh"], r["Qty"]] for r in l_s]
        if "prices" in l_tables:
            l_p = _q(c_connIn, "SELECT Ц.Номенклатура AS prodRef, Ц.ХарактеристикаНоменклатуры AS charRef, Ц.ТипЦен.Наименование AS PT, Ц.Цена AS Price, "
                               "Ц.Валюта.Код AS Cur FROM РегистрСведений.ЦеныНоменклатуры.СрезПоследних(, Номенклатура В (&O)) AS Ц",
                     {"O": c_refs}, n_pageIn)
            yield "prices", HEADERS["prices"], [[d_code.get(r["prodRef"], ""), r["prodRef"], r["charRef"], r["PT"], r["Price"], r["Cur"]] for r in l_p]
        if "barcodes" in l_tables:
            l_b = _q(c_connIn, "SELECT Ш.Владелец AS prodRef, Ш.ХарактеристикаНоменклатуры AS charRef, Ш.Штрихкод AS Code FROM РегистрСведений.Штрихкоды AS Ш "
                               "WHERE Ш.Владелец В (&O)", {"O": c_refs}, n_pageIn)
            yield "barcodes", HEADERS["barcodes"], [[d_code.get(r["prodRef"], ""), r["prodRef"], r["charRef"], r["Code"]] for r in l_b]
