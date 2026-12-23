"""Catalog editing for migration work: groups, cards, properties and their values, variations.

Rules of every tool (see `CatalogEditManager`):
  * dry_run=True by default: nothing is written, every row shows 'was' / 'will be';
  * batches of up to MAX_BATCH items, a result per row (changed | would_change | skipped | conflict | forbidden | error);
  * an optional `expected_*` old value per row: when the database holds another one, the row is a 'conflict' and is skipped;
  * cards, varieties and groups inside the forbidden groups (Connection.catalog_forbidden_codes, with all subgroups) are refused;
  * objects are found by code, property values by code or UUID, varieties by UUID (names are not unique in this base);
  * every write goes to the journal (operation number, time, object, old and new value) and can be undone by number;
  * nothing is deleted, only marked for deletion (and the mark can be removed).
Talking to 1C is the gateway's job (catalog_com.ComGateway); this module holds the rules and can be tested with a fake gateway."""
import re
import time

from . import image_fetch
from ._normalize import norm
from .catalog_journal import Journal
from .catalog_merge import CatalogMergeMixin
from .catalog_replace import CatalogReplaceMixin
from .errors import NotFoundError, OneCError, ValidationError
from .log import log_sys

MAX_BATCH = 200
DEFAULT_FORBIDDEN_CODES = ("00000004525", "00000004661")
VALUE_TYPES = ("list", "number", "string", "boolean")


from .catalog_edit_base import _Plan, _s, _view, _vkey, _vtext, _vview, rename_in_name, variety_name  # noqa: F401


class _Ctx:
    """State of one batch: groups tree in memory, forbidden set, caches, and the effects of earlier rows of the same
    batch (so a dry run of 200 rows sees what the first rows would do to the later ones)."""

    def __init__(self, c_mgrIn):
        self.gw, self.mgr = c_mgrIn.gw, c_mgrIn
        self.groups = {g["uuid"]: g for g in self.gw.groups()}
        self.missing_forbidden, l_roots = [], []
        for s_code in c_mgrIn.conn.catalog_forbidden_codes:
            g = next((g for g in self.groups.values() if g["code"] == s_code), None)
            (l_roots.append(g["uuid"]) if g else self.missing_forbidden.append(s_code))
        self.forbidden = set(l_roots)
        b_grow = True
        while b_grow:
            b_grow = False
            for g in self.groups.values():
                if g["uuid"] not in self.forbidden and g["parent_uuid"] in self.forbidden:
                    self.forbidden.add(g["uuid"])
                    b_grow = True
        self.cards, self.card_uuids, self.varieties, self.props = {}, {}, {}, None
        self.values, self.obj_props, self.owner_varieties, self.pkind, self.assigned = {}, {}, {}, {}, {}
        self.n_virtual = 0

    # ---- groups ----------------------------------------------------------
    def group(self, s_codeIn: str) -> dict:
        l_hit = [g for g in self.groups.values() if g["code"] == s_codeIn]
        if not l_hit:
            raise NotFoundError(f"Групу з кодом '{s_codeIn}' не знайдено.")
        return l_hit[0]

    def children(self, s_parentUuidIn: str) -> list:
        return [g for g in self.groups.values() if g["parent_uuid"] == (s_parentUuidIn or "") and not g["deleted"]]

    def is_under(self, s_uuidIn: str, s_ancestorUuidIn: str) -> bool:
        """True when s_uuidIn is s_ancestorUuidIn or one of its descendants."""
        n = 0
        while s_uuidIn and n < 100:
            if s_uuidIn == s_ancestorUuidIn:
                return True
            s_uuidIn = self.groups.get(s_uuidIn, {}).get("parent_uuid", "")
            n += 1
        return False

    def add_group(self, d_groupIn: dict) -> None:
        self.groups[d_groupIn["uuid"]] = d_groupIn

    def virtual_uuid(self) -> str:
        self.n_virtual += 1
        return f"virtual:{self.n_virtual}"

    # ---- cards / varieties -----------------------------------------------
    def card(self, s_codeIn: str) -> dict:
        l_hit = self.cards.get(s_codeIn)
        if l_hit is None:
            raise NotFoundError(f"Картку з кодом '{s_codeIn}' не знайдено.")
        if len(l_hit) > 1:
            raise ValidationError(f"Код '{s_codeIn}' неоднозначний ({len(l_hit)} об'єктів).")
        return l_hit[0]

    def card_by_uuid(self, s_uuidIn: str):
        if s_uuidIn not in self.card_uuids:
            self.card_uuids[s_uuidIn] = self.gw.nodes_by_uuid("nomenclature", [s_uuidIn]).get(s_uuidIn)
        return self.card_uuids[s_uuidIn]

    def variety(self, s_uuidIn: str) -> dict:
        if s_uuidIn not in self.varieties:
            self.varieties[s_uuidIn] = self.gw.nodes_by_uuid("variety", [s_uuidIn]).get(s_uuidIn)
        if self.varieties[s_uuidIn] is None:
            raise NotFoundError(f"Варіацію з UUID '{s_uuidIn}' не знайдено.")
        return self.varieties[s_uuidIn]

    def in_forbidden(self, d_cardIn: dict) -> bool:
        return d_cardIn.get("parent_uuid", "") in self.forbidden

    # ---- properties / values ---------------------------------------------
    def all_props(self) -> list:
        if self.props is None:
            self.props = self.gw.properties_all()
        return self.props

    def prop(self, s_codeIn: str) -> dict:
        l_hit = [p for p in self.all_props() if p["code"] == s_codeIn]
        if not l_hit:
            raise NotFoundError(f"Властивість з кодом '{s_codeIn}' не знайдено.")
        if len(l_hit) > 1:
            raise ValidationError(f"Код властивості '{s_codeIn}' неоднозначний.")
        if l_hit[0]["deleted"]:
            raise ValidationError(f"Властивість '{s_codeIn}' позначена на видалення.")
        return l_hit[0]

    def prop_kind(self, d_propIn: dict) -> str:
        if d_propIn["uuid"] not in self.pkind:
            self.pkind[d_propIn["uuid"]] = self.gw.property_kind(d_propIn["uuid"])
        return self.pkind[d_propIn["uuid"]]

    def values_of(self, s_propUuidIn: str) -> list:
        if s_propUuidIn not in self.values:
            self.values[s_propUuidIn] = self.gw.values_of(s_propUuidIn)
        return self.values[s_propUuidIn]

    def props_of(self, s_kindIn: str, s_uuidIn: str) -> list:
        if s_uuidIn not in self.obj_props:
            self.obj_props[s_uuidIn] = list(self.gw.object_props(s_kindIn, [s_uuidIn]).get(s_uuidIn, []))
        return self.obj_props[s_uuidIn]

    def value_of(self, s_kindIn: str, s_uuidIn: str, s_propUuidIn: str):
        return next((p["value"] for p in self.props_of(s_kindIn, s_uuidIn) if p["prop_uuid"] == s_propUuidIn), None)

    def siblings(self, s_ownerUuidIn: str) -> dict:
        """uuid -> variety (with 'props') of one product, as the batch has changed them so far."""
        if s_ownerUuidIn not in self.owner_varieties:
            self.owner_varieties[s_ownerUuidIn] = {v["uuid"]: v for v in self.gw.varieties_with_props(s_ownerUuidIn)}
        return self.owner_varieties[s_ownerUuidIn]

    def commit_value(self, s_kindIn: str, s_uuidIn: str, d_propIn: dict, c_valueIn, s_ownerIn: str = "", s_newNameIn: str = "") -> None:
        l_props = [p for p in self.props_of(s_kindIn, s_uuidIn) if p["prop_uuid"] != d_propIn["uuid"]]
        if c_valueIn is not None:
            l_props.append({"prop_uuid": d_propIn["uuid"], "prop_code": d_propIn["code"], "prop_name": d_propIn["name"], "value": c_valueIn})
        self.obj_props[s_uuidIn] = l_props
        if s_kindIn == "variety" and s_ownerIn:
            d_v = self.siblings(s_ownerIn).get(s_uuidIn)
            if d_v is not None:
                d_v["props"] = [{"prop_uuid": p["prop_uuid"], "prop_name": p["prop_name"], "value": p["value"]} for p in l_props]
                if s_newNameIn:
                    d_v["name"] = s_newNameIn

    def drop(self, s_uuidIn: str) -> None:
        self.obj_props.pop(s_uuidIn, None)
        self.owner_varieties.clear()


class CatalogEditManager(CatalogMergeMixin, CatalogReplaceMixin):
    """`connection.catalog`: batch tools for editing the catalog. Every method returns a JSON-friendly dict
    {tool, dry_run, operation, database, summary, incomplete, warnings, results[...]}."""

    def __init__(self, c_connectionIn, c_gatewayIn=None):
        self.conn = c_connectionIn
        self._gw = c_gatewayIn

    @property
    def gw(self):
        if self._gw is None:
            from .catalog_com import ComGateway
            self._gw = ComGateway(self.conn)
        return self._gw

    @property
    def journal(self) -> Journal:
        return self.conn.catalog_journal

    # ---- the batch runner --------------------------------------------------
    def _run(self, s_toolIn: str, l_itemsIn, b_dryRunIn: bool, f_planIn, f_prepareIn=None) -> dict:
        self.conn.guard_write(b_dryRunIn)
        if not isinstance(l_itemsIn, (list, tuple)) or not l_itemsIn:
            raise ValidationError("items має бути непорожнім списком.")
        if len(l_itemsIn) > MAX_BATCH:
            raise ValidationError(f"За один виклик можна передати до {MAX_BATCH} елементів, передано {len(l_itemsIn)}. Розбийте на пачки.")
        t0, n_budget = time.monotonic(), self.conn.catalog_time_budget
        l_rows, d_sum, l_warn, b_incomplete = [], {}, [], False
        with self.conn.lock:
            self.conn.require_connection()
            c_ctx = _Ctx(self)
            if c_ctx.missing_forbidden:
                s_msg = f"Заборонені групи з кодами {c_ctx.missing_forbidden} не знайдено в базі."
                if not b_dryRunIn:
                    raise ValidationError(s_msg + " Запис зупинено: без них не можна гарантувати захист. Перевірте налаштування й базу.")
                l_warn.append(s_msg)
            if f_prepareIn:
                f_prepareIn(c_ctx, [it for it in l_itemsIn if isinstance(it, dict)])
            n_op = None if b_dryRunIn else self.journal.new_operation(s_toolIn, self.conn.describe_target())
            for i, c_item in enumerate(l_itemsIn, 1):
                if n_budget and time.monotonic() - t0 > n_budget:
                    l_rows.append({"index": i, "status": "not_processed", "reason": f"вичерпано ліміт часу {n_budget} с; надішліть цей і наступні рядки новим викликом"})
                    d_sum["not_processed"] = d_sum.get("not_processed", 0) + 1
                    b_incomplete = True
                    continue
                d_row = {"index": i}
                try:
                    if not isinstance(c_item, dict):
                        raise ValidationError("Елемент має бути обʼєктом.")
                    c_plan = f_planIn(c_ctx, c_item)
                except (ValidationError, NotFoundError) as e:
                    c_plan = _Plan("error", str(e), "invalid" if isinstance(e, ValidationError) else "not_found")
                except OneCError as e:
                    c_plan = _Plan("error", str(e), "1c_error")
                except Exception as e:  # noqa: BLE001  one bad row must not kill the batch
                    log_sys(f"{s_toolIn}: row {i} failed unexpectedly: {e!r}", 1)
                    c_plan = _Plan("error", f"Неочікувана помилка: {e}", "unexpected")
                d_row.update(c_plan.row)
                d_row.pop("_tool", None)
                s_status = c_plan.status
                if s_status == "info":
                    s_status = "found"
                elif s_status == "ok":
                    if b_dryRunIn:
                        s_status = "would_change"
                    else:
                        s_status = self._apply_row(c_ctx, s_toolIn, n_op, i, c_plan, d_row)
                else:
                    d_row["reason"], d_row["reason_code"] = c_plan.reason, c_plan.code
                d_row["status"] = s_status
                d_sum[s_status] = d_sum.get(s_status, 0) + 1
                l_rows.append(d_row)
        return {"tool": s_toolIn, "dry_run": b_dryRunIn, "operation": n_op, "database": self.conn.describe_target(),
                "summary": d_sum, "incomplete": b_incomplete, "warnings": l_warn, "results": l_rows}

    def _apply_row(self, c_ctxIn, s_toolIn: str, n_opIn: int, n_rowIn: int, c_planIn: _Plan, d_rowIn: dict) -> str:
        l_done = []
        b_tx = any(ch["kind"] == "docedit" for ch in c_planIn.changes) and hasattr(self.gw, "tx_begin")
        l_pending = []                      # in a transaction the journal is written only after the commit
        b_began = False
        try:
            if b_tx:
                self.gw.tx_begin()
                b_began = True
            for ch in c_planIn.changes:
                c_made = self._apply(ch)
                if ch["kind"] == "check":
                    continue
                if ch["kind"] in ("doc", "regmove") and c_made:
                    ch["new"] = {**ch["new"], **c_made}
                if ch["kind"] == "create":
                    ch["new"], ch["code"] = c_made, c_made["code"]
                    d_rowIn["code"], d_rowIn["uuid"] = c_made["code"], c_made["uuid"]
                    if ch["type"] == "group":
                        c_ctxIn.add_group({**c_made, "parent_uuid": c_made.get("parent_uuid", ""), "is_group": True, "deleted": False})
                    elif ch["type"] == "property":
                        c_ctxIn.props = None
                    else:
                        c_ctxIn.values.pop(c_made.get("owner_uuid"), None)
                if ch["kind"] == "image":
                    ch["new"] = {**ch["new"], "uuid": c_made["uuid"]}
                    d_rowIn["image_uuid"] = c_made["uuid"]
                    ch.pop("_data", None)            # the bytes must never reach the journal
                if b_tx:
                    l_pending.append(ch)
                    continue
                d_e = self.journal.add(n_opIn, n_rowIn, {"tool": s_toolIn, **{k: v for k, v in ch.items() if not k.startswith("_")}})
                l_done.append((ch, d_e))
            if b_tx:
                self.gw.tx_commit()
                for ch in l_pending:
                    if ch["kind"] != "pair_check":
                        self.journal.add(n_opIn, n_rowIn, {"tool": s_toolIn, **{k: v for k, v in ch.items() if not k.startswith("_")}})
        except Exception as e:  # noqa: BLE001  roll the row back so a row is all-or-nothing
            l_back = []
            if b_began:
                try:
                    self.gw.tx_rollback()
                except Exception as e2:  # noqa: BLE001
                    log_sys(f"Transaction rollback failed: {e2}", 1)
            for ch, d_e in reversed(l_done):
                try:
                    self._revert(ch)
                    self.journal.mark_undone(d_e, n_opIn)
                    l_back.append(d_e["seq"])
                except Exception as e2:  # noqa: BLE001
                    log_sys(f"Rollback of {d_e['op']} failed: {e2}", 1)
            for ch in c_planIn.changes:
                if ch.get("uuid"):
                    c_ctxIn.drop(ch["uuid"])
            d_rowIn["reason"] = f"{e}" + (f" (попередні зміни рядка відкочено: {len(l_back)})" if l_done else "") + (" Транзакцію відкочено." if b_began else "")
            d_rowIn["reason_code"] = getattr(e, "code", "write_failed")
            return "error"
        d_rowIn["op"] = f"{n_opIn}.{n_rowIn}"
        return "changed"

    # ---- low level application of one change (also used by undo, with old/new swapped) ----
    _CREATE_KIND = {"group": "nomenclature", "value": "value", "property": "property"}

    def _apply(self, d_chIn: dict):
        k = d_chIn["kind"]
        if k in ("docedit", "pair_check"):
            return self._apply_replace(d_chIn)
        if k in ("doc", "regmove", "check"):
            return self._apply_merge(d_chIn)
        if k == "attr":
            if d_chIn["field"] == "owner":
                self.gw.set_owner(d_chIn["type"], d_chIn["uuid"], d_chIn["new"])
            else:
                self.gw.set_attr(d_chIn["type"], d_chIn["uuid"], d_chIn["field"], d_chIn["new"])
        elif k == "value":
            self.gw.set_object_value(d_chIn["type"], d_chIn["uuid"], d_chIn["prop_uuid"], d_chIn["new"])
        elif k == "assign":
            self.gw.set_assignment(d_chIn["prop_uuid"], d_chIn["uuid"], d_chIn["new"])
        elif k == "main_image":
            self.gw.set_main_image(d_chIn["uuid"], d_chIn["new"])
        elif k == "image_kind":
            self.gw.set_image_kind(d_chIn["uuid"], d_chIn["new"] == self.gw.IMAGE_KIND)
        elif k == "image_storage":
            self.gw.convert_image_storage(d_chIn["uuid"], d_chIn["new"])
        elif k == "image_title":
            self.gw.set_image_title(d_chIn["uuid"], d_chIn["new"])
        elif k == "image":
            d_img = self.gw.create_image(d_chIn["uuid"], d_chIn["new"]["file_name"], d_chIn["_data"], d_chIn["new"].get("title", ""))
            if d_chIn.get("set_main") is False:
                return d_img
            try:
                self.gw.set_main_image(d_chIn["uuid"], d_img["uuid"])
            except Exception:
                try:
                    self.gw.set_attr("image", d_img["uuid"], "deletion_mark", True)     # no orphan file when the card could not be updated
                except Exception as e2:  # noqa: BLE001
                    log_sys(f"Orphan image {d_img['uuid']} could not be marked for deletion: {e2}", 1)
                raise
            return d_img
        elif k == "create":
            d_new = d_chIn["new"]
            if d_chIn["type"] == "group":
                return self.gw.create_group(d_new["name"], d_new.get("parent_uuid", ""))
            if d_chIn["type"] == "value":
                return self.gw.create_value(d_new["owner_uuid"], d_new["name"])
            return self.gw.create_property(d_new["name"], d_new["value_type"], d_new["template_uuid"])
        else:
            raise OneCError(f"Невідомий вид зміни '{k}'.")
        return None

    def _revert(self, d_chIn: dict) -> None:
        k = d_chIn["kind"]
        if k == "image":
            if d_chIn.get("set_main") is not False:
                self.gw.set_main_image(d_chIn["uuid"], d_chIn.get("old") or "")
            self.gw.set_attr("image", d_chIn["new"]["uuid"], "deletion_mark", True)
        elif k == "main_image":
            self.gw.set_main_image(d_chIn["uuid"], d_chIn.get("old") or "")
        elif k == "image_kind":
            self.gw.set_image_kind(d_chIn["uuid"], d_chIn.get("old") == self.gw.IMAGE_KIND)
        elif k == "image_storage":
            self.gw.convert_image_storage(d_chIn["uuid"], d_chIn["old"])
        elif k == "image_title":
            self.gw.set_image_title(d_chIn["uuid"], d_chIn["old"])
        elif k in ("docedit", "pair_check"):
            self._revert_replace(d_chIn)
        elif k in ("doc", "regmove", "check"):
            self._revert_merge(d_chIn)
        elif k == "create":
            self.gw.set_attr(self._CREATE_KIND[d_chIn["type"]], d_chIn["new"]["uuid"], "deletion_mark", True)
        else:
            self._apply({**d_chIn, "new": d_chIn["old"]})

    # ---- common checks -------------------------------------------------------
    @staticmethod
    def _check_expected(d_itemIn: dict, s_keyIn: str, c_currentIn, f_cmpIn=None):
        """None when there is no expectation or it matches; otherwise a conflict plan. s_keyIn = 'expected_x'."""
        if s_keyIn not in d_itemIn:
            return None
        c_exp = d_itemIn[s_keyIn]
        f_cmp = f_cmpIn or (lambda a, b: norm(_s(a)) == norm(_s(b)))
        if f_cmp(c_exp, c_currentIn):
            return None
        return _Plan.refuse("conflict", "conflict", f"У базі зараз {c_currentIn!r}, очікувалось {c_exp!r}. Рядок пропущено.", current=c_currentIn, expected=c_exp)

    def _group_forbidden(self, c_ctxIn: _Ctx, d_groupIn: dict, s_whatIn: str = "Група"):
        if d_groupIn["uuid"] in c_ctxIn.forbidden:
            return _Plan.refuse("forbidden", "forbidden_group", f"{s_whatIn} '{d_groupIn['code']}' входить до забороненої гілки (з підгрупами).")
        return None

    # ======================================================================
    # groups
    # ======================================================================
    def create_group(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{name, parent_code?}] (no parent_code = root). Returns the code; a group with the same name in the same place is not duplicated."""
        def plan(c_ctx, d):
            s_name, s_pc = _s(d.get("name")), _s(d.get("parent_code"))
            if not s_name:
                raise ValidationError("name: назва групи обов'язкова.")
            d_parent = c_ctx.group(s_pc) if s_pc else None
            if d_parent is not None:
                if d_parent["deleted"]:
                    raise ValidationError(f"Батьківська група '{s_pc}' позначена на видалення.")
                c_f = self._group_forbidden(c_ctx, d_parent, "Батьківська група")
                if c_f:
                    return c_f
            s_pu = d_parent["uuid"] if d_parent else ""
            for g in c_ctx.children(s_pu):
                if norm(g["name"]) == norm(s_name):
                    return _Plan("skipped", f"Група '{g['name']}' вже є в цьому місці (код {g['code']}).", "exists",
                                 {"name": s_name, "parent_code": s_pc, "code": g["code"], "uuid": g["uuid"]})
            d_new = {"name": s_name, "parent_uuid": s_pu}
            if b_dryRunIn:
                c_ctx.add_group({"uuid": c_ctx.virtual_uuid(), "code": "", "name": s_name, "parent_uuid": s_pu, "is_group": True, "deleted": False})
            return _Plan("ok", d_rowIn={"_tool": "create_group", "name": s_name, "parent_code": s_pc, "code": None},
                         l_changesIn=[{"kind": "create", "type": "group", "field": "group", "old": None, "new": d_new, "name": s_name}])
        return self._run("create_group", l_itemsIn, b_dryRunIn, plan)

    def update_group(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, name?, parent_code?, expected_name?, expected_parent_code?}]. parent_code '' = move to the root."""
        def plan(c_ctx, d):
            d_g = c_ctx.group(_s(d.get("code")))
            d_row = {"_tool": "update_group", "code": d_g["code"], "uuid": d_g["uuid"], "name_old": d_g["name"],
                     "parent_old": _view(c_ctx.groups[d_g["parent_uuid"]]) if d_g["parent_uuid"] in c_ctx.groups else None}
            c_f = self._group_forbidden(c_ctx, d_g)
            if c_f:
                c_f.row = d_row
                return c_f
            if d_g["deleted"]:
                raise ValidationError("Група позначена на видалення.")
            s_pold = c_ctx.groups[d_g["parent_uuid"]]["code"] if d_g["parent_uuid"] in c_ctx.groups else ""
            c_c = self._check_expected(d, "expected_name", d_g["name"]) or self._check_expected(d, "expected_parent_code", s_pold)
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            l_ch = []
            if "name" in d and _s(d["name"]) != d_g["name"]:
                s_new = _s(d["name"])
                if not s_new:
                    raise ValidationError("name не може бути порожнім.")
                d_row["name_new"] = s_new
                l_ch.append({"kind": "attr", "type": "nomenclature", "uuid": d_g["uuid"], "field": "name", "old": d_g["name"], "new": s_new, "code": d_g["code"], "name": d_g["name"]})
            s_pnew_uuid = d_g["parent_uuid"]
            if "parent_code" in d and _s(d["parent_code"]) != s_pold:
                if _s(d["parent_code"]):
                    d_p = c_ctx.group(_s(d["parent_code"]))
                    if c_ctx.is_under(d_p["uuid"], d_g["uuid"]):
                        return _Plan.refuse("error", "cycle", "Групу не можна перенести в саму себе або у свою підгрупу.", **d_row)
                    c_f = self._group_forbidden(c_ctx, d_p, "Група призначення")
                    if c_f:
                        c_f.row = d_row
                        return c_f
                    if d_p["deleted"]:
                        raise ValidationError("Група призначення позначена на видалення.")
                    s_pnew_uuid = d_p["uuid"]
                else:
                    s_pnew_uuid = ""
                d_row["parent_new"] = _view(c_ctx.groups[s_pnew_uuid]) if s_pnew_uuid else None
                l_ch.append({"kind": "attr", "type": "nomenclature", "uuid": d_g["uuid"], "field": "parent", "old": d_g["parent_uuid"], "new": s_pnew_uuid,
                             "code": d_g["code"], "name": d_g["name"]})
            if not l_ch:
                return _Plan("skipped", "Нічого міняти.", "unchanged", d_row)
            s_final = d_row.get("name_new", d_g["name"])
            for g in c_ctx.children(s_pnew_uuid):
                if g["uuid"] != d_g["uuid"] and norm(g["name"]) == norm(s_final):
                    return _Plan.refuse("error", "duplicate", f"У цьому місці вже є група '{g['name']}' (код {g['code']}).", **d_row)
            if b_dryRunIn:
                d_g["name"], d_g["parent_uuid"] = s_final, s_pnew_uuid
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("update_group", l_itemsIn, b_dryRunIn, plan)

    # ======================================================================
    # cards
    # ======================================================================
    def move_products(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, group_code, expected_group_code?, allow_protected_target?}]: changes only the parent group of a card. A card that already lies in a
        forbidden group is never moved. A target inside a forbidden group is refused unless `allow_protected_target` is true AND the target is one of
        `Connection.catalog_protected_targets` (default: 00000004525 and its subgroups); the other forbidden group stays closed."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("code")) for d in l_it if _s(d.get("code"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            d_c = c_ctx.card(_s(d.get("code")))
            if d_c.get("is_group"):
                raise ValidationError(f"'{d_c['code']}' — це група, а не картка (для груп є update_group).")
            d_cur = c_ctx.groups.get(d_c["parent_uuid"])
            d_row = {"_tool": "move_products", "code": d_c["code"], "uuid": d_c["uuid"], "product": d_c["name"], "group_old": _view(d_cur) if d_cur else None}
            if c_ctx.in_forbidden(d_c):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            c_c = self._check_expected(d, "expected_group_code", d_cur["code"] if d_cur else "")
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            d_new = c_ctx.group(_s(d.get("group_code")))
            d_row["group_new"] = _view(d_new)
            b_allow = d.get("allow_protected_target") is True
            d_roots = [g["uuid"] for g in c_ctx.groups.values() if g["code"] in self.conn.catalog_protected_targets]
            b_protected_ok = b_allow and any(c_ctx.is_under(d_new["uuid"], u) for u in d_roots)
            if b_protected_ok:
                d_row["protected_target"] = True
            else:
                c_f = self._group_forbidden(c_ctx, d_new, "Група призначення")
                if c_f:
                    if d_new["uuid"] in c_ctx.forbidden and not b_allow and any(c_ctx.is_under(d_new["uuid"], u) for u in d_roots):
                        c_f.reason += " Щоб перенести картку в цю групу, передайте allow_protected_target=true."
                    c_f.row = d_row
                    return c_f
            if d_new["deleted"]:
                raise ValidationError("Група призначення позначена на видалення.")
            if d_c["deleted"]:
                if not b_protected_ok:
                    raise ValidationError("Картка позначена на видалення.")
                d_row["card_marked_deleted"] = True         # moving into the protected group is allowed for such cards; the mark stays
            if d_new["uuid"] == d_c["parent_uuid"]:
                return _Plan("skipped", "Картка вже в цій групі.", "unchanged", d_row)
            s_old_parent = d_c["parent_uuid"]
            if b_dryRunIn:
                d_c["parent_uuid"] = d_new["uuid"]
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "attr", "type": "nomenclature", "uuid": d_c["uuid"], "field": "parent",
                                                            "old": s_old_parent, "new": d_new["uuid"], "code": d_c["code"], "name": d_c["name"]}])
        return self._run("move_products", l_itemsIn, b_dryRunIn, plan, prepare)

    # ======================================================================
    # deletion mark
    # ======================================================================
    def set_deletion_mark(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{object_type: 'group'|'property_value'|'product'|'variety', code (variety: its UUID), value?: true|false (default true), expected_marked?: bool}].
        A group is marked only when empty, a value only when no object uses it, a card or variety only with zero stock. Unmarking is always allowed."""
        def plan(c_ctx, d):
            s_type, s_code = _s(d.get("object_type")).lower(), _s(d.get("code"))
            b_mark = bool(d.get("value", True))
            b_stock = False
            if s_type == "product":
                l_hit = [n for n in self.gw.nodes_by_codes("nomenclature", [s_code]).get(s_code, []) if not n.get("is_group")]
                if len(l_hit) != 1:
                    raise NotFoundError(f"Картку з кодом '{s_code}' не знайдено." if not l_hit else f"Код '{s_code}' неоднозначний.")
                d_o, s_kind, b_stock = l_hit[0], "nomenclature", True
                if c_ctx.in_forbidden(d_o):
                    return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", object_type=s_type, code=d_o["code"], name=d_o["name"])
            elif s_type == "variety":
                d_o, s_kind, b_stock = c_ctx.variety(s_code), "variety", True       # for a variety `code` is its UUID
                d_card = c_ctx.card_by_uuid(d_o["owner_uuid"]) if d_o["owner_is_product"] else None
                if d_card is None or c_ctx.in_forbidden(d_card):
                    return _Plan.refuse("forbidden", "forbidden_group", "Варіація належить забороненій групі або спільна.", object_type=s_type, code=d_o["code"], name=d_o["name"])
            elif s_type == "group":
                d_o = c_ctx.group(s_code)
                s_kind = "nomenclature"
                c_f = self._group_forbidden(c_ctx, d_o)
                if c_f:
                    return c_f
            elif s_type in ("property_value", "value"):
                l_hit = self.gw.nodes_by_codes("value", [s_code]).get(s_code, [])
                if _s(d.get("property_code")):
                    d_p = c_ctx.prop(_s(d["property_code"]))
                    l_hit = [n for n in l_hit if n["owner_uuid"] == d_p["uuid"]]
                if not l_hit:
                    raise NotFoundError(f"Значення з кодом '{s_code}' не знайдено.")
                if len(l_hit) > 1:
                    raise ValidationError(f"Код значення '{s_code}' неоднозначний: вкажіть property_code.")
                d_o, s_kind = l_hit[0], "value"
            else:
                raise ValidationError("object_type: 'group', 'property_value', 'product' або 'variety'.")
            d_row = {"_tool": "set_deletion_mark", "object_type": s_type, "code": d_o["code"], "uuid": d_o["uuid"], "name": d_o["name"],
                     "marked_old": d_o["deleted"], "marked_new": b_mark}
            c_c = self._check_expected(d, "expected_marked", d_o["deleted"], lambda a, b: bool(a) == bool(b))
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            if d_o["deleted"] == b_mark:
                return _Plan("skipped", "Позначка вже має таке значення.", "unchanged", d_row)
            if b_mark and b_stock:
                l_st = self.gw.stock_of(s_kind, d_o["uuid"])
                if l_st:
                    d_row["stock"] = [{"warehouse": r["warehouse"], "qty": r["qty"]} for r in l_st]
                    return _Plan.refuse("error", "has_stock", "Позначити можна лише обʼєкт з нульовим залишком.", **d_row)
            if b_mark and s_kind == "nomenclature" and not b_stock:
                if self.gw.has_living_children(d_o["uuid"]):
                    return _Plan.refuse("error", "not_empty", "Група не порожня: у ній є картки або підгрупи (спершу позначайте підгрупи окремим викликом).", **d_row)
            if b_mark and s_kind == "value":
                d_use = self.gw.value_usage(d_o["uuid"], sorted(c_ctx.forbidden))
                d_row["usage"] = d_use
                if d_use["cards"] or d_use["varieties"] or d_use["other"]:
                    return _Plan.refuse("error", "in_use", f"Значенням користуються: картки {d_use['cards']}, варіації {d_use['varieties']}, інше {d_use['other']}.", **d_row)
            b_old = d_o["deleted"]
            if b_dryRunIn and s_kind == "nomenclature" and not b_stock:
                d_o["deleted"] = b_mark
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "attr", "type": s_kind, "uuid": d_o["uuid"], "field": "deletion_mark",
                                                            "old": b_old, "new": b_mark, "code": d_o["code"], "name": d_o["name"]}])
        return self._run("set_deletion_mark", l_itemsIn, b_dryRunIn, plan)

    # ======================================================================
    # properties
    # ======================================================================
    def _template_property(self, c_ctxIn: _Ctx, d_itemIn: dict) -> dict:
        """A living property whose НазначениеСвойства the new property copies (the catalog behind it is not in the metadata dump)."""
        s_for, s_asg = _s(d_itemIn.get("for")).lower(), _s(d_itemIn.get("assignment"))
        if not s_asg:
            s_asg = _s(self.conn.catalog_property_assignments.get(s_for, ""))
        l_live = [p for p in c_ctxIn.all_props() if not p["deleted"]]
        if s_asg:
            l_hit = [p for p in l_live if norm(p["assignment_name"]) == norm(s_asg) or p["assignment_uuid"] == s_asg]
            if l_hit:
                return l_hit[0]
        d_cnt = {}
        for p in l_live:
            d_cnt[p["assignment_name"]] = d_cnt.get(p["assignment_name"], 0) + 1
        l_top = ", ".join(f"'{n}' ({c})" for n, c in sorted(d_cnt.items(), key=lambda t: -t[1])[:12])
        raise ValidationError(f"Не визначено призначення властивості (assignment) для '{s_for}'. Є призначення: {l_top}. "
                              f"Вкажіть assignment у рядку або задайте ONEC_PROPERTY_ASSIGNMENT_CARD / _VARIETY.")

    def create_property(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{name, for: 'card'|'variety', value_type: list|number|string|boolean, assignment?}]."""
        def plan(c_ctx, d):
            s_name, s_for, s_type = _s(d.get("name")), _s(d.get("for")).lower(), _s(d.get("value_type")).lower()
            if not s_name:
                raise ValidationError("name обов'язкове.")
            if s_for not in ("card", "variety"):
                raise ValidationError("for: 'card' або 'variety'.")
            if s_type not in VALUE_TYPES:
                raise ValidationError(f"value_type: один із {list(VALUE_TYPES)}.")
            d_tpl = self._template_property(c_ctx, d)
            for p in c_ctx.all_props():
                if not p["deleted"] and norm(p["name"]) == norm(s_name) and p["assignment_uuid"] == d_tpl["assignment_uuid"]:
                    return _Plan("skipped", f"Властивість '{p['name']}' з таким призначенням вже є (код {p['code']}).", "exists",
                                 {"name": s_name, "code": p["code"], "uuid": p["uuid"]})
            d_row = {"_tool": "create_property", "name": s_name, "for": s_for, "value_type": s_type, "assignment": d_tpl["assignment_name"], "code": None}
            if b_dryRunIn:
                c_ctx.all_props().append({"uuid": c_ctx.virtual_uuid(), "code": "", "name": s_name, "deleted": False,
                                          "assignment_uuid": d_tpl["assignment_uuid"], "assignment_name": d_tpl["assignment_name"]})
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "create", "type": "property", "field": "property", "old": None, "name": s_name,
                                                            "new": {"name": s_name, "value_type": s_type, "template_uuid": d_tpl["uuid"]}}])
        return self._run("create_property", l_itemsIn, b_dryRunIn, plan)

    def update_property(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, name, expected_name?}]: renames a property."""
        def plan(c_ctx, d):
            d_p = c_ctx.prop(_s(d.get("code")))
            s_new = _s(d.get("name"))
            d_row = {"_tool": "update_property", "code": d_p["code"], "uuid": d_p["uuid"], "name_old": d_p["name"], "name_new": s_new}
            if not s_new:
                raise ValidationError("name обов'язкове.")
            c_c = self._check_expected(d, "expected_name", d_p["name"])
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            if s_new == d_p["name"]:
                return _Plan("skipped", "Назва не змінюється.", "unchanged", d_row)
            for p in c_ctx.all_props():
                if p["uuid"] != d_p["uuid"] and not p["deleted"] and norm(p["name"]) == norm(s_new) and p["assignment_uuid"] == d_p["assignment_uuid"]:
                    return _Plan.refuse("error", "duplicate", f"Властивість '{p['name']}' (код {p['code']}) з таким призначенням вже є.", **d_row)
            d_old = d_p["name"]
            if b_dryRunIn:
                d_p["name"] = s_new
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "attr", "type": "property", "uuid": d_p["uuid"], "field": "name", "old": d_old, "new": s_new,
                                                            "code": d_p["code"], "name": d_old}])
        return self._run("update_property", l_itemsIn, b_dryRunIn, plan)

    def create_property_values(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{property_code, value}]: adds a value to a list property; an existing one (ignoring case and extra spaces) is returned, not duplicated."""
        def plan(c_ctx, d):
            d_p = c_ctx.prop(_s(d.get("property_code")))
            s_val = " ".join(_s(d.get("value")).split())
            if not s_val:
                raise ValidationError("value обов'язкове.")
            if c_ctx.prop_kind(d_p) != "catalog":
                raise ValidationError(f"Властивість '{d_p['name']}' не є списком (тип {c_ctx.prop_kind(d_p)}).")
            for v in c_ctx.values_of(d_p["uuid"]):
                if norm(v["name"]) == norm(s_val):
                    if v["deleted"]:
                        return _Plan.refuse("error", "deleted_exists", f"Таке значення вже є, але позначене на видалення (код {v['code']}). Зніміть позначку.",
                                            property_code=d_p["code"], value=s_val, code=v["code"], uuid=v["uuid"])
                    return _Plan("skipped", f"Значення '{v['name']}' вже є (код {v['code']}).", "exists",
                                 {"property_code": d_p["code"], "value": s_val, "code": v["code"], "uuid": v["uuid"]})
            if b_dryRunIn:
                c_ctx.values_of(d_p["uuid"]).append({"uuid": c_ctx.virtual_uuid(), "code": "", "name": s_val, "owner_uuid": d_p["uuid"], "deleted": False})
            return _Plan("ok", d_rowIn={"_tool": "create_property_values", "property_code": d_p["code"], "property": d_p["name"], "value": s_val, "code": None},
                         l_changesIn=[{"kind": "create", "type": "value", "field": "value", "old": None, "name": s_val,
                                       "new": {"name": s_val, "owner_uuid": d_p["uuid"]}}])
        return self._run("create_property_values", l_itemsIn, b_dryRunIn, plan)

    def rename_property_value(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, name, property_code?, expected_name?}]. Refused when the property already has that caption.
        Shows how many cards and varieties it touches, apart from the forbidden groups (renaming is allowed anyway)."""
        def plan(c_ctx, d):
            s_code, s_new = _s(d.get("code")), " ".join(_s(d.get("name")).split())
            if not s_new:
                raise ValidationError("name обов'язкове.")
            l_hit = self.gw.nodes_by_codes("value", [s_code]).get(s_code, [])
            if _s(d.get("property_code")):
                d_pp = c_ctx.prop(_s(d["property_code"]))
                l_hit = [n for n in l_hit if n["owner_uuid"] == d_pp["uuid"]]
            if not l_hit:
                raise NotFoundError(f"Значення з кодом '{s_code}' не знайдено.")
            if len(l_hit) > 1:
                raise ValidationError(f"Код значення '{s_code}' неоднозначний ({len(l_hit)}): вкажіть property_code.")
            d_v = next((v for v in c_ctx.values_of(l_hit[0]["owner_uuid"]) if v["uuid"] == l_hit[0]["uuid"]), l_hit[0])
            d_row = {"_tool": "rename_property_value", "code": d_v["code"], "uuid": d_v["uuid"], "name_old": d_v["name"], "name_new": s_new}
            c_c = self._check_expected(d, "expected_name", d_v["name"])
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            if s_new == d_v["name"]:
                return _Plan("skipped", "Напис не змінюється.", "unchanged", d_row)
            for v in c_ctx.values_of(d_v["owner_uuid"]):
                if v["uuid"] != d_v["uuid"] and not v["deleted"] and norm(v["name"]) == norm(s_new):
                    return _Plan.refuse("error", "duplicate", f"У цієї властивості вже є значення '{v['name']}' (код {v['code']}).", **d_row)
            d_row["usage"] = self.gw.value_usage(d_v["uuid"], sorted(c_ctx.forbidden))
            d_old = d_v["name"]
            l_ch = [{"kind": "attr", "type": "value", "uuid": d_v["uuid"], "field": "name", "old": d_old, "new": s_new, "code": d_v["code"], "name": d_old}]
            l_ch += self._plan_variety_renames(c_ctx, d_v, d_old, s_new, d_row)
            if b_dryRunIn:
                d_v["name"] = s_new
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("rename_property_value", l_itemsIn, b_dryRunIn, plan)

    def refresh_variety_names(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{variety_uuid, expected_name?}]. Brings a variety's name in line with its CURRENT property values without touching the values.
        Same rule as `set_property_values`: the name is never rebuilt from a template, only the text of a value that is no longer there is replaced.
        The name is split by ', '; a part is 'known' when it equals the text of one of the variety's values (a leading 'Property: ' is allowed).
        Exactly one unknown part and exactly one value missing from the name -> the part is replaced by that value. Everything else is skipped with a reason:
        nothing to do (unchanged), hand-written text (manual_name, e.g. '8OZ, дефект'), a name that would equal another variety of the product
        (duplicate_name), forbidden groups."""
        def plan(c_ctx, d):
            d_v = c_ctx.variety(_s(d.get("variety_uuid")))
            d_row = {"_tool": "refresh_variety_names", "uuid": d_v["uuid"], "name_old": d_v["name"], "name_new": d_v["name"]}
            if not d_v["owner_is_product"]:
                return _Plan.refuse("forbidden", "shared_owner", "Власник варіації не картка товару.", **d_row)
            d_card = c_ctx.card_by_uuid(d_v["owner_uuid"])
            if d_card is None or c_ctx.in_forbidden(d_card):
                return _Plan.refuse("forbidden", "forbidden_group", "Товар лежить у забороненій групі.", **d_row)
            if d_v["deleted"]:
                raise ValidationError("Варіація позначена на видалення.")
            c_c = self._check_expected(d, "expected_name", d_v["name"])
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            d_sib = c_ctx.siblings(d_v["owner_uuid"])
            d_me = d_sib.get(d_v["uuid"])
            l_texts = [_vtext(p["value"]) for p in (d_me["props"] if d_me else c_ctx.props_of("variety", d_v["uuid"])) if p["value"] is not None]
            if not l_texts:
                return _Plan("skipped", "У варіації немає значень властивостей.", "no_values", d_row)
            l_parts = d_v["name"].split(", ")
            l_free = list(l_texts)
            l_unknown = []
            for i, s_part in enumerate(l_parts):
                s_bare = s_part.split(": ", 1)[1] if ": " in s_part else s_part
                s_hit = next((t for t in l_free if norm(t) in (norm(s_part), norm(s_bare))), None)
                if s_hit is None:
                    l_unknown.append(i)
                else:
                    l_free.remove(s_hit)
            d_row.update(unknown_parts=[l_parts[i] for i in l_unknown], missing_values=list(l_free))
            if not l_unknown and not l_free:
                return _Plan("skipped", "Назва вже відповідає значенням.", "unchanged", d_row)
            if len(l_unknown) != 1 or len(l_free) != 1:
                return _Plan("skipped", "Назва містить ручний текст або не збігається з кількома значеннями: не змінюю.", "manual_name", d_row)
            s_old_part = l_parts[l_unknown[0]]
            s_pref = s_old_part.split(": ", 1)[0] + ": " if ": " in s_old_part else ""
            l_parts[l_unknown[0]] = s_pref + l_free[0]
            s_new = ", ".join(l_parts)
            for u, o in d_sib.items():
                if u != d_v["uuid"] and norm(o["name"]) == norm(s_new):
                    d_row["name_proposed"] = s_new
                    return _Plan("skipped", f"У товару вже є варіація з назвою '{o['name']}' (UUID {o['uuid']}): не змінюю.", "duplicate_name", d_row)
            d_row["name_new"] = s_new
            if b_dryRunIn and d_me is not None:
                d_me["name"] = s_new
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "attr", "type": "variety", "uuid": d_v["uuid"], "field": "name", "old": d_v["name"], "new": s_new,
                                                            "code": d_v["code"], "name": d_v["name"]}])
        return self._run("refresh_variety_names", l_itemsIn, b_dryRunIn, plan)

    def _plan_variety_renames(self, c_ctxIn: _Ctx, d_valueIn: dict, s_oldIn: str, s_newIn: str, d_rowIn: dict) -> list:
        """Name changes for the varieties that carry the value: only the value's own text is replaced inside the name. Skipped (and
        listed in the row): varieties of the forbidden groups, deleted or shared ones, hand-written names without the old text, and names
        that would collide with another variety of the same product."""
        l_users = self.gw.varieties_using_value(d_valueIn["uuid"])
        d_skip = {"forbidden": 0, "deleted": 0, "shared_owner": 0, "manual_name": [], "ambiguous": [], "duplicate": []}
        l_live = [v for v in l_users if not v["deleted"]]
        d_skip["deleted"] = len(l_users) - len(l_live)
        l_prod = [v for v in l_live if v["owner_is_product"]]
        d_skip["shared_owner"] = len(l_live) - len(l_prod)
        d_cards = self.gw.nodes_by_uuid("nomenclature", sorted({v["owner_uuid"] for v in l_prod}))
        l_cand = []
        for v in l_prod:
            d_card = d_cards.get(v["owner_uuid"])
            if d_card is None or c_ctxIn.in_forbidden(d_card):
                d_skip["forbidden"] += 1
            else:
                l_cand.append((v, d_card))
        d_names = self.gw.variety_names(sorted({v["owner_uuid"] for v, _ in l_cand}))
        d_cur = {o: {x["uuid"]: x["name"] for x in l} for o, l in d_names.items()}
        l_ren, l_ch = [], []
        for v, d_card in sorted(l_cand, key=lambda t: (t[1]["code"], t[0]["uuid"])):
            s_to, s_why = rename_in_name(v["name"], s_oldIn, s_newIn)
            d_info = {"uuid": v["uuid"], "product_code": d_card["code"], "name": v["name"]}
            if s_to is None:
                d_skip["ambiguous" if s_why == "ambiguous" else "manual_name"].append(d_info)
                continue
            if s_to == v["name"]:
                continue
            d_same = d_cur.setdefault(v["owner_uuid"], {})
            if any(u != v["uuid"] and norm(n) == norm(s_to) for u, n in d_same.items()):
                d_skip["duplicate"].append({**d_info, "becomes": s_to})
                continue
            d_same[v["uuid"]] = s_to
            l_ren.append({"uuid": v["uuid"], "product_code": d_card["code"], "was": v["name"], "becomes": s_to})
            l_ch.append({"kind": "attr", "type": "variety", "uuid": v["uuid"], "field": "name", "old": v["name"], "new": s_to, "code": v["code"], "name": v["name"]})
        n_skipped = d_skip["forbidden"] + d_skip["deleted"] + d_skip["shared_owner"] + sum(len(d_skip[k]) for k in ("manual_name", "ambiguous", "duplicate"))
        n_cap = 300
        d_out = {"to_rename": len(l_ren), "renames": l_ren[:n_cap], "skipped_total": n_skipped,
                 "skipped": {k: (x if isinstance(x, int) else len(x)) for k, x in d_skip.items()},
                 "skipped_list": {k: d_skip[k][:n_cap] for k in ("manual_name", "ambiguous", "duplicate")}}
        if len(l_ren) > n_cap:
            d_out["renames_truncated"] = True
        d_rowIn["varieties"] = d_out
        return l_ch

    # ======================================================================
    # property values of cards and varieties
    # ======================================================================
    def set_property_values(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{object_type: 'product'|'variety', object_id: card code | variety UUID, property_code,
        value_code | value_uuid (list property) | value (number/string/boolean) | clear: true,
        expected_value_code | expected_value_uuid | expected_value  (key present, null = expect empty)}].
        For a variety the name is updated too; two equal varieties of one product are refused."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("object_id")) for d in l_it if _s(d.get("object_type")).lower() == "product" and _s(d.get("object_id"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n
            l_vu = sorted({_s(d.get("object_id")) for d in l_it if _s(d.get("object_type")).lower() == "variety" and _s(d.get("object_id"))})
            if l_vu:
                try:
                    c_ctx.varieties.update(self.gw.nodes_by_uuid("variety", l_vu))
                except Exception:  # noqa: BLE001  a malformed UUID: look the rest up one by one, the bad row reports itself
                    for s_u in l_vu:
                        try:
                            c_ctx.varieties.update(self.gw.nodes_by_uuid("variety", [s_u]))
                        except Exception:  # noqa: BLE001
                            pass

        def plan(c_ctx, d):
            s_ot, s_oid, s_pc = _s(d.get("object_type")).lower(), _s(d.get("object_id")), _s(d.get("property_code"))
            if s_ot not in ("product", "variety"):
                raise ValidationError("object_type: 'product' або 'variety'.")
            d_prop = c_ctx.prop(s_pc)
            d_row = {"_tool": "set_property_values", "object_type": s_ot, "object_id": s_oid, "property_code": d_prop["code"], "property": d_prop["name"]}
            s_owner = ""
            if s_ot == "product":
                d_o = c_ctx.card(s_oid)
                if d_o.get("is_group"):
                    raise ValidationError("Це група, а не картка.")
                s_kind = "nomenclature"
                d_row.update(code=d_o["code"], uuid=d_o["uuid"], name=d_o["name"])
                if c_ctx.in_forbidden(d_o):
                    return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            else:
                d_o, s_kind = c_ctx.variety(s_oid), "variety"
                d_row.update(code=d_o["code"], uuid=d_o["uuid"], name=d_o["name"])
                if not d_o["owner_is_product"]:
                    return _Plan.refuse("forbidden", "shared_owner", "Власник характеристики не картка товару (спільна характеристика): змінювати заборонено.", **d_row)
                d_card = c_ctx.card_by_uuid(d_o["owner_uuid"])
                if d_card is None or c_ctx.in_forbidden(d_card):
                    return _Plan.refuse("forbidden", "forbidden_group", "Варіація належить картці із забороненої групи.", **d_row)
                s_owner = d_o["owner_uuid"]
                d_row["product_code"] = d_card["code"]
            if d_o["deleted"]:
                raise ValidationError("Об'єкт позначений на видалення.")
            # new value
            l_given = [k for k in ("value_code", "value_uuid", "value") if k in d and d[k] not in (None, "")]
            b_clear = bool(d.get("clear"))
            if len(l_given) + b_clear != 1:
                raise ValidationError("Потрібно рівно одне з: value_code, value_uuid, value, clear=true.")
            s_pkind = c_ctx.prop_kind(d_prop)
            if b_clear:
                c_new = None
            elif s_pkind == "catalog":
                if "value" in l_given:
                    raise ValidationError(f"Властивість '{d_prop['name']}' — список: вкажіть value_code або value_uuid.")
                c_new = self._pick_value(c_ctx, d_prop, d.get("value_code"), d.get("value_uuid"))
            else:
                if l_given != ["value"]:
                    raise ValidationError(f"Властивість '{d_prop['name']}' має тип {s_pkind}: вкажіть value.")
                try:
                    c_new = self.conn.properties._parse_typed(s_pkind, _s(d["value"]))
                except ValueError as e:
                    raise ValidationError(f"Значення '{d['value']}' не підходить (тип {s_pkind}): {e}.") from e
            c_old = c_ctx.value_of(s_kind, d_o["uuid"], d_prop["uuid"])
            d_row.update(old_value=_vview(c_old), new_value=_vview(c_new))
            # expected old value
            for s_k, f_cmp in (("expected_value_code", lambda e, c: _s(e) == (c.get("code", "") if isinstance(c, dict) else "")),
                               ("expected_value_uuid", lambda e, c: _s(e).lower() == (c.get("uuid", "") if isinstance(c, dict) else "")),
                               ("expected_value", lambda e, c: _vkey(e) == _vkey(c) or (e in (None, "") and c is None))):
                if s_k in d:
                    c_c = self._check_expected(d, s_k, c_old, f_cmp)
                    if c_c:
                        c_c.row = {**c_c.row, **d_row}
                        c_c.reason = f"У базі зараз {_vview(c_old)!r}, очікувалось {d[s_k]!r}. Рядок пропущено."
                        return c_c
            d_row["checked"] = any(k in d for k in ("expected_value_code", "expected_value_uuid", "expected_value"))
            if _vkey(c_old) == _vkey(c_new):
                return _Plan("skipped", "Значення вже таке.", "unchanged", d_row)
            l_ch = [{"kind": "value", "type": s_kind, "uuid": d_o["uuid"], "prop_uuid": d_prop["uuid"], "field": f"property:{d_prop['code']}",
                     "old": c_old, "new": c_new, "code": d_o["code"], "name": d_o["name"]}]
            s_newname = ""
            if s_kind == "variety":
                c_fail, s_newname = self._variety_after(c_ctx, d_o, d_prop, c_old, c_new, d_row)
                if c_fail:
                    return c_fail
                if s_newname != d_o["name"]:
                    d_row.update(name_old=d_o["name"], name_new=s_newname)
                    l_ch.append({"kind": "attr", "type": "variety", "uuid": d_o["uuid"], "field": "name", "old": d_o["name"], "new": s_newname,
                                 "code": d_o["code"], "name": d_o["name"]})
                else:
                    d_row["name_new"] = d_row["name_old"] = d_o["name"]
            c_ctx.commit_value(s_kind, d_o["uuid"], d_prop, c_new, s_owner, s_newname)
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("set_property_values", l_itemsIn, b_dryRunIn, plan, prepare)

    @staticmethod
    def _pick_value(c_ctxIn: _Ctx, d_propIn: dict, s_codeIn, s_uuidIn) -> dict:
        l_vals = c_ctxIn.values_of(d_propIn["uuid"])
        if s_uuidIn:
            d = next((v for v in l_vals if v["uuid"] == _s(s_uuidIn).lower()), None)
        else:
            l_hit = [v for v in l_vals if v["code"] == _s(s_codeIn)]
            if len(l_hit) > 1:
                raise ValidationError(f"Код значення '{s_codeIn}' неоднозначний у властивості '{d_propIn['name']}'.")
            d = l_hit[0] if l_hit else None
        if d is None:
            raise NotFoundError(f"Значення '{s_uuidIn or s_codeIn}' немає серед значень властивості '{d_propIn['name']}' (код {d_propIn['code']}).")
        if d["deleted"]:
            raise ValidationError(f"Значення '{d['name']}' позначене на видалення.")
        return {"uuid": d["uuid"], "code": d["code"], "name": d["name"]}

    def _variety_after(self, c_ctxIn: _Ctx, d_varIn: dict, d_propIn: dict, c_oldIn, c_newIn, d_rowIn: dict):
        """(refusal or None, new name): checks that the variety stays unique within its product and works out its new name."""
        d_sib = c_ctxIn.siblings(d_varIn["owner_uuid"])
        d_me = d_sib.get(d_varIn["uuid"])
        l_props = [p for p in (d_me["props"] if d_me else c_ctxIn.props_of("variety", d_varIn["uuid"])) if p["value"] is not None]
        l_before = [(p["prop_uuid"], p["prop_name"], _vtext(p["value"])) for p in l_props]
        l_after = [p for p in l_props if p["prop_uuid"] != d_propIn["uuid"]]
        if c_newIn is not None:
            l_after.append({"prop_uuid": d_propIn["uuid"], "prop_name": d_propIn["name"], "value": c_newIn})
        if not l_after:
            return _Plan.refuse("error", "empty_variety", "Варіація лишилась би без жодної властивості.", **d_rowIn), ""
        s_key = frozenset((p["prop_uuid"], _vkey(p["value"])) for p in l_after)
        s_name = d_varIn["name"]
        if c_oldIn is not None and c_newIn is not None:
            s_try, s_why = rename_in_name(s_name, _vtext(c_oldIn), _vtext(c_newIn))
            if s_try is not None:
                s_name = s_try
            else:
                d_rowIn["name_note"] = ("Назва не змінена: старе значення '%s' %s." % (_vtext(c_oldIn), "зустрічається в ній кілька разів" if s_why == "ambiguous" else "відсутнє в назві (вписана вручну?)"))
        else:
            d_rowIn["name_note"] = "Назва не змінена: значення додається або знімається, а не замінюється."
        for u, o in d_sib.items():
            if u == d_varIn["uuid"]:
                continue
            if frozenset((p["prop_uuid"], _vkey(p["value"])) for p in o["props"] if p["value"] is not None) == s_key:
                return _Plan.refuse("error", "duplicate_variety", f"У товару вже є така варіація: '{o['name']}' (код {o['code']}, UUID {o['uuid']}).", **d_rowIn), ""
            if norm(o["name"]) == norm(s_name):
                return _Plan.refuse("error", "duplicate_variety", f"У товару вже є варіація з назвою '{o['name']}' (код {o['code']}, UUID {o['uuid']}).", **d_rowIn), ""
        return None, s_name

    # ======================================================================
    # property <-> groups
    # ======================================================================
    def assign_property_to_groups(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{property_code, group_codes: [...], assigned?: true|false}]. Adds or removes records of the register
        НазначенияСвойствОбъектов. UNVERIFIED: the register is not in the metadata dump, so its dimensions are probed
        first (the dry run fails with the real field names if they differ from Connection.catalog_assignment_register)."""
        def plan(c_ctx, d):
            d_p = c_ctx.prop(_s(d.get("property_code")))
            b_on = bool(d.get("assigned", True))
            l_codes = [_s(c) for c in (d.get("group_codes") or []) if _s(c)]
            if not l_codes:
                raise ValidationError("group_codes: потрібен хоча б один код групи.")
            if d_p["uuid"] not in c_ctx.assigned:
                c_ctx.assigned[d_p["uuid"]] = set(self.gw.assignment_groups(d_p["uuid"]))
            s_cur = c_ctx.assigned[d_p["uuid"]]
            d_row = {"_tool": "assign_property_to_groups", "property_code": d_p["code"], "property": d_p["name"], "assigned": b_on,
                     "groups_changed": [], "groups_unchanged": []}
            l_ch, l_bad = [], []
            for s_c in l_codes:
                d_g = c_ctx.group(s_c)
                if d_g["uuid"] in c_ctx.forbidden:
                    l_bad.append(s_c)
                    continue
                if d_g["deleted"]:
                    raise ValidationError(f"Група '{s_c}' позначена на видалення.")
                if (d_g["uuid"] in s_cur) == b_on:
                    d_row["groups_unchanged"].append(s_c)
                    continue
                d_row["groups_changed"].append(s_c)
                l_ch.append({"kind": "assign", "type": "assignment", "uuid": d_g["uuid"], "prop_uuid": d_p["uuid"], "field": f"assign:{d_p['code']}",
                             "old": not b_on, "new": b_on, "code": d_g["code"], "name": d_g["name"]})
            if l_bad:
                return _Plan.refuse("forbidden", "forbidden_group", f"Групи {l_bad} входять до забороненої гілки.", **d_row)
            if not l_ch:
                return _Plan("skipped", "Привʼязка вже така.", "unchanged", d_row)
            for ch in l_ch:
                (s_cur.add if b_on else s_cur.discard)(ch["uuid"])
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("assign_property_to_groups", l_itemsIn, b_dryRunIn, plan)

    # ======================================================================
    # undo
    # ======================================================================
    def undo_operation(self, s_operationIn, b_dryRunIn: bool = True) -> dict:
        """Undoes an operation ('17') or one row of it ('17.3'), newest change first. A change is reverted only when the
        object still holds the value this operation wrote; otherwise the entry is a 'conflict'. Created objects get a
        deletion mark (nothing is deleted); a group must be empty and a value unused for that."""
        self.conn.guard_write(b_dryRunIn)
        s_ref = _s(s_operationIn)
        l_ent = self.journal.entries(s_ref)
        if not l_ent:
            raise NotFoundError(f"Операцію '{s_ref}' не знайдено в журналі.")
        s_db = self.conn.describe_target()
        l_rows, d_sum = [], {}
        with self.conn.lock:
            self.conn.require_connection()
            n_op = None if b_dryRunIn else self.journal.new_operation("undo_operation", s_db)
            for i, e in enumerate(reversed(l_ent), 1):
                d_row = {"index": i, "op": e["op"], "tool": e.get("tool", ""), "kind": e["kind"], "type": e["type"], "field": e.get("field", ""),
                         "code": e.get("code", ""), "name": e.get("name", ""), "old": e.get("old"), "new": e.get("new")}
                try:
                    s_status, s_why = self._undo_entry(e, s_db, b_dryRunIn)
                except Exception as ex:  # noqa: BLE001
                    s_status, s_why = "error", str(ex)
                d_row.update(status=s_status, reason=s_why)
                if s_status == "changed":
                    self.journal.add(n_op, i, {"tool": "undo_operation", "undo_of": e["op"], "kind": e["kind"], "type": e["type"], "uuid": e.get("uuid"),
                                               "prop_uuid": e.get("prop_uuid"), "field": e.get("field"), "code": e.get("code"), "name": e.get("name"),
                                               "old": e.get("new"), "new": e.get("old")})
                    self.journal.mark_undone(e, n_op)
                d_sum[s_status] = d_sum.get(s_status, 0) + 1
                l_rows.append(d_row)
        return {"tool": "undo_operation", "dry_run": b_dryRunIn, "operation": n_op, "undo_of": s_ref, "database": s_db, "summary": d_sum,
                "incomplete": False, "warnings": [], "results": l_rows}

    def _undo_entry(self, d_eIn: dict, s_dbIn: str, b_dryRunIn: bool):
        if d_eIn.get("undo_of"):
            return "skipped", "Це запис скасування; його не скасовують."
        if self.journal.undone_by(d_eIn) is not None:
            return "skipped", f"Вже скасовано операцією {self.journal.undone_by(d_eIn)}."
        if d_eIn.get("db") and d_eIn["db"] != s_dbIn:
            return "error", f"Запис зроблено в іншій базі ({d_eIn['db']}), зараз підключено {s_dbIn}."
        k, gw = d_eIn["kind"], self.gw
        s_why = self._differs(d_eIn)
        if s_why:
            return "conflict", s_why
        if k == "create":
            d_new = d_eIn["new"]
            if d_eIn["type"] == "group" and gw.has_living_children(d_new["uuid"]):
                return "conflict", "У створеній групі вже є вміст: позначити на видалення не можна."
            if d_eIn["type"] == "value":
                d_u = gw.value_usage(d_new["uuid"], [])
                if d_u["cards"] or d_u["varieties"] or d_u["other"]:
                    return "conflict", "Створеним значенням вже користуються: позначити на видалення не можна."
        if b_dryRunIn:
            return "would_change", ""
        self._revert(d_eIn)
        return "changed", ""

    def _differs(self, d_eIn: dict) -> str:
        """'' when the object still holds what the entry wrote, otherwise why not."""
        k, gw = d_eIn["kind"], self.gw
        if k == "create":
            s_kind = self._CREATE_KIND[d_eIn["type"]]
            d = gw.nodes_by_uuid(s_kind, [d_eIn["new"]["uuid"]]).get(d_eIn["new"]["uuid"])
            if d is None:
                return "Створений об'єкт не знайдено."
            return "Об'єкт вже позначений на видалення." if d["deleted"] else ""
        if k in ("doc", "regmove"):
            return self._differs_merge(d_eIn)
        if k in ("docedit", "pair_check"):
            return self._differs_replace(d_eIn)
        if k == "attr" and d_eIn["field"] == "owner":
            if d_eIn["type"] != "variety":
                return ""
            d = gw.nodes_by_uuid("variety", [d_eIn["uuid"]]).get(d_eIn["uuid"])
            return "" if d and d["owner_uuid"] == d_eIn["new"] else "Після операції власника змінили."
        if k == "attr":
            d = gw.nodes_by_uuid(d_eIn["type"], [d_eIn["uuid"]]).get(d_eIn["uuid"])
            if d is None:
                return "Об'єкт не знайдено."
            c_cur = {"name": d["name"], "parent": d.get("parent_uuid", ""), "deletion_mark": d["deleted"]}[d_eIn["field"]]
            return "" if c_cur == d_eIn["new"] else f"Після операції значення змінили: зараз {c_cur!r}, операція записала {d_eIn['new']!r}."
        if k == "value":
            l_p = gw.object_props(d_eIn["type"], [d_eIn["uuid"]]).get(d_eIn["uuid"], [])
            c_cur = next((p["value"] for p in l_p if p["prop_uuid"] == d_eIn["prop_uuid"]), None)
            return "" if _vkey(c_cur) == _vkey(d_eIn["new"]) else f"Після операції значення змінили: зараз {_vview(c_cur)!r}."
        if k == "image_storage":
            return "" if gw.image_storage_type(d_eIn["uuid"])[0] == d_eIn["new"] else "Після операції вміст файла змінили."
        if k == "image_title":
            d_img = gw.image_info(d_eIn["uuid"])
            return "Файл не знайдено." if d_img is None else ("" if d_img["name"] == d_eIn["new"] else "Після операції найменування файла змінили.")
        if k == "image_kind":
            d_img = gw.image_info(d_eIn["uuid"])
            return "Файл не знайдено." if d_img is None else ("" if d_img["kind"] == d_eIn["new"] else "Після операції вид даних файла змінили.")
        if k == "main_image":
            d_cur = gw.main_image(d_eIn["uuid"])
            return "" if d_cur and d_cur["uuid"] == d_eIn["new"] else "Після операції головне зображення картки змінили."
        if k == "image" and d_eIn.get("set_main") is False:
            d_img = gw.image_info(d_eIn["new"]["uuid"])
            return "Файл не знайдено." if d_img is None else ("Файл вже позначений на видалення." if d_img["deleted"] else "")
        if k == "image":
            d_cur = gw.main_image(d_eIn["uuid"])
            if d_cur is None or d_cur["uuid"] != d_eIn["new"]["uuid"]:
                return "Після операції головне зображення картки змінили."
            return "Зображення вже позначене на видалення." if d_cur["deleted"] else ""
        if k == "assign":
            b_cur = d_eIn["uuid"] in set(gw.assignment_groups(d_eIn["prop_uuid"]))
            return "" if b_cur == d_eIn["new"] else "Після операції привʼязку змінили."
        return f"Невідомий вид запису '{k}'."

    # ======================================================================
    # product images
    # ======================================================================
    @staticmethod
    def _image_file_name(d_itemIn: dict, c_imgIn, s_codeIn: str) -> str:
        """File name for the storage item: item 'name' (or the name from the URL, or the card code) with the extension of the real type."""
        s_raw = _s(d_itemIn.get("name")) or c_imgIn.file_name or s_codeIn
        s_base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s_raw).strip(" .") or s_codeIn
        s_stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", s_base) or s_codeIn
        return s_stem + c_imgIn.extension

    @staticmethod
    def _image_number(s_nameIn: str):
        """The running number in a storage item's Наименование («3», or «3.png» written by earlier versions); None when it is not a number."""
        m = re.fullmatch(r"(\d{1,6})(\.[A-Za-z0-9]{2,5})?", (s_nameIn or "").strip())
        return int(m.group(1)) if m else None

    def _next_image_number(self, s_cardUuidIn: str, d_usedIn: dict) -> int:
        """Next free number among the card's living files (plus the ones planned earlier in this batch)."""
        l_nums = [self._image_number(i["name"]) for i in self.gw.images_of([s_cardUuidIn]).get(s_cardUuidIn, [])]
        return max([n for n in l_nums if n is not None] + [d_usedIn.get(s_cardUuidIn, 0)]) + 1

    def attach_product_image(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, url, name?, set_as_main?, replace?, expected_main_image?}]: downloads the picture from `url` (on the server, only from
        Connection.catalog_image_hosts, size and type limited) and stores it in the card's additional-information storage as its
        main image (Номенклатура.ОсновноеИзображення). A card that already has a main image is 'skipped' unless replace=true (the
        old picture stays in the storage, only the main reference changes; undo restores it). expected_main_image = UUID of the
        current main image ('' = none). set_as_main=false only adds the file to the card's storage and leaves the main image alone
        (replace and expected_main_image do not apply then; undo marks the file for deletion). The dry run downloads too, so it reports size, type and hash of what would be stored."""
        d_errors, l_last, d_virtual, d_numbers = {}, [None, None], {}, {}      # only the last picture is kept in memory (a batch can hold 200 files)

        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("code")) for d in l_it if _s(d.get("code"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def current_main(s_uuidIn: str):
            if s_uuidIn in d_virtual:
                return d_virtual[s_uuidIn]
            d_m = self.gw.main_image(s_uuidIn)
            return d_m if d_m and not d_m["deleted"] else None

        def plan(c_ctx, d):
            d_c = c_ctx.card(_s(d.get("code")))
            if d_c.get("is_group"):
                raise ValidationError(f"'{d_c['code']}' — це група, а не картка.")
            d_row = {"_tool": "attach_product_image", "code": d_c["code"], "uuid": d_c["uuid"], "product": d_c["name"], "url": _s(d.get("url"))}
            if c_ctx.in_forbidden(d_c):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            if d_c["deleted"]:
                raise ValidationError("Картка позначена на видалення.")
            b_main = d.get("set_as_main", True) is not False
            d_row["set_as_main"] = b_main
            d_main = current_main(d_c["uuid"])
            d_row["main_old"] = {"uuid": d_main["uuid"], "name": d_main["name"]} if d_main else None
            c_c = self._check_expected(d, "expected_main_image", d_main["uuid"] if d_main else "") if b_main else None
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            if b_main and d_main and d.get("replace") is not True:
                return _Plan("skipped", "У картки вже є головне зображення (щоб замінити, передайте replace=true).", "has_main_image", d_row)
            s_url = _s(d.get("url"))
            if s_url in d_errors:
                raise d_errors[s_url]
            if l_last[0] != s_url:
                try:
                    l_last[:] = [s_url, image_fetch.fetch_image(s_url, self.conn.catalog_image_hosts, self.conn.catalog_image_max_bytes,
                                                                self.conn.catalog_image_timeout, self.conn.catalog_image_allow_http)]
                except ValidationError as e:
                    d_errors[s_url] = e
                    raise
            c_img = l_last[1]
            s_file = self._image_file_name(d, c_img, d_c["code"])
            n_num = self._next_image_number(d_c["uuid"], d_numbers)
            d_numbers[d_c["uuid"]] = n_num
            d_row.update(file_name=s_file, title=str(n_num), content_type=c_img.content_type, size=len(c_img.data), sha256=c_img.sha256)
            if c_img.converted_from:
                d_row["converted_from"] = c_img.converted_from
            if b_dryRunIn and b_main:
                d_virtual[d_c["uuid"]] = {"uuid": "virtual:" + d_c["uuid"], "name": str(n_num), "deleted": False}
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{
                "kind": "image", "type": "nomenclature", "uuid": d_c["uuid"], "field": "main_image" if b_main else "add_image", "set_main": b_main,
                "code": d_c["code"], "name": d_c["name"], "old": d_main["uuid"] if d_main else "",
                "new": {"file_name": s_file, "title": str(n_num), "size": len(c_img.data), "sha256": c_img.sha256, "content_type": c_img.content_type, "source_url": c_img.url,
                        "converted_from": c_img.converted_from},
                "_data": c_img.data}])
        return self._run("attach_product_image", l_itemsIn, b_dryRunIn, plan, prepare)

    _1C_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".dib", ".rle", ".wmf", ".emf")

    def list_product_images(self, l_codesIn: list, b_checkStorageIn: bool = False) -> dict:
        """Read only. Pictures of cards by code (up to MAX_BATCH): {'cards': [{code, name, uuid, forbidden, main_image, images: [{uuid, name,
        file_name, is_main, opens_in_1c}]}], 'not_found': [codes]}. Use the uuid with set_main_product_image. b_checkStorageIn=True also reads
        what each file holds (storage_type: picture | binary | empty | unknown, storage_type_raw: the 1C type name): slower, it loads the files."""
        if not isinstance(l_codesIn, (list, tuple)) or not l_codesIn:
            raise ValidationError("codes має бути непорожнім списком.")
        if len(l_codesIn) > MAX_BATCH:
            raise ValidationError(f"За один виклик можна передати до {MAX_BATCH} кодів, передано {len(l_codesIn)}.")
        l_codes = [_s(c) for c in l_codesIn]
        l_cards, l_missing = [], []
        with self.conn.lock:
            self.conn.require_connection()
            c_ctx = _Ctx(self)
            d_nodes = self.gw.nodes_by_codes("nomenclature", sorted(set(l_codes)))
            l_found = []
            for s_code in dict.fromkeys(l_codes):
                l_n = [n for n in d_nodes.get(s_code, []) if not n.get("is_group")]
                (l_found.append(l_n[0]) if len(l_n) == 1 else l_missing.append(s_code if not l_n else f"{s_code} (неоднозначний код)"))
            d_imgs = self.gw.images_of([n["uuid"] for n in l_found]) if l_found else {}
            for d_c in l_found:
                d_main = self.gw.main_image(d_c["uuid"])
                s_main = d_main["uuid"] if d_main and not d_main["deleted"] else ""
                l_cards.append({"code": d_c["code"], "name": d_c["name"], "uuid": d_c["uuid"], "forbidden": c_ctx.in_forbidden(d_c), "main_image": s_main or None,
                                "images": [{**i, "is_main": i["uuid"] == s_main, "opens_in_1c": i["file_name"].lower().endswith(self._1C_IMAGE_EXT) and i.get("kind", "Изображение") != ""}
                                           for i in d_imgs.get(d_c["uuid"], [])]})
                if b_checkStorageIn:
                    for i in l_cards[-1]["images"]:
                        i["storage_type"], i["storage_type_raw"] = self.gw.image_storage_type(i["uuid"])
        return {"cards": l_cards, "not_found": l_missing}

    def fix_product_images(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code}]: repairs the card's pictures written by earlier versions so the 1C card form opens again («Невідповідність типів»):
        sets the data kind «Изображение» where it is empty and rewrites the stored value as Картинка where it is ДвоичныеДанные. Pictures that are
        fine, marked for deletion or in a format 1C does not open are not touched."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("code")) for d in l_it if _s(d.get("code"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            d_c = c_ctx.card(_s(d.get("code")))
            if d_c.get("is_group"):
                raise ValidationError(f"'{d_c['code']}' — це група, а не картка.")
            d_row = {"_tool": "fix_product_images", "code": d_c["code"], "uuid": d_c["uuid"], "product": d_c["name"]}
            if c_ctx.in_forbidden(d_c):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            l_all = self.gw.images_of([d_c["uuid"]]).get(d_c["uuid"], [])
            l_changes, l_files, l_skipped = [], [], []
            for i in l_all:
                if not i["file_name"].lower().endswith(self._1C_IMAGE_EXT):
                    if i.get("kind", "") == "":
                        l_skipped.append(i["file_name"])
                    continue
                s_store = self.gw.image_storage_type(i["uuid"])[0]
                b_kind, b_store = i.get("kind", "") == "", s_store == "binary"
                if b_kind:
                    l_changes.append({"kind": "image_kind", "type": "image", "uuid": i["uuid"], "field": "kind", "code": d_c["code"], "name": i["file_name"],
                                      "old": "", "new": self.gw.IMAGE_KIND})
                if b_store:
                    l_changes.append({"kind": "image_storage", "type": "image", "uuid": i["uuid"], "field": "storage", "code": d_c["code"], "name": i["file_name"],
                                      "old": "binary", "new": "picture"})
                if b_kind or b_store:
                    l_files.append({"file": i["file_name"], "uuid": i["uuid"], "kind_empty": b_kind, "storage": s_store})
            d_row["files"] = l_files
            if l_skipped:
                d_row["skipped_files"] = l_skipped
            if not l_changes:
                return _Plan("skipped", "Усі файли картки вже в порядку (або у форматі, який 1С не відкриває).", "nothing_to_fix", d_row)
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_changes)
        return self._run("fix_product_images", l_itemsIn, b_dryRunIn, plan, prepare)

    def rename_product_images(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code}]: gives the card's pictures the running numbers 1, 2, 3 … as «Наименование» (what 1C shows as «Описание изображения»).
        Files whose name is already a plain number stay; the others (named «1.png», «--2257», …) get the next free numbers, oldest first.
        The file name itself and the content are not touched. Journal and undo restore the old names."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("code")) for d in l_it if _s(d.get("code"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            d_c = c_ctx.card(_s(d.get("code")))
            if d_c.get("is_group"):
                raise ValidationError(f"'{d_c['code']}' — це група, а не картка.")
            d_row = {"_tool": "rename_product_images", "code": d_c["code"], "uuid": d_c["uuid"], "product": d_c["name"]}
            if c_ctx.in_forbidden(d_c):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            l_all = [i for i in self.gw.images_of([d_c["uuid"]]).get(d_c["uuid"], []) if i["file_name"].lower().endswith(self._1C_IMAGE_EXT)]
            l_keep = [i for i in l_all if i["name"].strip().isdigit()]
            n_next = max([self._image_number(i["name"]) for i in l_keep] + [0])
            l_changes, l_files = [], []
            for i in l_all:
                if i in l_keep:
                    continue
                n_next += 1
                l_changes.append({"kind": "image_title", "type": "image", "uuid": i["uuid"], "field": "title", "code": d_c["code"], "name": i["file_name"],
                                  "old": i["name"], "new": str(n_next)})
                l_files.append({"file": i["file_name"], "uuid": i["uuid"], "old": i["name"], "new": str(n_next)})
            d_row["files"] = l_files
            if not l_changes:
                return _Plan("skipped", "Усі файли картки вже мають номери.", "nothing_to_rename", d_row)
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_changes)
        return self._run("rename_product_images", l_itemsIn, b_dryRunIn, plan, prepare)

    def set_main_product_image(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, image_uuid, expected_main_image?}]: makes one of the card's existing pictures (list_product_images) its main image.
        The picture must belong to the card, not be marked for deletion and have a format 1C opens. Already main: 'skipped'."""
        d_virtual = {}

        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("code")) for d in l_it if _s(d.get("code"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            d_c = c_ctx.card(_s(d.get("code")))
            if d_c.get("is_group"):
                raise ValidationError(f"'{d_c['code']}' — це група, а не картка.")
            s_img = _s(d.get("image_uuid"))
            d_row = {"_tool": "set_main_product_image", "code": d_c["code"], "uuid": d_c["uuid"], "product": d_c["name"], "image_uuid": s_img}
            if c_ctx.in_forbidden(d_c):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            if d_c["deleted"]:
                raise ValidationError("Картка позначена на видалення.")
            if not s_img:
                raise ValidationError("Потрібен image_uuid (див. list_product_images).")
            if d_c["uuid"] in d_virtual:
                s_cur = d_virtual[d_c["uuid"]]
            else:
                d_m = self.gw.main_image(d_c["uuid"])
                s_cur = d_m["uuid"] if d_m and not d_m["deleted"] else ""
            d_row["main_old"] = s_cur or None
            c_c = self._check_expected(d, "expected_main_image", s_cur)
            if c_c:
                c_c.row = {**c_c.row, **d_row}
                return c_c
            d_img = self.gw.image_info(s_img)
            if d_img is None or d_img["owner_uuid"] != d_c["uuid"]:
                raise ValidationError("Це зображення не належить цій картці (або не знайдено).")
            d_row["file_name"] = d_img["file_name"]
            if d_img["deleted"]:
                raise ValidationError("Зображення позначене на видалення.")
            if not d_img["file_name"].lower().endswith(self._1C_IMAGE_EXT):
                return _Plan.refuse("error", "unsupported_format", f"1С не відкриє файл '{d_img['file_name']}': потрібен jpg, png або bmp. "
                                    "Додайте його заново через attach_product_image.", **d_row)
            if d_img.get("kind", "Изображение") == "":
                return _Plan.refuse("error", "image_kind_empty", "У файла не заповнений вид даних («Изображение»): 1С не покаже картку. "
                                    "Спершу виправте його через fix_product_images.", **d_row)
            if self.gw.image_storage_type(s_img)[0] == "binary":
                return _Plan.refuse("error", "image_storage_binary", "Файл збережений як ДвоичныеДанные, а форма картки очікує Картинка: 1С не відкриє картку. "
                                    "Спершу виправте його через fix_product_images.", **d_row)
            if s_cur == s_img:
                return _Plan("skipped", "Це зображення вже основне.", "already_main", d_row)
            if b_dryRunIn:
                d_virtual[d_c["uuid"]] = s_img
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "main_image", "type": "nomenclature", "uuid": d_c["uuid"], "field": "main_image",
                                                            "code": d_c["code"], "name": d_c["name"], "old": s_cur, "new": s_img}])
        return self._run("set_main_product_image", l_itemsIn, b_dryRunIn, plan, prepare)

    # ======================================================================
    # journal view
    # ======================================================================
    def journal_view(self, s_operationIn: str = "", n_limitIn: int = 50) -> dict:
        """Recent operations, or the entries of one operation / row."""
        if _s(s_operationIn):
            l_e = self.journal.entries(s_operationIn)
            if not l_e:
                raise NotFoundError(f"Операцію '{s_operationIn}' не знайдено в журналі.")
            return {"entries": [{**e, "undone_by": self.journal.undone_by(e)} for e in l_e[:2000]]}
        return {"operations": self.journal.recent(max(1, min(int(n_limitIn), 500))), "journal_path": self.journal.s_path}
