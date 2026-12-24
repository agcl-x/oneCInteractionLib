from oneCInteraction.errors import OneCError
from _fake_catalog import make_catalog


def st(r):
    return [x["status"] for x in r["results"]]


def total(gw, p):
    return round(sum(x["qty"] for x in gw.stock_of("nomenclature", p)), 6)


def test_find_references_is_read_only():
    conn, gw = make_catalog()
    r = conn.catalog.find_references([{"object_type": "product", "object_id": "00000010010"}, {"object_type": "variety", "object_id": "var-1"}])
    assert st(r) == ["found", "found"] and gw.writes == []
    assert r["results"][0]["stock_total"] == 8.0 and r["results"][0]["varieties"] == 2
    assert r["results"][1]["stock_total"] == 5.0


def test_merge_varieties_dry_run_then_real_moves_stock_and_keeps_total():
    conn, gw = make_catalog()
    item = [{"source_uuid": "var-5", "target_uuid": "var-4"}]
    gw.stock_rows.append({"product": "pv3", "variety": "var-5", "wh": "w1", "qty": 4.0})
    before = total(gw, "pv3")
    r = conn.catalog.merge_varieties(item)
    assert st(r) == ["would_change"] and gw.writes == [] and gw.nodes["variety"]["var-5"]["deleted"] is False
    r = conn.catalog.merge_varieties(item, b_dryRunIn=False)
    assert st(r) == ["changed"] and total(gw, "pv3") == before
    assert gw.nodes["variety"]["var-5"]["deleted"] is True and gw.stock_of("variety", "var-5") == []
    assert {b["variety"] for b in gw.barcodes if b["owner"] == "pv3"} == {"var-4"}
    # undo restores everything
    u = conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert all(x["status"] in ("undone", "changed") for x in u["results"]), u
    assert gw.nodes["variety"]["var-5"]["deleted"] is False and total(gw, "pv3") == before
    assert gw.stock_of("variety", "var-5")[0]["qty"] == 4.0
    assert {b["id"]: b["variety"] for b in gw.barcodes}["b2"] == "var-5"


def test_merge_varieties_refuses_unequal_other_product_and_forbidden():
    conn, gw = make_catalog()
    r = conn.catalog.merge_varieties([{"source_uuid": "var-1", "target_uuid": "var-2"}, {"source_uuid": "var-1", "target_uuid": "var-3"},
                                      {"source_uuid": "var-forb", "target_uuid": "var-forb"}])
    assert [x.get("reason_code") for x in r["results"][:2]] == ["not_equal", "different_products"]
    assert r["results"][2]["status"] == "error"
    assert conn.catalog.merge_varieties([{"source_uuid": "var-1", "target_uuid": "var-forb"}])["results"][0]["reason_code"] == "different_products"
    assert gw.writes == []


def test_merge_varieties_rolls_back_when_stock_check_fails():
    conn, gw = make_catalog()
    gw.stock_rows.append({"product": "pv3", "variety": "var-5", "wh": "w1", "qty": 4.0})
    orig = gw.create_stock_document
    gw.create_stock_document = lambda *a, **k: (orig(*a, **k), gw.stock_rows.append({"product": "pv3", "variety": "var-4", "wh": "w1", "qty": 1.0}))[0]
    r = conn.catalog.merge_varieties([{"source_uuid": "var-5", "target_uuid": "var-4"}], b_dryRunIn=False)
    assert st(r) == ["error"] and gw.nodes["variety"]["var-5"]["deleted"] is False
    assert gw.docs and all(not d["posted"] for d in gw.docs.values())


def test_merge_products_refusals_and_move():
    conn, gw = make_catalog()
    gw.nodes["nomenclature"]["pv"]["name"] = "Товар з варіаціями"
    # source with stock refused
    r = conn.catalog.merge_products([{"source_code": "00000010002", "target_code": "00000010001"}])
    assert r["results"][0]["reason_code"] == "has_stock"
    gw.stock_rows = []
    gw.orders["p2"] = 1
    assert conn.catalog.merge_products([{"source_code": "00000010002", "target_code": "00000010001"}])["results"][0]["reason_code"] == "open_orders"
    gw.orders = {}
    # variety clash (both have 'Розмір: M')
    assert conn.catalog.merge_products([{"source_code": "00000010011", "target_code": "00000010012"}])["results"][0]["reason_code"] == "variety_clash"
    # prices differ
    gw.prices.append({"id": "pr4", "owner": "pv2", "variety": "var-3", "price_type": "Роздріб", "price": 1.0})
    gw.nodes["variety"]["var-3"]["name"] = "Розмір: S"
    gw.prices.append({"id": "pr5", "owner": "pv2", "variety": "", "price_type": "Опт", "price": 5.0})
    gw.prices.append({"id": "pr6", "owner": "pv", "variety": "", "price_type": "Опт", "price": 6.0})
    r = conn.catalog.merge_products([{"source_code": "00000010011", "target_code": "00000010010"}])
    assert r["results"][0]["reason_code"] == "prices_differ"
    gw.prices.remove(gw.prices[-1])
    gw.prices.remove(gw.prices[-1])
    gw.prices.remove(gw.prices[-1])
    assert conn.catalog.merge_products([{"source_code": "00000010011", "target_code": "00000010010"}])["results"][0]["status"] == "would_change"
    r = conn.catalog.merge_products([{"source_code": "00000010011", "target_code": "00000010010"}], b_dryRunIn=False)
    assert st(r) == ["changed"]
    assert gw.nodes["variety"]["var-3"]["owner_uuid"] == "pv" and gw.nodes["nomenclature"]["pv2"]["deleted"] is True
    conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert gw.nodes["variety"]["var-3"]["owner_uuid"] == "pv2" and gw.nodes["nomenclature"]["pv2"]["deleted"] is False


def _mv(conn, dry=True, **kw):
    return conn.catalog.move_stock_to_variety([{"source_code": "00000010012", "source_variety_uuid": "var-4", "target_variety_uuid": "var-1", **kw}], b_dryRunIn=dry)


def _two_warehouses(gw):
    gw.stock_rows += [{"product": "pv3", "variety": "var-4", "wh": "w2", "qty": 4.0}]


def test_move_stock_default_document_is_the_decomposition_and_dry_run_shows_documents():
    conn, gw = make_catalog()
    assert conn.catalog_documents["stock_move"]["kind"] == "decompose" and conn.catalog_documents["stock_move"]["document"] == "КомплектацияНоменклатуры"
    _two_warehouses(gw)
    x = _mv(conn)["results"][0]
    assert x["status"] == "would_change" and gw.writes == [] and x["documents_count"] == 2
    d = {r["warehouse_uuid"]: r for r in x["documents"]}
    assert d["w1"]["qty"] == 2.0 and d["w1"]["source_after"] == 0.0 and d["w1"]["target_before"] == 5.0 and d["w1"]["target_after"] == 7.0
    assert d["w2"]["qty"] == 4.0 and d["w2"]["target_before"] == 0.0 and d["w2"]["target_after"] == 4.0
    assert d["w1"]["comment"] == "Обʼєднання дублів: 00000010012 → 00000010010"


def test_move_stock_one_document_per_variety_and_warehouse_and_undo():
    conn, gw = make_catalog()
    _two_warehouses(gw)
    r = _mv(conn, dry=False)
    assert st(r) == ["changed"], r
    assert [w[:4] for w in gw.writes if w[0] == "create_decomposition"] == [("create_decomposition", "КомплектацияНоменклатуры", 2.0, "w1"), ("create_decomposition", "КомплектацияНоменклатуры", 4.0, "w2")]
    assert total(gw, "pv3") == 0 and sum(x["qty"] for x in gw.stock_of("variety", "var-1")) == 11.0
    u = conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert all(x["status"] == "changed" for x in u["results"]), u
    assert total(gw, "pv3") == 6.0 and sum(x["qty"] for x in gw.stock_of("variety", "var-1")) == 5.0


def test_move_stock_part_of_one_warehouse_and_default_comment_override():
    conn, gw = make_catalog()
    _two_warehouses(gw)
    r = _mv(conn, dry=False, warehouse_uuid="w2", qty=3, comment="тест")
    assert st(r) == ["changed"], r
    assert total(gw, "pv3") == 3.0 and [w[6] for w in gw.writes if w[0] == "create_decomposition"] == ["тест"]


def test_move_stock_stops_without_changes():
    conn, gw = make_catalog()
    _two_warehouses(gw)
    assert _mv(conn, qty=3)["results"][0]["reason_code"] == "warehouse_required"
    assert _mv(conn, warehouse_uuid="w1", qty=9)["results"][0]["reason_code"] == "insufficient_stock"
    gw.blocked[("pv3", "var-4", "w1")] = {"reserve": 1.0}
    assert _mv(conn)["results"][0]["reason_code"] == "reserved_or_ordered"
    gw.blocked = {("pv3", "var-4", ""): {"orders": {"ЗаказыПокупателей": 2.0}}}
    assert _mv(conn)["results"][0]["reason_code"] == "reserved_or_ordered"
    gw.blocked = {("pv3", "var-4", ""): {"unchecked": ["ТоварыВРезервеНаСкладах"]}}
    assert _mv(conn)["results"][0]["reason_code"] == "check_failed"
    gw.blocked = {}
    gw.units["pv3"] = [{"uuid": "u3", "name": "кг", "coef": 1.0, "class": "166"}]
    assert _mv(conn)["results"][0]["reason_code"] == "unit_differs"
    gw.units.pop("pv3")
    gw.stock_rows.append({"product": "pv3", "variety": "var-4", "wh": "w3", "qty": -1.0})
    assert _mv(conn)["results"][0]["reason_code"] == "negative_stock"
    gw.stock_rows.pop()
    r = conn.catalog.move_stock_to_variety([{"source_code": "00000019998", "target_variety_uuid": "var-1"}])
    assert r["results"][0]["reason_code"] == "forbidden_group"
    assert not [w for w in gw.writes if w[0] == "create_decomposition"]


def test_move_stock_needs_the_source_variety_when_stock_is_on_several():
    conn, gw = make_catalog()
    gw.stock_rows.append({"product": "pv3", "variety": "var-5", "wh": "w1", "qty": 1.0})
    r = conn.catalog.move_stock_to_variety([{"source_code": "00000010012", "target_variety_uuid": "var-1"}])
    assert r["results"][0]["reason_code"] == "source_variety_required"
    gw.units["p2"] = [dict(gw.units["pv"][0])]
    ok = conn.catalog.move_stock_to_variety([{"source_code": "00000010002", "target_variety_uuid": "var-1"}], b_dryRunIn=False)
    assert st(ok) == ["changed"] and total(gw, "p2") == 0 and sum(x["qty"] for x in gw.stock_of("variety", "var-1")) == 12.0


def test_deletion_mark_for_cards_and_varieties_only_with_zero_stock():
    conn, gw = make_catalog()
    r = conn.catalog.set_deletion_mark([{"object_type": "product", "code": "00000010002"}, {"object_type": "variety", "code": "var-1"},
                                        {"object_type": "product", "code": "00000010003"}, {"object_type": "product", "code": "00000019999"}], b_dryRunIn=False)
    assert [x.get("reason_code") or x["status"] for x in r["results"]] == ["has_stock", "has_stock", "changed", "forbidden_group"]
    assert gw.nodes["nomenclature"]["p3"]["deleted"] is True and gw.nodes["nomenclature"]["p2"]["deleted"] is False


def test_every_batch_tool_takes_items_and_dry_run_positionally():
    """MCP calls getattr(conn.catalog, name)(items, dry_run) for all of these: a different signature breaks the server."""
    import inspect

    from oneCInteraction.catalog_edit import CatalogEditManager
    names = ["create_group", "update_group", "move_products", "set_deletion_mark", "create_property", "update_property", "create_property_values",
             "rename_property_value", "set_property_values", "assign_property_to_groups", "find_references", "merge_varieties", "merge_products",
             "move_stock_to_variety", "refresh_variety_names", "attach_product_image", "undo_operation"]
    for n in names:
        inspect.signature(getattr(CatalogEditManager, n)).bind(None, [], True)


def test_find_references_accepts_the_dry_run_flag_of_the_common_call():
    conn, gw = make_catalog()
    r = conn.catalog.find_references([{"object_type": "product", "object_id": "00000010010"}], True)
    assert st(r) == ["found"]


# ---------- replace_product_in_documents ----------
def _repl(conn, dry=True, **kw):
    return conn.catalog.replace_product_in_documents([{"source_code": "00000010011", "target_code": "00000010010", **kw}], b_dryRunIn=dry)


def test_replace_dry_run_lists_documents_rows_stock_and_changes_nothing():
    conn, gw = make_catalog()
    r = _repl(conn)
    x = r["results"][0]
    assert x["status"] == "would_change" and gw.writes == [] and x["documents_count"] == 2
    assert {d["document"] for d in x["documents"]} == {"ЗаказПоставщику", "ПоступлениеТоваровУслуг"}
    row = x["documents"][0]["rows"][0]
    assert row["was"]["product"] == "00000010011" and row["becomes"]["product"] == "00000010010" and row["becomes"]["variety"] == "Розмір: M"
    assert x["to_repost"] == ["ЗаказПоставщику №00000000079"] and [p["document"] for p in x["price_documents"]] == ["УстановкаЦенНоменклатуры"]
    assert "визначити не можна" in x["cost_note"] and x["prices_untouched"] is True


def test_replace_edits_documents_keeps_stock_total_and_undo_restores():
    conn, gw = make_catalog()
    r = _repl(conn, dry=False)
    assert st(r) == ["changed"], r
    d = {x["uuid"]: x for x in gw.fdocs}
    assert d["d-order"]["lines"][0]["product"] == "pv" and d["d-order"]["lines"][0]["variety_uuid"] == "var-1" and d["d-order"]["lines"][0]["unit_uuid"] == "u-pv"
    assert d["d-recv"]["lines"][0]["product"] == "pv" and d["d-recv"]["posted"] is False
    assert d["d-price"]["lines"][0]["product"] == "pv2"                                    # price documents are not touched
    assert total(gw, "pv2") == 0 and total(gw, "pv") == 9.0
    assert sum(1 for e in conn.catalog_journal.entries() if e["kind"] == "docedit") == 2
    u = conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert all(x["status"] == "changed" for x in u["results"]), u
    assert d["d-order"]["lines"][0]["product"] == "pv2" and total(gw, "pv2") == 1.0 and total(gw, "pv") == 8.0 and d["d-order"]["lines"][0]["unit_uuid"] == "u-pv2"


def test_replace_stops_on_unit_variety_and_forbidden_without_changes():
    conn, gw = make_catalog()
    gw.units["pv"][0]["coef"] = 2.0
    assert _repl(conn)["results"][0]["reason_code"] == "unit_differs"
    gw.units["pv"][0]["coef"] = 1.0
    gw.nodes["variety"]["var-2"]["name"] = "x"
    gw.reg[("var-2", "pr-size")] = gw._desc("v947")                                       # two equal candidates
    assert _repl(conn)["results"][0]["reason_code"] == "variety_ambiguous"
    r = _repl(conn, variety_map=[{"source_variety_uuid": "var-3", "target_variety_uuid": "var-2"}])
    assert r["results"][0]["status"] == "would_change"
    gw.reg.pop(("var-2", "pr-size")); gw.reg.pop(("var-1", "pr-size"))
    assert _repl(conn)["results"][0]["reason_code"] == "variety_not_found"
    conn2, gw2 = make_catalog()
    assert conn2.catalog.replace_product_in_documents([{"source_code": "00000019998", "target_code": "00000010010"}])["results"][0]["reason_code"] == "forbidden_group"
    assert gw.writes == [] and gw2.writes == []


def test_replace_rolls_the_whole_pair_back_on_failure_and_names_the_reason():
    conn, gw = make_catalog()
    gw.stock_rows_before = copy_rows = [dict(r) for r in gw.stock_rows]
    orig = gw.edit_document
    calls = []

    def flaky(doc, uuid, *a):
        calls.append(uuid)
        if len(calls) == 2:
            raise OneCError("Дата документа в закритому періоді")
        return orig(doc, uuid, *a)
    gw.edit_document = flaky
    r = _repl(conn, dry=False)
    assert st(r) == ["error"] and r["results"][0]["reason_code"] == "period_closed"
    assert {x["uuid"]: x["lines"][0]["product"] for x in gw.fdocs if x["uuid"] != "d-price"} == {"d-order": "pv2", "d-recv": "pv2"}
    assert gw.stock_rows == copy_rows and conn.catalog_journal.entries() == []


def test_replace_checks_stock_after_posting():
    conn, gw = make_catalog()
    gw.post_drops_stock = True                                                            # the posting did not move the stock
    r = _repl(conn, dry=False)
    assert st(r) == ["error"] and r["results"][0]["reason_code"] == "stock_check_failed"
    assert total(gw, "pv2") == 1.0 and gw.fdocs[0]["lines"][0]["product"] == "pv2"


def test_replace_refuses_a_new_negative_balance():
    conn, gw = make_catalog()
    gw.stock_rows[:] = [r for r in gw.stock_rows if r["product"] != "pv2"]
    gw.stock_rows.append({"product": "pv2", "variety": "var-3", "wh": "w1", "qty": 1.0})
    gw.stock_rows.append({"product": "pv", "variety": "var-1", "wh": "w1", "qty": -3.0})         # target variety already below zero: no new minus is created
    gw.stock_rows.append({"product": "pv", "variety": "var-2", "wh": "w1", "qty": 0.0})
    assert st(_repl(conn, dry=False)) == ["changed"]
    conn2, gw2 = make_catalog()
    orig = gw2.edit_document

    def drain(doc, uuid, table, edits, posted):
        orig(doc, uuid, table, edits, posted)
        gw2.stock_rows.append({"product": "pv", "variety": "var-1", "wh": "w2", "qty": -1.0})
        gw2.stock_rows.append({"product": "pv2", "variety": "var-3", "wh": "w2", "qty": 1.0})
    gw2.edit_document = drain
    r = _repl(conn2, dry=False)
    assert st(r) == ["error"] and r["results"][0]["reason_code"] in ("negative_stock", "stock_check_failed")


def test_replace_moves_barcodes_of_source_to_target_and_undo_returns_them():
    conn, gw = make_catalog()
    gw.barcodes += [{"id": "bs1", "owner": "pv2", "variety": "var-3", "barcode": "777"}, {"id": "bs2", "owner": "pv2", "variety": "", "barcode": "888"}]
    x = _repl(conn)["results"][0]
    assert x["barcodes_to_move"] == 2 and x["barcodes_not_moved"] == []
    r = _repl(conn, dry=False)
    assert st(r) == ["changed"], r
    d = {b["id"]: b for b in gw.barcodes}
    assert d["bs1"]["owner"] == "pv" and d["bs1"]["variety"] == "var-1" and d["bs2"]["owner"] == "pv" and d["bs2"]["variety"] == ""
    u = conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert all(e["status"] == "changed" for e in u["results"]), u
    d = {b["id"]: b for b in gw.barcodes}
    assert d["bs1"]["owner"] == "pv2" and d["bs1"]["variety"] == "var-3" and d["bs2"]["owner"] == "pv2"


def test_pairs_marked_as_not_duplicates_are_not_merged_or_replaced():
    conn, gw = make_catalog()
    it = [{"code_a": "00000010010", "code_b": "00000010011", "reason": "різні бренди"}]
    assert conn.catalog.mark_not_duplicates(it)["results"][0]["status"] == "would_change" and conn.catalog.list_not_duplicates()["pairs"] == []
    assert conn.catalog.mark_not_duplicates(it, False)["results"][0]["status"] == "changed"
    assert conn.catalog.mark_not_duplicates(it, False)["results"][0]["status"] == "unchanged"
    pair = {"source_code": "00000010011", "target_code": "00000010010"}
    assert conn.catalog.merge_products([pair])["results"][0]["reason_code"] == "marked_not_duplicates"
    assert conn.catalog.replace_product_in_documents([pair])["results"][0]["reason_code"] == "marked_not_duplicates"
    assert conn.catalog.merge_products([{**pair, "ignore_not_duplicate_mark": True}])["results"][0].get("reason_code") != "marked_not_duplicates"
    assert conn.catalog.mark_not_duplicates([{**it[0], "code_a": "00000010011", "code_b": "00000010010", "remove": True}], False)["results"][0]["status"] == "changed"
    assert conn.catalog.merge_products([pair])["results"][0].get("reason_code") != "marked_not_duplicates"
    assert conn.catalog.mark_not_duplicates([{"code_a": "1", "code_b": "00000010010"}])["results"][0]["reason_code"] == "not_found"


def test_not_duplicates_file_survives_a_new_connection(tmp_path):
    from oneCInteraction.catalog_notdup import NotDuplicates
    p = str(tmp_path / "nd.json")
    NotDuplicates(p).add("2", "1", "x")
    assert NotDuplicates(p).has("1", "2") and NotDuplicates(p).entries()[0]["code_a"] == "1"


def test_move_stock_without_characteristic_to_a_card_and_from_a_card():
    conn, gw = make_catalog()
    r = conn.catalog.move_stock_to_variety([{"source_code": "00000010002", "target_code": "00000010001"}], b_dryRunIn=False)
    assert st(r) == ["changed"], r
    assert [x for x in gw.stock_of("nomenclature", "p1") if x["variety_uuid"] == ""][0]["qty"] == 7.0 and total(gw, "p2") == 0
    u = conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert all(x["status"] == "changed" for x in u["results"]), u
    assert total(gw, "p2") == 7.0 and total(gw, "p1") == 0
    # from the empty characteristic of a card that also has stock on a variety
    gw.stock_rows.append({"product": "pv3", "variety": "", "wh": "w1", "qty": 3.0})
    gw.units["p1"] = [dict(gw.units["pv3"][0])]
    it = {"source_code": "00000010012", "target_code": "00000010001"}
    assert conn.catalog.move_stock_to_variety([it])["results"][0]["reason_code"] == "source_variety_required"
    x = conn.catalog.move_stock_to_variety([{**it, "source_without_variety": True}])["results"][0]
    assert x["status"] == "would_change" and x["documents"][0]["qty"] == 3.0 and x["documents"][0]["target_variety"] is None
    assert conn.catalog.move_stock_to_variety([{"source_code": "00000010002"}])["results"][0]["reason_code"] == "invalid"
    assert conn.catalog.move_stock_to_variety([{**it, "source_without_variety": True, "source_variety_uuid": "var-4"}])["results"][0]["reason_code"] == "invalid"
