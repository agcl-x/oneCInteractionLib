import json

import pytest

from _fake_catalog import make_catalog
from oneCInteraction import ReadOnlyError, ValidationError
from oneCInteraction import catalog_edit
from oneCInteraction.catalog_edit import variety_name
from oneCInteraction.catalog_journal import Journal


def statuses(r):
    return [x["status"] for x in r["results"]]


# ---------- rules common to every tool ----------
def test_dry_run_is_default_and_writes_nothing():
    conn, gw = make_catalog()
    r = conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}])
    assert r["dry_run"] is True and r["operation"] is None and statuses(r) == ["would_change"]
    assert r["results"][0]["group_old"]["code"] == "00000000002" and r["results"][0]["group_new"]["code"] == "00000000003"
    assert gw.writes == [] and conn.catalog_journal.entries() == []


def test_read_only_connection_refuses_real_run_only():
    conn, gw = make_catalog(read_only=True)
    conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=True)
    with pytest.raises(ReadOnlyError):
        conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=False)
    assert gw.writes == []


def test_batch_is_limited_to_200_and_must_not_be_empty():
    conn, _ = make_catalog()
    with pytest.raises(ValidationError, match="200"):
        conn.catalog.move_products([{"code": "x", "group_code": "y"}] * 201)
    with pytest.raises(ValidationError):
        conn.catalog.move_products([])
    r = conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}] * 200)
    assert len(r["results"]) == 200


def test_bad_row_does_not_stop_the_batch():
    conn, _ = make_catalog()
    r = conn.catalog.move_products([{"code": "nope", "group_code": "00000000003"}, "text", {"code": "00000010001", "group_code": "00000000003"}])
    assert statuses(r) == ["error", "error", "would_change"]
    assert r["results"][0]["reason_code"] == "not_found" and r["summary"] == {"error": 2, "would_change": 1}


def test_missing_forbidden_code_stops_real_writes_but_not_dry_runs():
    conn, gw = make_catalog()
    conn.catalog_forbidden_codes = ("00000004525", "99999999999")
    r = conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}])
    assert "99999999999" in r["warnings"][0]
    with pytest.raises(ValidationError, match="99999999999"):
        conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=False)
    assert gw.writes == []


def test_time_budget_returns_the_rest_as_not_processed(monkeypatch):
    conn, _ = make_catalog()
    conn.catalog_time_budget = 5
    t = iter([0, 1, 2, 10, 11, 12, 13])
    monkeypatch.setattr(catalog_edit.time, "monotonic", lambda: next(t))
    r = conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}] * 4)
    assert statuses(r)[0] == "would_change" and "not_processed" in statuses(r) and r["incomplete"] is True


# ---------- move_products + undo ----------
def test_move_three_cards_then_undo():
    conn, gw = make_catalog()
    items = [{"code": c, "group_code": "00000000003", "expected_group_code": "00000000002"} for c in ("00000010001", "00000010002", "00000010003")]
    r = conn.catalog.move_products(items, b_dryRunIn=False)
    assert statuses(r) == ["changed"] * 3 and r["operation"] == 1 and r["results"][0]["op"] == "1.1"
    assert all(gw.nodes["nomenclature"][u]["parent_uuid"] == "g-empty" for u in ("p1", "p2", "p3"))
    e = conn.catalog_journal.entries("1")
    assert len(e) == 3 and e[0]["old"] == "g-sneak" and e[0]["new"] == "g-empty" and e[0]["code"] == "00000010001" and e[0]["ts"]
    u = conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert statuses(u) == ["changed"] * 3
    assert all(gw.nodes["nomenclature"][x]["parent_uuid"] == "g-sneak" for x in ("p1", "p2", "p3"))
    again = conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert statuses(again) == ["skipped"] * 3 and "Вже скасовано" in again["results"][0]["reason"]


def test_undo_dry_run_changes_nothing_and_row_undo_touches_one_entry():
    conn, gw = make_catalog()
    conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}, {"code": "00000010002", "group_code": "00000000003"}], b_dryRunIn=False)
    n = len(gw.writes)
    assert statuses(conn.catalog.undo_operation("1")) == ["would_change", "would_change"] and len(gw.writes) == n
    conn.catalog.undo_operation("1.2", b_dryRunIn=False)
    assert gw.nodes["nomenclature"]["p2"]["parent_uuid"] == "g-sneak" and gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-empty"


def test_undo_refuses_when_someone_changed_the_object_after():
    conn, gw = make_catalog()
    conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=False)
    gw.nodes["nomenclature"]["p1"]["parent_uuid"] = "g-other"           # changed by a person in 1C
    u = conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert statuses(u) == ["conflict"] and gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-other"


def test_undo_unknown_operation_and_other_database():
    conn, gw = make_catalog()
    with pytest.raises(Exception, match="не знайдено"):
        conn.catalog.undo_operation(77)
    conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=False)
    conn.s_oneCDatabasePath = "other_base"
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["error"]
    assert gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-empty"


def test_forbidden_groups_are_refused_with_subgroups():
    conn, gw = make_catalog()
    r = conn.catalog.move_products([
        {"code": "00000019999", "group_code": "00000000003"},            # card in a forbidden subgroup
        {"code": "00000010001", "group_code": "00000004530"},            # destination is a forbidden subgroup
        {"code": "00000010001", "group_code": "00000004661"}], b_dryRunIn=False)
    assert statuses(r) == ["forbidden"] * 3 and r["results"][0]["reason_code"] == "forbidden_group" and gw.writes == []


def test_move_expected_group_conflict_and_unchanged():
    conn, gw = make_catalog()
    r = conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003", "expected_group_code": "00000000004"},
                                    {"code": "00000010001", "group_code": "00000000002"}], b_dryRunIn=False)
    assert statuses(r) == ["conflict", "skipped"] and "00000000002" in r["results"][0]["reason"] and gw.writes == []


def test_move_rejects_group_code_and_deleted_card():
    conn, gw = make_catalog()
    gw.nodes["nomenclature"]["p3"]["deleted"] = True
    r = conn.catalog.move_products([{"code": "00000000002", "group_code": "00000000003"}, {"code": "00000010003", "group_code": "00000000003"}])
    assert statuses(r) == ["error", "error"]


# ---------- groups ----------
def test_create_group_returns_code_and_does_not_duplicate():
    conn, gw = make_catalog()
    r = conn.catalog.create_group([{"name": "Нова", "parent_code": "00000000001"}, {"name": "  кросівки ", "parent_code": "00000000001"},
                                   {"name": "Нова", "parent_code": "00000000001"}], b_dryRunIn=False)
    assert statuses(r) == ["changed", "skipped", "skipped"]
    assert r["results"][0]["code"].startswith("0000000") and r["results"][1]["code"] == "00000000002" and r["results"][2]["code"] == r["results"][0]["code"]
    assert sum(1 for w in gw.writes if w[0] == "create_group") == 1


def test_create_group_dry_run_sees_same_name_twice_and_forbidden_parent():
    conn, gw = make_catalog()
    r = conn.catalog.create_group([{"name": "Нова", "parent_code": "00000000001"}, {"name": "нова", "parent_code": "00000000001"},
                                   {"name": "X", "parent_code": "00000004530"}, {"name": ""}])
    assert statuses(r) == ["would_change", "skipped", "forbidden", "error"] and gw.writes == []


def test_create_root_group_and_undo_marks_it_deleted():
    conn, gw = make_catalog()
    r = conn.catalog.create_group([{"name": "Корінь"}], b_dryRunIn=False)
    u = r["results"][0]["uuid"]
    assert gw.nodes["nomenclature"][u]["parent_uuid"] == ""
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.nodes["nomenclature"][u]["deleted"] is True                  # not removed, only marked


def test_undo_of_created_group_refused_when_it_got_content():
    conn, gw = make_catalog()
    u = conn.catalog.create_group([{"name": "Корінь"}], b_dryRunIn=False)["results"][0]["uuid"]
    gw.nodes["nomenclature"]["p1"]["parent_uuid"] = u
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["conflict"]


def test_update_group_rename_move_cycle_duplicate_forbidden():
    conn, gw = make_catalog()
    r = conn.catalog.update_group([
        {"code": "00000000003", "name": "Нова назва", "expected_name": "Порожня"},
        {"code": "00000000001", "parent_code": "00000000001"},                      # into itself
        {"code": "00000000001", "parent_code": "00000000002"},                      # into its own subgroup
        {"code": "00000000003", "name": "Кросівки"},                                # sibling already has it
        {"code": "00000004530", "name": "x"},                                       # forbidden
        {"code": "00000000003", "parent_code": "00000004525"},                      # into forbidden
        {"code": "00000000003", "expected_name": "Інша", "name": "z"},
        {"code": "00000000002", "parent_code": ""}], b_dryRunIn=False)
    assert statuses(r) == ["changed", "error", "error", "error", "forbidden", "forbidden", "conflict", "changed"]
    assert [x.get("reason_code") for x in r["results"][1:4]] == ["cycle", "cycle", "duplicate"]
    assert gw.nodes["nomenclature"]["g-empty"]["name"] == "Нова назва" and gw.nodes["nomenclature"]["g-sneak"]["parent_uuid"] == ""
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.nodes["nomenclature"]["g-empty"]["name"] == "Порожня" and gw.nodes["nomenclature"]["g-sneak"]["parent_uuid"] == "g-shoes"


# ---------- deletion mark ----------
def test_deletion_mark_group_must_be_empty_and_is_reversible():
    conn, gw = make_catalog()
    r = conn.catalog.set_deletion_mark([{"object_type": "group", "code": "00000000002"}, {"object_type": "group", "code": "00000000003"},
                                        {"object_type": "group", "code": "00000004530"}, {"object_type": "product", "code": "00000010001"}], b_dryRunIn=False)
    assert statuses(r) == ["error", "changed", "forbidden", "changed"] and r["results"][0]["reason_code"] == "not_empty"
    assert gw.nodes["nomenclature"]["g-empty"]["deleted"] is True
    r2 = conn.catalog.set_deletion_mark([{"object_type": "group", "code": "00000000003", "value": False, "expected_marked": True}], b_dryRunIn=False)
    assert statuses(r2) == ["changed"] and gw.nodes["nomenclature"]["g-empty"]["deleted"] is False
    again = conn.catalog.set_deletion_mark([{"object_type": "group", "code": "00000000003", "value": False}])
    assert statuses(again) == ["skipped"]


def test_deletion_mark_value_only_when_unused():
    conn, gw = make_catalog()
    r = conn.catalog.set_deletion_mark([{"object_type": "property_value", "code": "000000947"},     # used by varieties
                                        {"object_type": "property_value", "code": "000000002"}], b_dryRunIn=False)
    assert statuses(r) == ["error", "changed"] and r["results"][0]["reason_code"] == "in_use" and r["results"][0]["usage"]["varieties"] == 3
    assert gw.nodes["value"]["vblue"]["deleted"] is True
    # the same code in two properties needs the property
    r = conn.catalog.set_deletion_mark([{"object_type": "property_value", "code": "000000010", "property_code": "000000004"}])
    assert statuses(r) == ["error"]


# ---------- properties and values ----------
def test_create_property_needs_known_assignment_and_does_not_duplicate():
    conn, gw = make_catalog(assignments={"card": "Номенклатура"})
    r = conn.catalog.create_property([{"name": "Матеріал", "for": "card", "value_type": "list"},
                                      {"name": "вага", "for": "card", "value_type": "number"},
                                      {"name": "Х", "for": "variety", "value_type": "list"},
                                      {"name": "Х", "for": "card", "value_type": "date"},
                                      {"name": "Х", "for": "variety", "value_type": "list", "assignment": "Характеристики"}], b_dryRunIn=False)
    assert statuses(r) == ["changed", "skipped", "error", "error", "changed"]
    assert r["results"][0]["code"].startswith("000000") and r["results"][1]["code"] == "000000006"
    assert "Є призначення" in r["results"][2]["reason"] and "Номенклатура" in r["results"][2]["reason"]
    assert gw.nodes["property"]["new-1"]["assignment_name"] == "Номенклатура" and gw.nodes["property"]["new-2"]["assignment_name"] == "Характеристики"
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.nodes["property"]["new-1"]["deleted"] is True


def test_update_property_rename_and_duplicates():
    conn, gw = make_catalog()
    r = conn.catalog.update_property([{"code": "000000029", "name": "Бренд", "expected_name": "Атрибут"},
                                      {"code": "000000029", "name": "Колір"},
                                      {"code": "000000004", "name": "Розмір"},
                                      {"code": "000000006", "name": "X", "expected_name": "Інше"}], b_dryRunIn=False)
    assert statuses(r) == ["changed", "error", "skipped", "conflict"] and gw.nodes["property"]["pr-attr"]["name"] == "Бренд"
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.nodes["property"]["pr-attr"]["name"] == "Атрибут"


def test_create_property_values_returns_existing_ignoring_case_and_spaces():
    conn, gw = make_catalog()
    r = conn.catalog.create_property_values([{"property_code": "000000001", "value": "  червоний "}, {"property_code": "000000001", "value": "Зелений"},
                                             {"property_code": "000000001", "value": "зелений"}, {"property_code": "000000001", "value": "Старий"},
                                             {"property_code": "000000006", "value": "1"}], b_dryRunIn=False)
    assert statuses(r) == ["skipped", "changed", "skipped", "error", "error"]
    assert r["results"][0]["code"] == "000000001" and r["results"][2]["code"] == r["results"][1]["code"]
    assert r["results"][3]["reason_code"] == "deleted_exists"
    assert sum(1 for w in gw.writes if w[0] == "create_value") == 1


def test_rename_property_value_refuses_duplicate_and_reports_usage_incl_forbidden():
    conn, gw = make_catalog()
    r = conn.catalog.rename_property_value([{"code": "000000001", "name": "Синій"}, {"code": "000000001", "name": "Бордовий", "expected_name": "Червоний"},
                                            {"code": "000000010", "name": "XL"}, {"code": "000000947", "name": "L"}], b_dryRunIn=False)
    assert statuses(r) == ["error", "changed", "changed", "error"]
    u = r["results"][1]["usage"]
    assert u["cards"] == 2 and u["cards_forbidden"] == 1 and u["varieties"] == 0     # allowed although a forbidden group uses it
    assert gw.nodes["value"]["vred"]["name"] == "Бордовий"
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.nodes["value"]["vred"]["name"] == "Червоний"


def test_rename_value_with_ambiguous_code_asks_for_property():
    conn, gw = make_catalog()
    gw.nodes["value"]["vsize2"]["code"] = "000000066"
    r = conn.catalog.rename_property_value([{"code": "000000066", "name": "Z"}, {"code": "000000066", "name": "Z", "property_code": "000000005"}])
    assert statuses(r) == ["error", "would_change"]


# ---------- set_property_values ----------
def sv(**kw):
    return {"object_type": "variety", "object_id": "var-1", "property_code": "000000004", **kw}


def test_variety_value_moved_to_other_duplicate_value_keeps_name_and_stock_untouched():
    conn, gw = make_catalog()
    r = conn.catalog.set_property_values([sv(expected_value_code="000000947", value_code="000000066")], b_dryRunIn=False)
    x = r["results"][0]
    assert x["status"] == "changed" and x["old_value"]["code"] == "000000947" and x["new_value"]["code"] == "000000066"
    assert x["name_old"] == "Розмір: M" and x["name_new"] == "Розмір: M" and x["op"] == "1.1" and x["checked"] is True
    assert gw.reg[("var-1", "pr-size")]["uuid"] == "v066"
    assert [w[0] for w in gw.writes] == ["set_object_value"]                       # no rename write needed, nothing else touched
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.reg[("var-1", "pr-size")]["uuid"] == "v947"


def test_variety_name_follows_the_value_and_undo_restores_both():
    conn, gw = make_catalog()
    r = conn.catalog.set_property_values([{**sv(object_id="var-3"), "value_code": "000000067"}], b_dryRunIn=False)
    assert r["results"][0]["status"] == "changed" and gw.nodes["variety"]["var-3"]["name"] == "Розмір: L"
    conn.catalog.undo_operation(conn.catalog_journal.last_operation(), b_dryRunIn=False)
    assert gw.nodes["variety"]["var-3"]["name"] == "Розмір: M" and gw.reg[("var-3", "pr-size")]["uuid"] == "v066"


def test_two_equal_varieties_of_one_product_are_refused():
    conn, gw = make_catalog()
    r = conn.catalog.set_property_values([{**sv(object_id="var-4"), "value_code": "000000066"},          # var-5 already has 066
                                          {**sv(object_id="var-2"), "value_code": "000000947"}])         # var-1 has 947 (same product)
    assert statuses(r) == ["error", "error"] and r["results"][0]["reason_code"] == "duplicate_variety" and "var-5" in r["results"][0]["reason"]


def test_dry_run_sees_clash_created_by_an_earlier_row_of_the_same_batch():
    conn, gw = make_catalog()
    r = conn.catalog.set_property_values([{**sv(object_id="var-2"), "value_code": "000000947", "clear": None},
                                          {**sv(object_id="var-1"), "value_code": "000000067"}])
    # row 1: var-2 L -> M(947) would clash with var-1 (947); row 2 var-1 -> L would clash with var-2 (still L)
    assert statuses(r) == ["error", "error"]
    r = conn.catalog.set_property_values([{**sv(object_id="var-1"), "value_code": "000000066"}, {**sv(object_id="var-2"), "value_code": "000000947"}])
    assert statuses(r) == ["would_change", "error"]        # 947 is now free but the name 'Розмір: M' is not
    assert gw.writes == []


def test_set_value_conflict_unknown_value_clear_typed_and_foreign_value():
    conn, gw = make_catalog()
    r = conn.catalog.set_property_values([
        sv(expected_value_code="000000067", value_code="000000066"),                      # conflict
        sv(value_code="000000001"),                                                       # belongs to another property
        sv(value_code="000000999"),                                                       # unknown
        {"object_type": "product", "object_id": "00000010002", "property_code": "000000006", "value": "43.5"},
        {"object_type": "product", "object_id": "00000010002", "property_code": "000000006", "value": "много"},
        {"object_type": "product", "object_id": "00000010001", "property_code": "000000001", "clear": True, "expected_value_code": "000000001"},
        {"object_type": "product", "object_id": "00000010001", "property_code": "000000001", "value_code": "000000001"},
        {"object_type": "product", "object_id": "00000010003", "property_code": "000000001", "expected_value_code": None, "value_code": "000000002"},
        sv(value_code="000000066", value_uuid="v066")], b_dryRunIn=False)
    assert statuses(r) == ["conflict", "error", "error", "changed", "error", "changed", "changed", "changed", "error"]
    assert gw.reg[("p2", "pr-weight")] == 43.5 and gw.reg[("p3", "pr-color")]["code"] == "000000002"
    assert r["results"][6]["status"] == "changed"        # p1's colour was cleared by row 6 so row 7 sets it again
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.reg[("p2", "pr-weight")] == 42.0 and ("p3", "pr-color") not in gw.reg


def test_set_value_forbidden_card_variety_and_shared_variety():
    conn, gw = make_catalog()
    r = conn.catalog.set_property_values([
        {"object_type": "product", "object_id": "00000019999", "property_code": "000000001", "value_code": "000000002"},
        sv(object_id="var-forb", value_code="000000066"),
        sv(object_id="var-shared", value_code="000000066"),
        sv(object_id="no-such-variety", value_code="000000066")], b_dryRunIn=False)
    assert statuses(r) == ["forbidden", "forbidden", "forbidden", "error"]
    assert [x.get("reason_code") for x in r["results"][:3]] == ["forbidden_group", "forbidden_group", "shared_owner"] and gw.writes == []


def test_clearing_the_last_property_of_a_variety_is_refused():
    conn, _ = make_catalog()
    assert statuses(conn.catalog.set_property_values([sv(clear=True)])) == ["error"]


def test_failed_second_write_rolls_the_row_back():
    conn, gw = make_catalog()
    gw.fail_on = ("set_attr", "name")
    r = conn.catalog.set_property_values([{**sv(object_id="var-3"), "value_code": "000000067"}], b_dryRunIn=False)
    assert statuses(r) == ["error"] and r["results"][0]["reason_code"] == "write_failed" and "відкочено" in r["results"][0]["reason"]
    assert gw.reg[("var-3", "pr-size")]["uuid"] == "v066" and gw.nodes["variety"]["var-3"]["name"] == "Розмір: M"


def test_variety_name_keeps_order_and_tells_same_named_properties_apart():
    old = [("u1", "Колір", "Червоний"), ("u2", "Розмір", "M")]
    assert variety_name([("u1", "Колір", "Синій"), ("u2", "Розмір", "M")], "Колір: Червоний, Розмір: M", old) == "Колір: Синій, Розмір: M"
    old2 = [("u2", "Розмір", "M"), ("u1", "Колір", "Червоний")]
    assert variety_name([("u2", "Розмір", "L"), ("u1", "Колір", "Червоний")], "Розмір: M, Колір: Червоний", old2) == "Розмір: L, Колір: Червоний"
    assert variety_name([("u1", "Колір", "Червоний")], "Колір: Червоний, Розмір: M", old) == "Колір: Червоний"            # a pair removed
    assert variety_name([("u1", "Колір", "Червоний"), ("u3", "Розмір", "L")], "Колір: Червоний", [("u1", "Колір", "Червоний")]) == "Колір: Червоний, Розмір: L"
    assert variety_name([("b", "Розмір", "1"), ("a", "Колір", "2")], "якась стара назва", old) == "Колір: 2, Розмір: 1"     # old name not ours: sorted
    assert variety_name([("a", "Розмір", "1"), ("b", "Розмір", "2")], "Розмір: 1, Розмір: 3", [("a", "Розмір", "1"), ("b", "Розмір", "3")]) == "Розмір: 1, Розмір: 2"


# ---------- assign property to groups ----------
def test_assign_property_to_groups_add_remove_and_forbidden():
    conn, gw = make_catalog()
    r = conn.catalog.assign_property_to_groups([
        {"property_code": "000000001", "group_codes": ["00000000002", "00000000003"]},
        {"property_code": "000000001", "group_codes": ["00000000002"]},
        {"property_code": "000000001", "group_codes": ["00000000003"], "assigned": False},
        {"property_code": "000000001", "group_codes": ["00000000003", "00000004530"]}], b_dryRunIn=False)
    assert statuses(r) == ["changed", "skipped", "changed", "forbidden"]
    assert r["results"][0]["groups_changed"] == ["00000000003"] and r["results"][0]["groups_unchanged"] == ["00000000002"]
    assert gw.assignments == {("pr-color", "g-sneak")}
    conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert gw.assignments == {("pr-color", "g-sneak")}


# ---------- journal ----------
def test_journal_survives_restart_and_tolerates_a_torn_last_line(tmp_path):
    f = tmp_path / "j" / "journal.jsonl"
    conn, gw = make_catalog()
    conn.catalog_journal_path = str(f)
    conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=False)
    with open(f, "a", encoding="utf-8") as fh:
        fh.write('{"operation": 2, "op": "2.1", "ki')                      # crash in the middle of a line
    j = Journal(str(f))
    assert j.last_operation() == 1 and len(j.entries("1")) == 1 and j.entries("1")[0]["new"] == "g-empty"
    assert j.new_operation("x") == 2
    conn2, gw2 = make_catalog()
    conn2.catalog_journal_path = str(f)
    gw2.nodes["nomenclature"]["p1"]["parent_uuid"] = "g-empty"
    assert statuses(conn2.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed"]       # undo works after a restart
    assert json.loads(open(f, encoding="utf-8").read().splitlines()[0])["operation_start"] == 1


def test_journal_view_lists_operations_and_entries():
    conn, _ = make_catalog()
    conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}], b_dryRunIn=False)
    v = conn.catalog.journal_view()
    assert v["operations"][0]["operation"] == 1 and v["operations"][0]["entries"] == 1 and v["operations"][0]["tool"] == "move_products"
    assert conn.catalog.journal_view("1")["entries"][0]["old"] == "g-sneak"


def test_describe_target_has_no_credentials():
    conn, _ = make_catalog()
    conn.s_password = "secret"
    assert conn.describe_target() == "file:fake_path"
    conn.s_oneCDatabasePath, conn.s_server, conn.s_database_name = None, "srv", "base"
    assert conn.describe_target() == "server:srv/base"


# ---------- attach_product_image ----------
def _png(n=64):
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * n


@pytest.fixture
def img_conn(monkeypatch):
    from oneCInteraction import image_fetch
    conn, gw = make_catalog()
    conn.catalog_image_hosts = ("shop.example.com",)
    st = {"fetched": [], "fail": {}}

    def fake_fetch(url, hosts, max_bytes, timeout, allow_http):
        st["fetched"].append(url)
        if url in st["fail"]:
            raise ValidationError(st["fail"][url])
        return image_fetch.FetchedImage(_png(), "image/png", ".png", "ab" * 32, url, url.rsplit("/", 1)[-1])
    monkeypatch.setattr(catalog_edit.image_fetch, "fetch_image", fake_fetch)
    return conn, gw, st


def test_attach_image_dry_run_reports_file_and_writes_nothing(img_conn):
    conn, gw, st = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/a/front.png"}])
    x = r["results"][0]
    assert statuses(r) == ["would_change"] and r["dry_run"] is True and r["operation"] is None
    assert x["file_name"] == "front.png" and x["size"] == len(_png()) and x["sha256"] == "ab" * 32 and x["content_type"] == "image/png" and x["main_old"] is None
    assert "_data" not in json.dumps(x, default=str) and gw.writes == [] and conn.catalog_journal.entries() == []


def test_attach_image_real_run_stores_file_sets_main_and_journals_without_bytes(img_conn):
    conn, gw, _ = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/a/front.jpeg", "name": "1.jpg"}], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and r["results"][0]["op"] == "1.1"
    u = r["results"][0]["image_uuid"]
    assert gw.main["p1"] == u and gw.blobs[u] == _png() and gw.nodes["image"][u]["file_name"] == "1.png"      # extension follows the real type
    e = conn.catalog_journal.entries("1")
    assert len(e) == 1 and e[0]["kind"] == "image" and e[0]["old"] == "" and e[0]["new"]["uuid"] == u and e[0]["new"]["source_url"].endswith("front.jpeg")
    assert "_data" not in e[0] and _png().hex() not in json.dumps(e[0])


def test_attach_image_skips_card_with_main_image_unless_replace(img_conn):
    conn, gw, st = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000010003", "url": "https://shop.example.com/n.png"}], b_dryRunIn=False)
    assert statuses(r) == ["skipped"] and r["results"][0]["reason_code"] == "has_main_image" and gw.writes == [] and st["fetched"] == []
    r = conn.catalog.attach_product_image([{"code": "00000010003", "url": "https://shop.example.com/n.png", "replace": True}], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and gw.main["p3"] != "img-old" and "img-old" in gw.nodes["image"] and not gw.nodes["image"]["img-old"]["deleted"]


def test_attach_image_deleted_main_image_counts_as_none(img_conn):
    conn, _, _ = img_conn
    assert statuses(conn.catalog.attach_product_image([{"code": "00000010011", "url": "https://shop.example.com/n.png"}])) == ["would_change"]


def test_attach_image_expected_main_image_conflict(img_conn):
    conn, gw, _ = img_conn
    ok = {"code": "00000010003", "url": "https://shop.example.com/n.png", "replace": True}
    assert statuses(conn.catalog.attach_product_image([{**ok, "expected_main_image": "img-old"}])) == ["would_change"]
    r = conn.catalog.attach_product_image([{**ok, "expected_main_image": ""}], b_dryRunIn=False)
    assert statuses(r) == ["conflict"] and gw.writes == []


def test_attach_image_refuses_forbidden_groups_without_downloading(img_conn):
    conn, gw, st = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000019999", "url": "https://shop.example.com/n.png"}, {"code": "00000019998", "url": "https://shop.example.com/n.png"}], b_dryRunIn=False)
    assert statuses(r) == ["forbidden", "forbidden"] and gw.writes == [] and st["fetched"] == []


def test_attach_image_bad_rows_do_not_stop_batch_and_report_reason(img_conn):
    conn, gw, st = img_conn
    st["fail"]["https://evil.io/x.png"] = "Сайт 'evil.io' не входить до дозволених"
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://evil.io/x.png"}, {"code": "00000010001", "url": "https://evil.io/x.png"},
                                           {"code": "nope", "url": "https://shop.example.com/n.png"}, {"code": "00000000002", "url": "https://shop.example.com/n.png"},
                                           {"code": "00000010002", "url": "https://shop.example.com/ok.png"}], b_dryRunIn=False)
    assert statuses(r) == ["error", "error", "error", "error", "changed"] and "не входить" in r["results"][0]["reason"]
    assert st["fetched"].count("https://evil.io/x.png") == 1                      # a failing URL is not retried inside the batch
    assert [w[0] for w in gw.writes] == ["create_image", "set_main_image"]


def test_attach_image_two_rows_for_one_card_second_is_skipped_in_dry_run(img_conn):
    conn, _, _ = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/1.png"}, {"code": "00000010001", "url": "https://shop.example.com/2.png"}])
    assert statuses(r) == ["would_change", "skipped"]


def test_attach_image_write_failure_leaves_no_orphan_and_card_unchanged(img_conn):
    conn, gw, _ = img_conn
    gw.fail_on = ("set_main_image", None)
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/1.png"}], b_dryRunIn=False)
    assert statuses(r) == ["error"] and r["results"][0]["reason_code"] == "write_failed" and "p1" not in gw.main
    img = [n for n in gw.nodes["image"].values() if n["owner_uuid"] == "p1"]
    assert len(img) == 1 and img[0]["deleted"] is True and conn.catalog_journal.entries() == []


def test_attach_image_undo_restores_previous_main_and_marks_new_deleted(img_conn):
    conn, gw, _ = img_conn
    conn.catalog.attach_product_image([{"code": "00000010003", "url": "https://shop.example.com/n.png", "replace": True},
                                       {"code": "00000010001", "url": "https://shop.example.com/m.png"}], b_dryRunIn=False)
    new3, new1 = gw.main["p3"], gw.main["p1"]
    assert statuses(conn.catalog.undo_operation(1)) == ["would_change"] * 2
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed"] * 2
    assert gw.main["p3"] == "img-old" and "p1" not in gw.main and gw.nodes["image"][new3]["deleted"] and gw.nodes["image"][new1]["deleted"]


def test_attach_image_undo_conflicts_when_main_image_changed_later(img_conn):
    conn, gw, _ = img_conn
    conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/m.png"}], b_dryRunIn=False)
    gw.main["p1"] = "img-old"
    r = conn.catalog.undo_operation(1, b_dryRunIn=False)
    assert statuses(r) == ["conflict"] and gw.main["p1"] == "img-old"


def test_attach_image_refused_on_read_only_connection(img_conn):
    conn2, _ = make_catalog(read_only=True)
    with pytest.raises(ReadOnlyError):
        conn2.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/n.png"}], b_dryRunIn=False)


def test_attach_image_real_fetch_refuses_when_no_hosts_configured():
    conn, gw = make_catalog()                       # catalog_image_hosts is empty by default
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/n.png"}])
    assert statuses(r) == ["error"] and "порожній" in r["results"][0]["reason"] and gw.writes == []


# ---------- renaming a value renames the varieties that carry it ----------
def _rename(conn, name="Medium", dry=True):
    return conn.catalog.rename_property_value([{"code": "000000947", "property_code": "000000004", "name": name}], b_dryRunIn=dry)


def test_rename_value_changes_only_that_part_of_variety_names_and_reports_skips():
    conn, gw = make_catalog()
    gw.nodes["variety"]["var-1"]["name"] = "Чорний, M"
    gw.nodes["variety"]["var-4"]["name"] = "рахунок вручну"          # hand-written: old text absent
    r = _rename(conn)
    row = r["results"][0]
    v = row["varieties"]
    assert row["status"] == "would_change" and gw.writes == []
    assert [(x["was"], x["becomes"]) for x in v["renames"]] == [("Чорний, M", "Чорний, Medium")]
    assert v["to_rename"] == 1 and v["skipped"]["forbidden"] == 1 and v["skipped"]["manual_name"] == 1 and v["skipped_total"] == 2
    assert v["skipped_list"]["manual_name"][0]["uuid"] == "var-4"
    r = _rename(conn, dry=False)
    assert r["results"][0]["status"] == "changed"
    assert gw.nodes["variety"]["var-1"]["name"] == "Чорний, Medium" and gw.nodes["variety"]["var-4"]["name"] == "рахунок вручну"
    assert gw.nodes["variety"]["var-forb"]["name"] == "Розмір: M"
    conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert gw.nodes["variety"]["var-1"]["name"] == "Чорний, M" and gw.nodes["value"]["v947"]["name"] == "M"


def test_rename_value_does_not_merge_varieties_that_would_get_equal_names():
    conn, gw = make_catalog()
    gw.nodes["variety"]["var-5"]["name"] = "Розмір: Medium"          # sibling of var-4 (both of pv3)
    v = _rename(conn)["results"][0]["varieties"]
    assert [x["uuid"] for x in v["skipped_list"]["duplicate"]] == ["var-4"] and v["skipped"]["duplicate"] == 1
    assert [x["uuid"] for x in v["renames"]] == ["var-1"]


def test_rename_in_name_replaces_whole_tokens_only():
    from oneCInteraction.catalog_edit_base import rename_in_name
    assert rename_in_name("Чорний, 140см", "140см", "140 см") == ("Чорний, 140 см", "")
    assert rename_in_name("Колір 1400, 140", "140", "150") == ("Колір 1400, 150", "")
    assert rename_in_name("Білий / чорний, 10 унцій", "10 унцій", "10 OZ") == ("Білий / чорний, 10 OZ", "")
    assert rename_in_name("ручна", "M", "L") == (None, "absent") and rename_in_name("M, M", "M", "L") == (None, "ambiguous")


def test_set_property_values_on_variety_replaces_only_the_old_text_in_the_name():
    conn, gw = make_catalog()
    gw.nodes["variety"]["var-3"]["name"] = "Синій, M, плюш"
    r = conn.catalog.set_property_values([{"object_type": "variety", "object_id": "var-3", "property_code": "000000004", "value_code": "000000067"}], b_dryRunIn=False)
    assert r["results"][0]["name_new"] == "Синій, L, плюш" and gw.nodes["variety"]["var-3"]["name"] == "Синій, L, плюш"
    gw.nodes["variety"]["var-3"]["name"] = "вручну"
    r = conn.catalog.set_property_values([{"object_type": "variety", "object_id": "var-3", "property_code": "000000004", "value_code": "000000066"}], b_dryRunIn=False)
    assert r["results"][0]["status"] == "changed" and "name_note" in r["results"][0] and gw.nodes["variety"]["var-3"]["name"] == "вручну"


# ---------- refresh_variety_names ----------
def _refresh(conn, uuids, dry=True, **kw):
    return conn.catalog.refresh_variety_names([{"variety_uuid": u, **kw} for u in uuids], b_dryRunIn=dry)


def test_refresh_variety_names_replaces_the_one_stale_part_and_undo_restores():
    conn, gw = make_catalog()
    gw.reg[("var-3", "pr-color")] = gw._desc("vblue")
    gw.nodes["variety"]["var-3"]["name"] = "Синій, L"                  # 'L' is stale: current size value is 'M'
    r = _refresh(conn, ["var-3"])
    x = r["results"][0]
    assert x["status"] == "would_change" and x["name_old"] == "Синій, L" and x["name_new"] == "Синій, M" and gw.writes == []
    r = _refresh(conn, ["var-3"], dry=False)
    assert gw.nodes["variety"]["var-3"]["name"] == "Синій, M" and gw.reg[("var-3", "pr-size")]["uuid"] == "v066"
    conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert gw.nodes["variety"]["var-3"]["name"] == "Синій, L"


def test_refresh_variety_names_skips_with_reasons():
    conn, gw = make_catalog()
    gw.nodes["variety"]["var-1"]["name"] = "8OZ, дефект"                 # hand-written
    gw.nodes["variety"]["var-5"]["name"] = "Розмір: L"                    # would become 'Розмір: M' = var-4's name
    r = _refresh(conn, ["var-1", "var-2", "var-5", "var-forb"])
    codes = [x.get("reason_code") for x in r["results"]]
    assert codes == ["manual_name", "unchanged", "duplicate_name", "forbidden_group"]
    assert all(x["name_new"] == x["name_old"] for x in r["results"])
    assert gw.writes == []


def test_refresh_variety_names_expected_name_conflict():
    conn, gw = make_catalog()
    assert _refresh(conn, ["var-1"], expected_name="інша")["results"][0]["status"] == "conflict"


# ---------- moving cards into the protected group on request ----------
def test_move_into_protected_group_needs_the_explicit_flag_and_is_undoable():
    conn, gw = make_catalog()
    base = {"code": "00000010001", "group_code": "00000004525"}
    r = conn.catalog.move_products([base, {**base, "allow_protected_target": False}, {"code": "00000010001", "group_code": "00000004661", "allow_protected_target": True}])
    assert statuses(r) == ["forbidden"] * 3 and "allow_protected_target" in r["results"][0]["reason"]
    assert gw.writes == []
    r = conn.catalog.move_products([{**base, "allow_protected_target": True}, {"code": "00000010002", "group_code": "00000004530", "allow_protected_target": True}])
    assert statuses(r) == ["would_change"] * 2 and r["results"][0]["protected_target"] is True and gw.writes == []
    r = conn.catalog.move_products([{**base, "allow_protected_target": True}], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-forb"
    conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-sneak"


def test_cards_already_in_protected_groups_are_never_moved_even_with_the_flag():
    conn, gw = make_catalog()
    r = conn.catalog.move_products([{"code": "00000019999", "group_code": "00000004525", "allow_protected_target": True},
                                    {"code": "00000019999", "group_code": "00000000003", "allow_protected_target": True}])
    assert statuses(r) == ["forbidden", "forbidden"]


def test_deleted_card_can_move_into_the_protected_group_and_keeps_its_mark():
    conn, gw = make_catalog()
    gw.nodes["nomenclature"]["p1"]["deleted"] = True
    plain = conn.catalog.move_products([{"code": "00000010001", "group_code": "00000000003"}])
    assert statuses(plain) == ["error"]                                   # without the flag a marked card is still refused
    item = {"code": "00000010001", "group_code": "00000004525", "allow_protected_target": True}
    r = conn.catalog.move_products([item], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and r["results"][0]["card_marked_deleted"] is True
    assert gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-forb" and gw.nodes["nomenclature"]["p1"]["deleted"] is True
    conn.catalog.undo_operation(r["operation"], b_dryRunIn=False)
    assert gw.nodes["nomenclature"]["p1"]["parent_uuid"] == "g-sneak" and gw.nodes["nomenclature"]["p1"]["deleted"] is True


# ---------- secondary images: set_as_main=false, list_product_images, set_main_product_image ----------
def test_attach_without_set_as_main_adds_file_and_keeps_main(img_conn):
    conn, gw, _ = img_conn
    row = {"code": "00000010003", "url": "https://shop.example.com/2.png", "set_as_main": False}
    r = conn.catalog.attach_product_image([row])
    assert statuses(r) == ["would_change"] and r["results"][0]["set_as_main"] is False and gw.writes == []
    r = conn.catalog.attach_product_image([row], b_dryRunIn=False)         # the card already has a main image: no skip, no replace needed
    u = r["results"][0]["image_uuid"]
    assert statuses(r) == ["changed"] and gw.main["p3"] == "img-old" and gw.blobs[u] == _png() and [w[0] for w in gw.writes] == ["create_image"]
    e = conn.catalog_journal.entries("1")[0]
    assert e["set_main"] is False and e["field"] == "add_image"
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed"]
    assert gw.nodes["image"][u]["deleted"] and gw.main["p3"] == "img-old"


def test_attach_without_set_as_main_on_card_without_main_does_not_create_one(img_conn):
    conn, gw, _ = img_conn
    conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/2.png", "set_as_main": False}], b_dryRunIn=False)
    assert "p1" not in gw.main and any(n["owner_uuid"] == "p1" for n in gw.nodes["image"].values())


def test_list_product_images_marks_main_forbidden_and_unsupported(img_conn):
    conn, gw, _ = img_conn
    gw.nodes["image"]["img-webp"] = {"uuid": "img-webp", "name": "x.webp", "file_name": "x.webp", "owner_uuid": "p3", "deleted": False}
    gw.nodes["image"]["img-f"] = {"uuid": "img-f", "name": "f.jpg", "file_name": "f.jpg", "owner_uuid": "p-forb", "deleted": False}
    r = conn.catalog.list_product_images(["00000010003", "00000019999", "nope", "00000010001"])
    d = {c["code"]: c for c in r["cards"]}
    assert r["not_found"] == ["nope"] and d["00000010001"]["images"] == [] and d["00000010001"]["main_image"] is None
    assert d["00000010003"]["main_image"] == "img-old" and d["00000019999"]["forbidden"] is True
    assert [(i["uuid"], i["is_main"], i["opens_in_1c"]) for i in d["00000010003"]["images"]] == [("img-old", True, True), ("img-webp", False, False)]
    with pytest.raises(ValidationError):
        conn.catalog.list_product_images([])


def _more_images(gw):
    gw.nodes["image"]["img-2"] = {"uuid": "img-2", "name": "2.png", "file_name": "2.png", "owner_uuid": "p3", "deleted": False}
    gw.nodes["image"]["img-webp"] = {"uuid": "img-webp", "name": "x.webp", "file_name": "x.webp", "owner_uuid": "p3", "deleted": False}


def test_set_main_product_image_dry_run_real_and_undo(img_conn):
    conn, gw, _ = img_conn
    _more_images(gw)
    row = {"code": "00000010003", "image_uuid": "img-2", "expected_main_image": "img-old"}
    r = conn.catalog.set_main_product_image([row])
    assert statuses(r) == ["would_change"] and r["results"][0]["main_old"] == "img-old" and gw.main["p3"] == "img-old" and gw.writes == []
    assert statuses(conn.catalog.set_main_product_image([row], b_dryRunIn=False)) == ["changed"] and gw.main["p3"] == "img-2"
    assert statuses(conn.catalog.set_main_product_image([row], b_dryRunIn=False)) == ["conflict"]          # main is img-2 now, not img-old
    assert statuses(conn.catalog.set_main_product_image([{"code": "00000010003", "image_uuid": "img-2"}], b_dryRunIn=False)) == ["skipped"]
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed"] and gw.main["p3"] == "img-old"


def test_set_main_product_image_refuses_foreign_deleted_unsupported_and_forbidden(img_conn):
    conn, gw, _ = img_conn
    _more_images(gw)
    gw.nodes["image"]["img-f"] = {"uuid": "img-f", "name": "f.jpg", "file_name": "f.jpg", "owner_uuid": "p-forb", "deleted": False}
    r = conn.catalog.set_main_product_image([
        {"code": "00000010001", "image_uuid": "img-2"},            # belongs to another card
        {"code": "00000010011", "image_uuid": "img-dead"},         # deleted
        {"code": "00000010003", "image_uuid": "img-webp"},         # 1C cannot open it
        {"code": "00000019999", "image_uuid": "img-f"},            # forbidden group
        {"code": "00000010003", "image_uuid": ""}], b_dryRunIn=False)
    assert statuses(r) == ["error", "error", "error", "forbidden", "error"]
    assert r["results"][2]["reason_code"] == "unsupported_format" and gw.writes == [] and gw.main["p3"] == "img-old"


def test_set_main_product_image_second_row_for_same_card_sees_the_first_in_dry_run(img_conn):
    conn, gw, _ = img_conn
    _more_images(gw)
    r = conn.catalog.set_main_product_image([{"code": "00000010003", "image_uuid": "img-2"}, {"code": "00000010003", "image_uuid": "img-2"}])
    assert statuses(r) == ["would_change", "skipped"]


# ---------- fix_product_images (files written without ВидДанных) ----------
def _broken(gw, uuid="img-bad", card="p1", name="1.jpg", kind=""):
    gw.nodes["image"][uuid] = {"uuid": uuid, "name": name, "file_name": name, "owner_uuid": card, "deleted": False, "kind": kind}
    gw.main[card] = uuid


def test_new_images_are_created_with_kind_image(img_conn):
    conn, gw, _ = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/a.png"}], b_dryRunIn=False)
    assert gw.nodes["image"][r["results"][0]["image_uuid"]]["kind"] == "Изображение"


def test_fix_product_images_sets_kind_only_where_empty_and_undo_restores(img_conn):
    conn, gw, _ = img_conn
    _broken(gw)
    gw.nodes["image"]["img-w"] = {"uuid": "img-w", "name": "x.webp", "file_name": "x.webp", "owner_uuid": "p1", "deleted": False, "kind": ""}
    rows = [{"code": "00000010001"}, {"code": "00000010003"}, {"code": "00000019999"}]
    r = conn.catalog.fix_product_images(rows)
    assert statuses(r) == ["would_change", "skipped", "forbidden"] and [f["file"] for f in r["results"][0]["files"]] == ["1.jpg"] and r["results"][0]["skipped_files"] == ["x.webp"] and gw.writes == []
    assert r["results"][1]["reason_code"] == "nothing_to_fix"
    assert statuses(conn.catalog.fix_product_images(rows, b_dryRunIn=False)) == ["changed", "skipped", "forbidden"]
    assert gw.nodes["image"]["img-bad"]["kind"] == "Изображение" and gw.nodes["image"]["img-w"]["kind"] == ""
    assert statuses(conn.catalog.fix_product_images(rows, b_dryRunIn=False))[0] == "skipped"            # idempotent
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed"] and gw.nodes["image"]["img-bad"]["kind"] == ""


def test_set_main_refuses_image_without_kind_and_list_shows_it(img_conn):
    conn, gw, _ = img_conn
    gw.nodes["image"]["img-bad"] = {"uuid": "img-bad", "name": "2.png", "file_name": "2.png", "owner_uuid": "p3", "deleted": False, "kind": ""}
    r = conn.catalog.set_main_product_image([{"code": "00000010003", "image_uuid": "img-bad"}])
    assert statuses(r) == ["error"] and r["results"][0]["reason_code"] == "image_kind_empty"
    img = {i["uuid"]: i for i in conn.catalog.list_product_images(["00000010003"])["cards"][0]["images"]}
    assert img["img-bad"]["opens_in_1c"] is False and img["img-old"]["opens_in_1c"] is True


def test_fix_product_images_converts_binary_storage_to_picture_and_undo_restores(img_conn):
    conn, gw, _ = img_conn
    _broken(gw, kind="Изображение")                       # kind is fine, but the content is ДвоичныеДанные
    gw.nodes["image"]["img-bad"]["storage"] = "binary"
    r = conn.catalog.fix_product_images([{"code": "00000010001"}])
    f = r["results"][0]["files"][0]
    assert statuses(r) == ["would_change"] and f["storage"] == "binary" and f["kind_empty"] is False and gw.writes == []
    assert statuses(conn.catalog.fix_product_images([{"code": "00000010001"}], b_dryRunIn=False)) == ["changed"]
    assert gw.nodes["image"]["img-bad"]["storage"] == "picture" and gw.nodes["image"]["img-bad"]["kind"] == "Изображение"
    assert statuses(conn.catalog.fix_product_images([{"code": "00000010001"}], b_dryRunIn=False)) == ["skipped"]
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed"] and gw.nodes["image"]["img-bad"]["storage"] == "binary"


def test_fix_product_images_does_both_fixes_in_one_row(img_conn):
    conn, gw, _ = img_conn
    _broken(gw)                                           # empty kind
    gw.nodes["image"]["img-bad"]["storage"] = "binary"
    conn.catalog.fix_product_images([{"code": "00000010001"}], b_dryRunIn=False)
    n = gw.nodes["image"]["img-bad"]
    assert (n["kind"], n["storage"]) == ("Изображение", "picture") and len(conn.catalog_journal.entries("1")) == 2


def test_set_main_refuses_binary_storage_and_list_can_show_storage_type(img_conn):
    conn, gw, _ = img_conn
    gw.nodes["image"]["img-b"] = {"uuid": "img-b", "name": "b.png", "file_name": "b.png", "owner_uuid": "p3", "deleted": False, "kind": "Изображение", "storage": "binary"}
    r = conn.catalog.set_main_product_image([{"code": "00000010003", "image_uuid": "img-b"}])
    assert statuses(r) == ["error"] and r["results"][0]["reason_code"] == "image_storage_binary"
    imgs = {i["uuid"]: i for i in conn.catalog.list_product_images(["00000010003"], True)["cards"][0]["images"]}
    assert imgs["img-b"]["storage_type"] == "binary" and imgs["img-old"]["storage_type"] == "picture"
    assert "storage_type" not in conn.catalog.list_product_images(["00000010003"])["cards"][0]["images"][0]


def test_attach_image_title_is_next_free_number_and_file_name_keeps_extension(img_conn):
    conn, gw, _ = img_conn
    for u, n in (("i1", "1"), ("i2", "--2257"), ("i3", "3.png")):
        gw.nodes["image"][u] = {"uuid": u, "name": n, "file_name": n + ".jpg", "owner_uuid": "p1", "deleted": False, "kind": "Изображение"}
    gw.nodes["image"]["i9"] = {"uuid": "i9", "name": "9", "file_name": "9.jpg", "owner_uuid": "p1", "deleted": True, "kind": "Изображение"}    # deleted: ignored
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/a/front.png", "set_as_main": False}], b_dryRunIn=False)
    n = gw.nodes["image"][r["results"][0]["image_uuid"]]
    assert n["name"] == "4" and n["file_name"] == "front.png"


def test_attach_image_first_file_is_number_one(img_conn):
    conn, gw, _ = img_conn
    r = conn.catalog.attach_product_image([{"code": "00000010001", "url": "https://shop.example.com/a/front.png"}])
    assert r["results"][0]["title"] == "1"


def test_rename_product_images_numbers_the_rest_and_undo_restores(img_conn):
    conn, gw, _ = img_conn
    for u, n, f in (("i1", "1", "a.jpg"), ("i2", "1.png", "1.png"), ("i3", "--2257", "b.jpg"), ("i4", "doc", "x.pdf")):
        gw.nodes["image"][u] = {"uuid": u, "name": n, "file_name": f, "owner_uuid": "p1", "deleted": False, "kind": "Изображение"}
    r = conn.catalog.rename_product_images([{"code": "00000010001"}])
    assert statuses(r) == ["would_change"] and [(f["old"], f["new"]) for f in r["results"][0]["files"]] == [("1.png", "2"), ("--2257", "3")] and gw.writes == []
    assert statuses(conn.catalog.rename_product_images([{"code": "00000010001"}], b_dryRunIn=False)) == ["changed"]
    assert [gw.nodes["image"][u]["name"] for u in ("i1", "i2", "i3", "i4")] == ["1", "2", "3", "doc"]
    assert statuses(conn.catalog.rename_product_images([{"code": "00000010001"}], b_dryRunIn=False)) == ["skipped"]
    assert statuses(conn.catalog.undo_operation(1, b_dryRunIn=False)) == ["changed", "changed"]
    assert [gw.nodes["image"][u]["name"] for u in ("i1", "i2", "i3")] == ["1", "1.png", "--2257"]
