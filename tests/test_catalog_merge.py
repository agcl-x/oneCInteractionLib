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


def test_move_stock_to_variety_needs_a_configured_document():
    conn, gw = make_catalog()
    r = conn.catalog.move_stock_to_variety([{"source_code": "00000010002", "target_variety_uuid": "var-1"}])
    assert r["results"][0]["reason_code"] == "document_not_configured" and r["results"][0]["stock_moved"][0]["qty"] == 7.0
    conn.catalog_documents["stock_move"] = {"document": "X", "table": "Товары", "header": {}, "row": {}}
    r = conn.catalog.move_stock_to_variety([{"source_code": "00000010002", "target_variety_uuid": "var-1"}], b_dryRunIn=False)
    assert st(r) == ["changed"] and total(gw, "p2") == 0 and gw.stock_of("variety", "var-1")[0]["qty"] == 12.0
    conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert total(gw, "p2") == 7.0 and gw.stock_of("variety", "var-1")[0]["qty"] == 5.0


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
