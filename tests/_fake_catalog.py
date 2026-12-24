"""In-memory stand-in for catalog_com.ComGateway: a tiny catalog with groups, cards, properties, values and varieties."""
import copy

from _fakes import make_conn
from oneCInteraction.catalog_edit import CatalogEditManager
from oneCInteraction.errors import NotFoundError, OneCError


def _g(u, code, name, parent="", deleted=False):
    return {"uuid": u, "code": code, "name": name, "parent_uuid": parent, "is_group": True, "deleted": deleted}


def _p(u, code, name, parent, deleted=False):
    return {"uuid": u, "code": code, "name": name, "parent_uuid": parent, "is_group": False, "deleted": deleted}


def _val(u, code, name, owner, deleted=False):
    return {"uuid": u, "code": code, "name": name, "owner_uuid": owner, "deleted": deleted}


def _var(u, code, name, owner, deleted=False, is_product=True):
    return {"uuid": u, "code": code, "name": name, "owner_uuid": owner, "owner_is_product": is_product, "deleted": deleted}


def _prop(u, code, name, asg, asg_name, deleted=False):
    return {"uuid": u, "code": code, "name": name, "assignment_uuid": asg, "assignment_name": asg_name, "deleted": deleted}


class FakeGateway:
    def __init__(self):
        self.nodes = {
            "nomenclature": {n["uuid"]: n for n in [
                _g("g-shoes", "00000000001", "Взуття"), _g("g-sneak", "00000000002", "Кросівки", "g-shoes"),
                _g("g-empty", "00000000003", "Порожня", "g-shoes"), _g("g-other", "00000000004", "Інше"),
                _g("g-forb", "00000004525", "Заборонена"), _g("g-forb-sub", "00000004530", "Заборонена підгрупа", "g-forb"),
                _g("g-forb2", "00000004661", "Заборонена 2"),
                _p("p1", "00000010001", "Кросівки 1", "g-sneak"), _p("p2", "00000010002", "Кросівки 2", "g-sneak"),
                _p("p3", "00000010003", "Кросівки 3", "g-sneak"), _p("p-forb", "00000019999", "Заборонена картка", "g-forb-sub"),
                _p("pv", "00000010010", "Товар з варіаціями", "g-sneak"), _p("pv2", "00000010011", "Інший товар", "g-sneak"),
                _p("pv3", "00000010012", "Товар з дублем", "g-sneak"), _p("pv-forb", "00000019998", "Заборонений з варіаціями", "g-forb")]},
            "variety": {n["uuid"]: n for n in [
                _var("var-1", "00000000101", "Розмір: M", "pv"), _var("var-2", "00000000102", "Розмір: L", "pv"),
                _var("var-3", "00000000103", "Розмір: M", "pv2"),
                _var("var-4", "00000000104", "Розмір: M", "pv3"), _var("var-5", "00000000105", "Розмір: M", "pv3"),
                _var("var-forb", "00000000106", "Розмір: M", "pv-forb"), _var("var-shared", "00000000107", "Розмір: L", "kind-1", is_product=False)]},
            "value": {n["uuid"]: n for n in [
                _val("v947", "000000947", "M", "pr-size"), _val("v066", "000000066", "M", "pr-size"), _val("v067", "000000067", "L", "pr-size"),
                _val("vred", "000000001", "Червоний", "pr-color"), _val("vblue", "000000002", "Синій", "pr-color"),
                _val("vold", "000000003", "Старий", "pr-color", deleted=True), _val("vsize2", "000000010", "M", "pr-size2")]},
            "property": {n["uuid"]: n for n in [
                _prop("pr-color", "000000001", "Колір", "a-card", "Номенклатура"), _prop("pr-size", "000000004", "Розмір", "a-var", "Характеристики"),
                _prop("pr-size2", "000000005", "Розмір", "a-card", "Номенклатура"), _prop("pr-weight", "000000006", "Вага", "a-card", "Номенклатура"),
                _prop("pr-attr", "000000029", "Атрибут", "a-card", "Номенклатура")]},
        }
        self.kinds = {"pr-color": "catalog", "pr-size": "catalog", "pr-size2": "catalog", "pr-weight": "number", "pr-attr": "catalog"}
        self.reg = {}                       # (object uuid, property uuid) -> value
        self.assignments = {("pr-color", "g-sneak")}
        self.created = 0
        self.writes = []                    # every write, for "dry run changes nothing" checks
        self.fail_on = None                 # (method, argument) that raises
        self.n_codes = {"group": 100, "value": 500, "property": 200}
        for u, pr, v in [("var-1", "pr-size", "v947"), ("var-2", "pr-size", "v067"), ("var-3", "pr-size", "v066"),
                         ("var-4", "pr-size", "v947"), ("var-5", "pr-size", "v066"), ("var-forb", "pr-size", "v947"), ("var-shared", "pr-size", "v067"),
                         ("p1", "pr-color", "vred"), ("p-forb", "pr-color", "vred")]:
            self.reg[(u, pr)] = self._desc(v)
        self.reg[("p2", "pr-weight")] = 42.0
        self.usage_override = {}
        # part 2: stock, prices, barcodes, attachments, orders, documents
        self.stock_rows = [{"product": "pv", "variety": "var-1", "wh": "w1", "qty": 5.0}, {"product": "pv", "variety": "var-2", "wh": "w1", "qty": 3.0},
                           {"product": "pv3", "variety": "var-4", "wh": "w1", "qty": 2.0}, {"product": "p2", "variety": "", "wh": "w1", "qty": 7.0},
                           {"product": "pv2", "variety": "var-3", "wh": "w1", "qty": 1.0}]
        self.prices = [{"id": "pr1", "owner": "pv3", "variety": "var-4", "price_type": "Роздріб", "price": 100.0},
                       {"id": "pr2", "owner": "pv3", "variety": "var-5", "price_type": "Роздріб", "price": 100.0},
                       {"id": "pr3", "owner": "pv", "variety": "var-1", "price_type": "Роздріб", "price": 90.0}]
        self.barcodes = [{"id": "b1", "owner": "pv3", "variety": "var-4", "barcode": "111"}, {"id": "b2", "owner": "pv3", "variety": "var-5", "barcode": "222"},
                         {"id": "b3", "owner": "p1", "variety": "", "barcode": "333"}]
        self.blocked = {}
        self.attachments = {"att1": "p1"}
        self.orders = {}
        self.docs = {}
        self.doc_configs = []
        # replace_product_in_documents
        self.units = {"pv2": [{"uuid": "u-pv2", "name": "Пара", "coef": 1.0, "class": "2010"}], "pv": [{"uuid": "u-pv", "name": "Пара", "coef": 1.0, "class": "2010"}],
                      "pv3": [{"uuid": "u-pv3", "name": "Пара", "coef": 1.0, "class": "2010"}]}
        self.fdocs = [
            {"doc": "ЗаказПоставщику", "table": "Товары", "uuid": "d-order", "number": "00000000079", "date": "2022-02-10T18:31:42", "posted": True, "deleted": False,
             "readonly": False, "wh": "w1", "lines": [{"line": 1, "product": "pv2", "variety_uuid": "var-3", "unit_uuid": "u-pv2", "qty": 1.0, "sum": 74.0}]},
            {"doc": "ПоступлениеТоваровУслуг", "table": "Товары", "uuid": "d-recv", "number": "00000000110", "date": "2022-02-10T18:04:34", "posted": False, "deleted": False,
             "readonly": False, "wh": "w1", "lines": [{"line": 1, "product": "pv2", "variety_uuid": "var-3", "unit_uuid": "u-pv2", "qty": 2.0, "sum": 148.0}]},
            {"doc": "УстановкаЦенНоменклатуры", "table": "Товары", "uuid": "d-price", "number": "00000000005", "date": "2022-03-01T10:00:00", "posted": True, "deleted": False,
             "readonly": True, "wh": "", "lines": [{"line": 1, "product": "pv2", "variety_uuid": "", "unit_uuid": "", "qty": None, "sum": None}]}]
        self.settlements = 100.0
        self.post_drops_stock = False       # simulate a posting that does not move the stock
        self.in_tx = None
        self.nodes["image"] = {"img-old": {"uuid": "img-old", "name": "old.jpg", "file_name": "old.jpg", "owner_uuid": "p3", "deleted": False, "kind": "Изображение"},
                               "img-dead": {"uuid": "img-dead", "name": "dead.jpg", "file_name": "dead.jpg", "owner_uuid": "pv2", "deleted": True, "kind": "Изображение"}}
        self.IMAGE_KIND = "Изображение"
        self.main = {"p3": "img-old", "pv2": "img-dead"}      # card uuid -> main image uuid
        self.blobs = {}

    def _desc(self, u):
        v = self.nodes["value"][u]
        return {"uuid": v["uuid"], "code": v["code"], "name": v["name"]}

    def _kind_of(self, u):
        return next(k for k in ("nomenclature", "variety") if u in self.nodes[k])

    def _fail(self, method, arg=None):
        if self.fail_on and self.fail_on[0] == method and (self.fail_on[1] in (None, arg)):
            raise OneCError(f"boom in {method}")

    # ---- reading -------------------------------------------------------
    def groups(self):
        return [copy.deepcopy(n) for n in self.nodes["nomenclature"].values() if n["is_group"]]

    def nodes_by_uuid(self, kind, uuids):
        return {u: copy.deepcopy(self.nodes[kind][u]) for u in uuids if u in self.nodes[kind]}

    def nodes_by_codes(self, kind, codes):
        out = {}
        for n in self.nodes[kind].values():
            if n["code"] in codes:
                out.setdefault(n["code"], []).append(copy.deepcopy(n))
        return out

    def has_living_children(self, g):
        return any(n["parent_uuid"] == g and not n["deleted"] for n in self.nodes["nomenclature"].values())

    def properties_all(self):
        return [copy.deepcopy(n) for n in self.nodes["property"].values()]

    def property_kind(self, u):
        return self.kinds.get(u, "catalog")

    def values_of(self, p):
        return [copy.deepcopy(n) for n in self.nodes["value"].values() if n["owner_uuid"] == p]

    def object_props(self, kind, uuids):
        out = {u: [] for u in uuids}
        for (o, pr), v in self.reg.items():
            if o in out:
                n = self.nodes["property"][pr]
                out[o].append({"prop_uuid": pr, "prop_code": n["code"], "prop_name": n["name"], "value": copy.deepcopy(v)})
        return out

    def varieties_with_props(self, owner):
        out = []
        for n in self.nodes["variety"].values():
            if n["owner_uuid"] == owner and not n["deleted"]:
                d = copy.deepcopy(n)
                d["props"] = [{"prop_uuid": p["prop_uuid"], "prop_name": p["prop_name"], "value": p["value"]} for p in self.object_props("variety", [n["uuid"]])[n["uuid"]]]
                out.append(d)
        return out

    def varieties_using_value(self, value_uuid):
        return [copy.deepcopy(self.nodes["variety"][o]) for (o, pr), v in self.reg.items()
                if o in self.nodes["variety"] and isinstance(v, dict) and v["uuid"] == value_uuid]

    def variety_names(self, owners):
        return {u: [{"uuid": n["uuid"], "name": n["name"]} for n in self.nodes["variety"].values() if n["owner_uuid"] == u and not n["deleted"]] for u in owners}

    def value_usage(self, value_uuid, forbidden):
        if value_uuid in self.usage_override:
            return self.usage_override[value_uuid]
        d = {"cards": 0, "varieties": 0, "other": 0, "cards_forbidden": 0, "varieties_forbidden": 0}
        for (o, pr), v in self.reg.items():
            if isinstance(v, dict) and v["uuid"] == value_uuid:
                k = self._kind_of(o)
                d["cards" if k == "nomenclature" else "varieties"] += 1
                par = self.nodes["nomenclature"][o]["parent_uuid"] if k == "nomenclature" else self.nodes["nomenclature"][self.nodes["variety"][o]["owner_uuid"]]["parent_uuid"]
                if par in forbidden:
                    d["cards_forbidden" if k == "nomenclature" else "varieties_forbidden"] += 1
        return d

    # ---- writing -------------------------------------------------------
    def set_attr(self, kind, uuid, attr, value):
        self._fail("set_attr", attr)
        self.writes.append(("set_attr", kind, uuid, attr, value))
        n = self.nodes[kind][uuid]
        if attr == "name":
            n["name"] = value
        elif attr == "parent":
            n["parent_uuid"] = value
        elif attr == "deletion_mark":
            n["deleted"] = bool(value)

    def _new(self, kind, base, **kw):
        self.created += 1
        n = {"uuid": f"new-{self.created}", **base, **kw}
        self.nodes[kind][n["uuid"]] = n
        return copy.deepcopy(n)

    def create_group(self, name, parent):
        self.writes.append(("create_group", name, parent))
        self.n_codes["group"] += 1
        return self._new("nomenclature", {"code": f"0000000{self.n_codes['group']}", "name": name, "parent_uuid": parent, "is_group": True, "deleted": False})

    def create_value(self, prop, name):
        self.writes.append(("create_value", prop, name))
        self.n_codes["value"] += 1
        return self._new("value", {"code": f"000000{self.n_codes['value']}", "name": name, "owner_uuid": prop, "deleted": False})

    def create_property(self, name, vtype, template):
        self.writes.append(("create_property", name, vtype, template))
        self.n_codes["property"] += 1
        t = self.nodes["property"][template]
        n = self._new("property", {"code": f"000000{self.n_codes['property']}", "name": name, "assignment_uuid": t["assignment_uuid"],
                                   "assignment_name": t["assignment_name"], "deleted": False})
        self.kinds[n["uuid"]] = "catalog" if vtype == "list" else vtype
        return n

    def set_object_value(self, kind, uuid, prop, value):
        self._fail("set_object_value", prop)
        self.writes.append(("set_object_value", uuid, prop, value))
        if value is None:
            self.reg.pop((uuid, prop), None)
        else:
            self.reg[(uuid, prop)] = copy.deepcopy(value) if not isinstance(value, dict) else self._desc(value["uuid"])

    def main_image(self, card):
        u = self.main.get(card)
        return copy.deepcopy(self.nodes["image"][u]) if u else None

    def image_info(self, uuid):
        n = self.nodes["image"].get(uuid)
        return copy.deepcopy(n) if n else None

    def images_of(self, cards):
        return {c: [{"uuid": n["uuid"], "name": n["name"], "file_name": n["file_name"], "kind": n.get("kind", "Изображение")} for n in self.nodes["image"].values()
                    if n["owner_uuid"] == c and not n["deleted"]] for c in cards}

    def image_storage_type(self, uuid):
        s = self.nodes["image"][uuid].get("storage", "picture")
        return s, {"picture": "Картинка", "binary": "Двоичные данные"}.get(s, "")

    def convert_image_storage(self, uuid, to):
        self._fail("convert_image_storage")
        self.writes.append(("convert_image_storage", uuid, to))
        self.nodes["image"][uuid]["storage"] = to

    def set_image_kind(self, uuid, on):
        self._fail("set_image_kind")
        self.writes.append(("set_image_kind", uuid, on))
        self.nodes["image"][uuid]["kind"] = "Изображение" if on else ""

    def set_image_title(self, uuid, title):
        self._fail("set_image_title")
        self.writes.append(("set_image_title", uuid, title))
        self.nodes["image"][uuid]["name"] = title

    def create_image(self, card, file_name, data, title=""):
        self._fail("create_image")
        self.writes.append(("create_image", card, file_name, len(data)))
        n = self._new("image", {"name": title or file_name, "file_name": file_name, "owner_uuid": card, "deleted": False, "kind": "Изображение", "storage": "picture"})
        self.blobs[n["uuid"]] = data
        return n

    def set_main_image(self, card, image):
        self._fail("set_main_image")
        self.writes.append(("set_main_image", card, image))
        if image:
            self.main[card] = image
        else:
            self.main.pop(card, None)

    def assignment_groups(self, prop):
        return [g for p, g in self.assignments if p == prop]

    def set_assignment(self, prop, group, on):
        self.writes.append(("set_assignment", prop, group, on))
        (self.assignments.add if on else self.assignments.discard)((prop, group))

    # ---- replace_product_in_documents -------------------------------------------
    def document_rows(self, product):
        out = []
        for d in self.fdocs:
            lines = [dict(variety_name=self.nodes["variety"][ln["variety_uuid"]]["name"] if ln["variety_uuid"] else "",
                          unit_name="Пара" if ln["unit_uuid"] else "", unit_coef=1.0, unit_class="2010", **ln) for ln in d["lines"] if ln["product"] == product]
            if lines:
                out.append({**{k: d[k] for k in ("doc", "table", "uuid", "number", "date", "posted", "deleted", "readonly")}, "lines": lines})
        return out

    def units_of(self, product):
        return copy.deepcopy(self.units.get(product, []))

    def stock_balances(self, products):
        return [{"product_uuid": p, **r} for p in products for r in self.stock_of("nomenclature", p)]

    def settlements_total(self):
        return self.settlements

    def tx_begin(self):
        self.in_tx = copy.deepcopy((self.fdocs, self.stock_rows))

    def tx_commit(self):
        self.in_tx = None

    def tx_rollback(self):
        self.fdocs, self.stock_rows = self.in_tx
        self.in_tx = None

    def edit_document(self, doc, uuid, table, edits, posted):
        self._fail("edit_document")
        self.writes.append(("edit_document", doc, uuid))
        d = next(x for x in self.fdocs if x["uuid"] == uuid)
        for e in edits:
            ln = next(x for x in d["lines"] if x["line"] == e["line"])
            if posted and not self.post_drops_stock:
                self._shift(ln["product"], ln["variety_uuid"], d["wh"], -ln["qty"])
                self._shift(e["product"], e["variety"] if e["variety"] is not None else ln["variety_uuid"], d["wh"], ln["qty"])
            ln["product"] = e["product"]
            if e["variety"] is not None:
                ln["variety_uuid"] = e["variety"]
            if e["unit"] is not None:
                ln["unit_uuid"] = e["unit"]

    def _shift(self, product, variety, wh, qty):
        self.stock_rows.append({"product": product, "variety": variety, "wh": wh, "qty": qty})

    def document_lines_state(self, doc, uuid, table, lines):
        d = next(x for x in self.fdocs if x["uuid"] == uuid)
        return [{"line": ln["line"], "product_uuid": ln["product"], "variety_uuid": ln["variety_uuid"], "unit_uuid": ln["unit_uuid"]} for ln in d["lines"] if ln["line"] in lines]

    # ---- part 2 -----------------------------------------------------------
    def stock_of(self, kind, uuid):
        agg = {}
        for r in self.stock_rows:
            if (kind == "nomenclature" and r["product"] == uuid) or (kind == "variety" and r["variety"] == uuid):
                k = (r["wh"], r["variety"] if kind == "nomenclature" else "")
                agg[k] = agg.get(k, 0.0) + r["qty"]
        return [{"warehouse": k[0].upper(), "warehouse_uuid": k[0], "qty": q, "variety_uuid": k[1]} for k, q in agg.items() if abs(q) > 1e-9]

    def open_orders(self, kind, uuid):
        return self.orders.get(uuid, 0)

    def reference_counts(self, kind, uuid):
        return {"documents": {"РеализацияТоваровУслуг": 2}, "prices": len(self.prices_of(kind, uuid)), "barcodes": 0, "unavailable": []}

    def prices_of(self, kind, uuid):
        key = "owner" if kind == "nomenclature" else "variety"
        return [{"price_type": p["price_type"], "price": p["price"], "variety_uuid": p["variety"]} for p in self.prices if p[key] == uuid]

    def barcodes_of(self, product_uuid):
        return [{"barcode": b["barcode"], "variety_uuid": b["variety"]} for b in self.barcodes if b["owner"] == product_uuid]

    def attachments_of(self, product_uuid):
        return [u for u, o in self.attachments.items() if o == product_uuid]

    def move_records(self, reg, from_owner, from_char, to_owner, to_char, keys=None):
        self._fail("move_records", reg)
        self.writes.append(("move_records", reg, from_owner, from_char, to_owner, to_char))
        rows = self.prices if reg == "prices" else self.barcodes
        sig = (lambda r: r["price_type"]) if reg == "prices" else (lambda r: r["barcode"])
        moved = []
        for r in rows:
            if keys is not None:
                if r["id"] not in keys:
                    continue
            elif r["owner"] != from_owner or (from_char is not None and r["variety"] != from_char):
                continue
            new_var = r["variety"] if to_char is None else to_char
            if keys is None and any(o["owner"] == to_owner and o["variety"] == new_var and sig(o) == sig(r) for o in rows if o is not r):
                continue
            r["owner"], r["variety"] = to_owner, new_var
            moved.append(r["id"])
        return moved

    def set_owner(self, kind, uuid, owner):
        self._fail("set_owner", uuid)
        self.writes.append(("set_owner", kind, uuid, owner))
        if kind == "variety":
            self.nodes["variety"][uuid]["owner_uuid"] = owner
        else:
            self.attachments[uuid] = owner

    def _post(self, rows, sign):
        for r in rows:
            fv = r["from_variety"]["uuid"] if r["from_variety"] else ""
            self.stock_rows.append({"product": r["product"]["uuid"], "variety": fv, "wh": r["warehouse"]["uuid"], "qty": -sign * r["qty"]})
            self.stock_rows.append({"product": r["to_product"]["uuid"], "variety": (r["to_variety"] or {}).get("uuid", ""), "wh": r["warehouse"]["uuid"], "qty": sign * r["qty"]})

    def create_stock_document(self, doc_map, header, rows, post):
        self._fail("create_stock_document")
        self.writes.append(("create_stock_document", doc_map["document"], len(rows)))
        u = f"doc-{len(self.docs) + 1}"
        self.docs[u] = {"rows": copy.deepcopy(rows), "posted": True, "deleted": False}
        self._post(rows, 1)
        return {"uuid": u, "number": f"N{len(self.docs)}"}

    def create_decomposition(self, doc_map, d_in):
        self._fail("create_decomposition")
        self.writes.append(("create_decomposition", doc_map["document"], d_in["qty"], d_in["warehouse_uuid"], d_in["source"]["variety"], d_in["target"]["variety"], d_in["comment"]))
        return self.create_stock_document(doc_map, {}, d_in["rows"], True)

    def stock_unit(self, product):
        return copy.deepcopy((self.units.get(product) or [{"uuid": "u-" + product, "name": "шт", "coef": 1.0, "class": "796"}])[0])

    def blocking(self, product, variety, warehouse=""):
        d = self.blocked.get((product, variety, warehouse)) or self.blocked.get((product, variety, "")) or {}
        return {"reserve": d.get("reserve", 0.0), "orders": d.get("orders", {}), "unchecked": d.get("unchecked", [])}

    def cancel_document(self, document, uuid):
        self.writes.append(("cancel_document", document, uuid))
        d = self.docs[uuid]
        if d["posted"]:
            self._post(d["rows"], -1)
        d["posted"], d["deleted"] = False, True

    def document_state(self, document, uuid):
        d = self.docs.get(uuid)
        return {"posted": bool(d and d["posted"]), "deleted": bool(d and d["deleted"])} if d else {"posted": False, "deleted": True}


def make_catalog(read_only=False, **kw):
    """(connection, gateway): a connection whose `catalog` manager works on the in-memory gateway."""
    conn = make_conn(read_only=read_only)
    gw = FakeGateway()
    conn.catalog = CatalogEditManager(conn, gw)
    conn.catalog_property_assignments = kw.get("assignments", {})
    return conn, gw


__all__ = ["make_catalog", "FakeGateway", "NotFoundError"]
