"""Part 2 of catalog editing: duplicates. find_references, merge_varieties, merge_products, move_stock_to_variety.

Same rules as part 1 (dry run by default, rows, journal, undo, forbidden groups). Stock is moved only by a posted document
(`Connection.catalog_documents`, fields checked against the live metadata) and every merge verifies that the product's stock
is the same before and after; if not, the whole row is rolled back. Documents already written keep pointing at the old
variety/card (history is not rewritten); find_references shows how many there are."""
from ._normalize import norm
from .catalog_edit_base import _Plan, _s, _vtext, _view
from .errors import NotFoundError, OneCError, ValidationError


def _total(l_stockIn: list) -> float:
    return round(sum(r["qty"] for r in l_stockIn), 6)


class CatalogMergeMixin:
    # ---- shared helpers ----------------------------------------------------
    def _doc_map(self, s_nameIn: str) -> dict:
        d = self.conn.catalog_documents.get(s_nameIn)
        if not d:
            raise OneCError(f"Документ для '{s_nameIn}' не налаштовано (Connection.catalog_documents['{s_nameIn}']): потрібне рішення програміста 1С, який документ і які поля.")
        return d

    def _doc_rows(self, l_stockIn: list, s_productUuidIn: str, s_fromVarIn: str, s_toVarIn: str, s_toProductUuidIn: str = "") -> list:
        return [{"product": {"kind": "nomenclature", "uuid": s_productUuidIn}, "from_variety": {"kind": "variety", "uuid": s_fromVarIn} if s_fromVarIn else "",
                 "to_variety": {"kind": "variety", "uuid": s_toVarIn} if s_toVarIn else "", "to_product": {"kind": "nomenclature", "uuid": s_toProductUuidIn or s_productUuidIn},
                 "qty": r["qty"], "warehouse": {"catalog": "Склады", "uuid": r["warehouse_uuid"]}, "warehouse_name": r["warehouse"]} for r in l_stockIn]

    @staticmethod
    def _check(l_expectIn: list) -> dict:
        return {"kind": "check", "type": "stock", "field": "stock", "old": None, "new": l_expectIn}

    def _plan_doc_change(self, s_docKeyIn: str, l_rowsIn: list, s_commentIn: str) -> dict:
        self._doc_map(s_docKeyIn)       # refuses (row error) when the document is not configured
        return {"kind": "doc", "type": s_docKeyIn, "field": "document", "old": None, "new": {"rows": l_rowsIn, "comment": s_commentIn}}

    # ---- find_references -----------------------------------------------------
    def find_references(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """Read only. items: [{object_type: 'product'|'variety', object_id: code | UUID}] -> where it is used: documents, registers, prices,
        barcodes, attachments, stock per warehouse and open orders. Counts only; the rows are the documents' business.
        b_dryRunIn is accepted for the common (items, dry_run) call shape of the batch tools and ignored: this tool never writes."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("object_id")) for d in l_it if _s(d.get("object_type")).lower() == "product"})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            s_ot, s_id = _s(d.get("object_type")).lower(), _s(d.get("object_id"))
            if s_ot == "product":
                d_o, s_kind = c_ctx.card(s_id), "nomenclature"
            elif s_ot == "variety":
                d_o, s_kind = c_ctx.variety(s_id), "variety"
            else:
                raise ValidationError("object_type: 'product' або 'variety'.")
            d_row = {"object_type": s_ot, "object_id": s_id, "code": d_o["code"], "uuid": d_o["uuid"], "name": d_o["name"], "deleted": d_o["deleted"],
                     "references": self.gw.reference_counts(s_kind, d_o["uuid"]), "stock": self.gw.stock_of(s_kind, d_o["uuid"]),
                     "open_orders": self.gw.open_orders(s_kind, d_o["uuid"])}
            d_row["stock_total"] = _total(d_row["stock"])
            if s_ot == "product":
                d_row["varieties"] = len(self.gw.varieties_with_props(d_o["uuid"]))
                d_row["forbidden"] = c_ctx.in_forbidden(d_o)
            else:
                d_card = c_ctx.card_by_uuid(d_o["owner_uuid"]) if d_o["owner_is_product"] else None
                d_row["forbidden"] = d_card is None or c_ctx.in_forbidden(d_card)
            return _Plan("info", d_rowIn=d_row)
        return self._run("find_references", l_itemsIn, True, plan, prepare)

    # ---- merge_varieties -------------------------------------------------------
    def merge_varieties(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{source_uuid, target_uuid, expected_source_name?, expected_target_name?}]: two equal varieties of ONE product.
        Equal = the same properties with the same value captions. Stock of the source goes to the target by a posted document, prices and
        barcodes the target lacks move over, the source gets a deletion mark. Stock of the product before and after must be equal."""
        def plan(c_ctx, d):
            d_s, d_t = c_ctx.variety(_s(d.get("source_uuid"))), c_ctx.variety(_s(d.get("target_uuid")))
            d_row = {"source": _view(d_s), "target": _view(d_t)}
            if d_s["uuid"] == d_t["uuid"]:
                raise ValidationError("source_uuid і target_uuid однакові.")
            if d_s["owner_uuid"] != d_t["owner_uuid"] or not d_s["owner_is_product"]:
                return _Plan.refuse("error", "different_products", "Варіації мають належати одному товару (картці).", **d_row)
            d_card = c_ctx.card_by_uuid(d_s["owner_uuid"])
            d_row["product"] = _view(d_card) if d_card else None
            if d_card is None or c_ctx.in_forbidden(d_card):
                return _Plan.refuse("forbidden", "forbidden_group", "Товар лежить у забороненій групі.", **d_row)
            if d_s["deleted"] or d_t["deleted"]:
                raise ValidationError("Варіація позначена на видалення.")
            for s_k, d_v in (("expected_source_name", d_s), ("expected_target_name", d_t)):
                c_c = self._check_expected(d, s_k, d_v["name"])
                if c_c:
                    c_c.row = {**c_c.row, **d_row}
                    return c_c
            d_sib = c_ctx.siblings(d_s["owner_uuid"])

            def sig(u):
                return {(norm(p["prop_name"]), norm(_vtext(p["value"]))) for p in d_sib.get(u, {}).get("props", []) if p["value"] is not None}
            if not sig(d_s["uuid"]) or sig(d_s["uuid"]) != sig(d_t["uuid"]):
                return _Plan.refuse("error", "not_equal", "Варіації не однакові за властивостями й значеннями.", **d_row,
                                    source_props=sorted(sig(d_s["uuid"])), target_props=sorted(sig(d_t["uuid"])))
            l_stock = self.gw.stock_of("variety", d_s["uuid"])
            l_total = self.gw.stock_of("nomenclature", d_s["owner_uuid"])
            d_row.update(stock_moved=[{"warehouse": r["warehouse"], "qty": r["qty"]} for r in l_stock], stock_before=_total(l_total))
            l_ch = []
            if l_stock:
                l_ch.append(self._plan_doc_change("char_correction", self._doc_rows(l_stock, d_s["owner_uuid"], d_s["uuid"], d_t["uuid"]), f"Обʼєднання варіацій {d_s['code']} → {d_t['code']}"))
            n_pr = sum(1 for p in self.gw.prices_of("variety", d_s["uuid"]))
            n_bc = sum(1 for b in self.gw.barcodes_of(d_s["owner_uuid"]) if b["variety_uuid"] == d_s["uuid"])
            d_row.update(prices_to_move=n_pr, barcodes_to_move=n_bc, references=self.gw.reference_counts("variety", d_s["uuid"]))
            for s_reg, n in (("prices", n_pr), ("barcodes", n_bc)):
                if n:
                    l_ch.append({"kind": "regmove", "type": s_reg, "field": s_reg, "old": None, "new": {"from_owner": d_s["owner_uuid"], "from_char": d_s["uuid"],
                                                                                                      "to_owner": d_s["owner_uuid"], "to_char": d_t["uuid"]}})
            l_ch.append({"kind": "attr", "type": "variety", "uuid": d_s["uuid"], "field": "deletion_mark", "old": False, "new": True, "code": d_s["code"], "name": d_s["name"]})
            l_ch.append(self._check([{"kind": "nomenclature", "uuid": d_s["owner_uuid"], "qty": _total(l_total)}]))
            if b_dryRunIn:
                d_sib.pop(d_s["uuid"], None)
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("merge_varieties", l_itemsIn, b_dryRunIn, plan)

    # ---- merge_products ----------------------------------------------------------
    def merge_products(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{source_code, target_code, expected_source_name?, expected_target_name?}]. Moves varieties, barcodes, prices of the varieties and
        attachments of the source card to the target and marks the source for deletion. Stops when the prices differ, when there are open orders,
        when the source has stock (move it first with move_stock_to_variety) or when a variety would clash by name."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get(k)) for d in l_it for k in ("source_code", "target_code") if _s(d.get(k))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            d_s, d_t = c_ctx.card(_s(d.get("source_code"))), c_ctx.card(_s(d.get("target_code")))
            d_row = {"source": _view(d_s), "target": _view(d_t)}
            if d_s["uuid"] == d_t["uuid"] or d_s.get("is_group") or d_t.get("is_group"):
                raise ValidationError("Потрібні дві різні картки (не групи).")
            if self.conn.catalog_not_duplicates.has(d_s["code"], d_t["code"]) and not d.get("ignore_not_duplicate_mark"):
                return _Plan.refuse("error", "marked_not_duplicates", "Пару позначено як «не дублі»: обʼєднувати не можна (ignore_not_duplicate_mark=true знімає зупинку).", **d_row)
            if c_ctx.in_forbidden(d_s) or c_ctx.in_forbidden(d_t):
                return _Plan.refuse("forbidden", "forbidden_group", "Одна з карток лежить у забороненій групі.", **d_row)
            if d_s["deleted"] or d_t["deleted"]:
                raise ValidationError("Картка позначена на видалення.")
            for s_k, d_v in (("expected_source_name", d_s), ("expected_target_name", d_t)):
                c_c = self._check_expected(d, s_k, d_v["name"])
                if c_c:
                    c_c.row = {**c_c.row, **d_row}
                    return c_c
            d_orders = self.gw.open_orders("nomenclature", d_s["uuid"])
            if d_orders:
                return _Plan.refuse("error", "open_orders", f"Є відкриті замовлення: {d_orders}.", **d_row)
            l_stock = self.gw.stock_of("nomenclature", d_s["uuid"])
            if l_stock:
                return _Plan.refuse("error", "has_stock", "У джерела є залишок: спершу move_stock_to_variety.", **d_row, stock=[{"warehouse": r["warehouse"], "qty": r["qty"]} for r in l_stock])
            l_vs, l_vt = self.gw.varieties_with_props(d_s["uuid"]), self.gw.varieties_with_props(d_t["uuid"])
            d_nm = {v["uuid"]: norm(v["name"]) for v in l_vs}
            d_tn = {v["uuid"]: norm(v["name"]) for v in l_vt}
            l_clash = sorted(v["name"] for v in l_vs if norm(v["name"]) in set(d_tn.values()))
            if l_clash:
                return _Plan.refuse("error", "variety_clash", f"У цільової картки вже є варіації з такими назвами: {l_clash}. Спершу злийте їх (merge_varieties) або перейменуйте.", **d_row)
            l_diff = self._price_diff(self.gw.prices_of("nomenclature", d_s["uuid"]), self.gw.prices_of("nomenclature", d_t["uuid"]), d_nm, d_tn)
            if l_diff:
                return _Plan.refuse("error", "prices_differ", "Ціни різні, зупинено.", **d_row, price_differences=l_diff)
            l_att = self.gw.attachments_of(d_s["uuid"])
            l_bc = self.gw.barcodes_of(d_s["uuid"])
            d_row.update(varieties_to_move=[_view(v) for v in l_vs], barcodes_to_move=len(l_bc), attachments_to_move=len(l_att),
                         references=self.gw.reference_counts("nomenclature", d_s["uuid"]))
            l_ch = [{"kind": "attr", "type": "variety", "uuid": v["uuid"], "field": "owner", "old": d_s["uuid"], "new": d_t["uuid"], "code": v["code"], "name": v["name"]} for v in l_vs]
            l_ch += [{"kind": "attr", "type": "attachment", "uuid": u, "field": "owner", "old": d_s["uuid"], "new": d_t["uuid"], "code": "", "name": "вкладення"} for u in l_att]
            for s_reg in ("prices", "barcodes"):
                l_ch.append({"kind": "regmove", "type": s_reg, "field": s_reg, "old": None,
                             "new": {"from_owner": d_s["uuid"], "from_char": None, "to_owner": d_t["uuid"], "to_char": None}})
            l_ch.append({"kind": "attr", "type": "nomenclature", "uuid": d_s["uuid"], "field": "deletion_mark", "old": False, "new": True, "code": d_s["code"], "name": d_s["name"]})
            if b_dryRunIn:
                d_s["deleted"] = True
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("merge_products", l_itemsIn, b_dryRunIn, plan, prepare)

    @staticmethod
    def _price_diff(l_srcIn: list, l_dstIn: list, d_srcNamesIn: dict, d_dstNamesIn: dict) -> list:
        """Price types present on both sides with different values; varieties are matched by name (product-level prices by type)."""
        def idx(l_p, d_names):
            return {(p["price_type"], d_names.get(p["variety_uuid"], "") if p["variety_uuid"] else ""): p["price"] for p in l_p}
        a, b = idx(l_srcIn, d_srcNamesIn), idx(l_dstIn, d_dstNamesIn)
        return [{"price_type": k[0], "variety": k[1], "source": a[k], "target": b[k]} for k in sorted(set(a) & set(b)) if abs(a[k] - b[k]) > 1e-9]

    # ---- move_stock_to_variety -----------------------------------------------------
    def move_stock_to_variety(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{source_code, source_variety_uuid?, source_without_variety?, target_variety_uuid | target_code, warehouse_uuid?, qty?, comment?}]. Stock «without
        characteristic» moves too: source_without_variety=true takes the source card's stock without a variety, and without target_variety_uuid the target is the
        card target_code (its stock without a variety). Every source variety goes to its own target
        variety, one posted document (КомплектацияНоменклатуры, «разукомплектация») per pair «variety + warehouse». Without warehouse_uuid and qty the whole
        balance of the variety on all warehouses moves. source_variety_uuid may be left out only when the card's stock sits on one variety (or none).
        Stops (row error): negative or too small balance, reserve, open orders, different units, forbidden group. Afterwards the balances of source and
        target on every warehouse are compared with the expected ones. Undo cancels the documents."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get(k)) for d in l_it for k in ("source_code", "target_code") if _s(d.get(k))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")] or l_n

        def plan(c_ctx, d):
            s_tv = _s(d.get("target_variety_uuid"))
            d_s = c_ctx.card(_s(d.get("source_code")))
            if s_tv:
                d_v = c_ctx.variety(s_tv)
                d_row = {"source": _view(d_s), "target_variety": _view(d_v)}
                if not d_v["owner_is_product"]:
                    return _Plan.refuse("forbidden", "shared_owner", "Власник варіації не картка товару.", **d_row)
                d_t = c_ctx.card_by_uuid(d_v["owner_uuid"])
            else:   # target without a variety: target_code names the card
                if not _s(d.get("target_code")):
                    raise ValidationError("Потрібен target_variety_uuid, а для залишку без характеристики target_code (картка призначення).")
                d_v, d_t = None, c_ctx.card(_s(d.get("target_code")))
                if d_t.get("is_group"):
                    raise ValidationError("target_code має бути карткою, не групою.")
                d_row = {"source": _view(d_s), "target_variety": None, "target_without_variety": True}
            d_row["target_product"] = _view(d_t) if d_t else None
            if d_t is None or c_ctx.in_forbidden(d_s) or c_ctx.in_forbidden(d_t):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка або товар варіації лежить у забороненій групі.", **d_row)
            if d_s["uuid"] == d_t["uuid"]:
                raise ValidationError("Для переводу в межах одного товару є merge_varieties.")
            if d_s["deleted"] or (d_v or d_t)["deleted"]:
                raise ValidationError("Обʼєкт позначений на видалення.")
            s_sv, s_wh, n_qty = _s(d.get("source_variety_uuid")), _s(d.get("warehouse_uuid")), d.get("qty")
            d_sv = None
            if s_sv:
                d_sv = c_ctx.variety(s_sv)
                if d_sv["owner_uuid"] != d_s["uuid"]:
                    raise ValidationError("source_variety_uuid не належить картці source_code.")
                d_row["source_variety"] = _view(d_sv)
            l_all = self.gw.stock_of("nomenclature", d_s["uuid"])
            b_src_none = bool(d.get("source_without_variety"))
            if b_src_none and s_sv:
                raise ValidationError("source_without_variety не поєднується з source_variety_uuid.")
            if not s_sv and not b_src_none and len({r["variety_uuid"] or "" for r in l_all}) > 1:
                return _Plan.refuse("error", "source_variety_required", "Залишок картки лежить на кількох варіаціях: вкажіть source_variety_uuid.", **d_row,
                                    varieties=sorted({r["variety_uuid"] or "" for r in l_all}))
            l_rows = [r for r in l_all if (r["variety_uuid"] or "") == s_sv] if (s_sv or b_src_none) else list(l_all)
            if s_wh:
                l_rows = [r for r in l_rows if r["warehouse_uuid"] == s_wh]
            if n_qty is not None:
                try:
                    n_qty = round(float(n_qty), 6)
                except (TypeError, ValueError):
                    raise ValidationError("qty має бути числом.") from None
                if n_qty <= 0:
                    raise ValidationError("qty має бути більше нуля.")
                if len(l_rows) != 1:
                    return _Plan.refuse("error", "warehouse_required" if len(l_rows) > 1 else "insufficient_stock",
                                        "Для qty потрібен рівно один склад із залишком (warehouse_uuid)." if len(l_rows) > 1 else "На цьому складі немає залишку.",
                                        **d_row, stock=[{"warehouse": r["warehouse"], "qty": r["qty"]} for r in l_rows])
            if not l_rows:
                return _Plan("skipped", "У цієї варіації джерела немає залишку.", "unchanged", d_row)
            l_neg = [r for r in l_rows if r["qty"] < 0]
            if l_neg:
                return _Plan.refuse("error", "negative_stock", "Мінусовий залишок джерела: спершу виправте облік.", **d_row,
                                    stock=[{"warehouse": r["warehouse"], "qty": r["qty"]} for r in l_neg])
            if n_qty is not None and n_qty > l_rows[0]["qty"] + 1e-9:
                return _Plan.refuse("error", "insufficient_stock", f"Залишок {l_rows[0]['qty']} менший за qty {n_qty}.", **d_row)
            su, tu = self.gw.stock_unit(d_s["uuid"]), self.gw.stock_unit(d_t["uuid"])
            if su["class"] != tu["class"] or abs(float(su["coef"] or 0) - float(tu["coef"] or 0)) > 1e-9:
                return _Plan.refuse("error", "unit_differs", f"Одиниці зберігання різні: {su['name']} і {tu['name']}.", **d_row)
            s_tvu = d_v["uuid"] if d_v else ""
            l_tgt = self.gw.stock_of("variety", s_tvu) if d_v else [r for r in self.gw.stock_of("nomenclature", d_t["uuid"]) if not r["variety_uuid"]]
            d_tb = {r["warehouse_uuid"]: r["qty"] for r in l_tgt}
            d_row["target_stock_before"] = _total(l_tgt)
            l_block = []
            for r in l_rows:
                d_b = self.gw.blocking(d_s["uuid"], r["variety_uuid"] or "", r["warehouse_uuid"])
                if d_b["unchecked"]:
                    return _Plan.refuse("error", "check_failed", f"Не вдалося перевірити резерви й замовлення ({', '.join(d_b['unchecked'])}): нічого не змінено.", **d_row)
                if d_b["reserve"] or d_b["orders"]:
                    l_block.append({"warehouse": r["warehouse"], "reserve": d_b["reserve"], "open_orders": d_b["orders"]})
            if l_block:
                return _Plan.refuse("error", "reserved_or_ordered", "Товар у резерві або у відкритих замовленнях.", **d_row, blocking=l_block)
            if not self.conn.catalog_documents.get("stock_move"):
                return _Plan.refuse("error", "document_not_configured", "Документ переведення залишку не налаштовано (Connection.catalog_documents['stock_move']).", **d_row)
            s_comment0 = _s(d.get("comment")) or f"Обʼєднання дублів: {d_s['code']} → {d_t['code']}"
            l_ch, l_docs, d_exp, d_tgt_add = [], [], {}, {}
            for r in l_rows:
                n_q = n_qty if n_qty is not None else r["qty"]
                s_fv = r["variety_uuid"] or ""
                l_ch.append({"kind": "doc", "type": "stock_move", "field": "document", "old": None,
                             "new": {"rows": self._doc_rows([{**r, "qty": n_q}], d_s["uuid"], s_fv, s_tvu, d_t["uuid"]), "comment": s_comment0, "qty": n_q,
                                     "warehouse_uuid": r["warehouse_uuid"], "source": {"product": d_s["uuid"], "variety": s_fv, "unit": su["uuid"], "coef": su["coef"]},
                                     "target": {"product": d_t["uuid"], "variety": s_tvu, "unit": tu["uuid"], "coef": tu["coef"]}}})
                d_exp[(s_fv, r["warehouse_uuid"])] = round(r["qty"] - n_q, 6)
                d_tgt_add[r["warehouse_uuid"]] = round(d_tgt_add.get(r["warehouse_uuid"], 0.0) + n_q, 6)
                l_docs.append({"source_variety": d_sv["name"] if d_sv else (s_fv or None), "source_variety_uuid": s_fv or None, "target_variety": d_v["name"] if d_v else None,
                               "warehouse": r["warehouse"], "warehouse_uuid": r["warehouse_uuid"], "qty": n_q, "comment": s_comment0,
                               "source_before": r["qty"], "source_after": round(r["qty"] - n_q, 6),
                               "target_before": d_tb.get(r["warehouse_uuid"], 0.0), "target_after": None})
            for x in l_docs:
                x["target_after"] = round(x["target_before"] + d_tgt_add[x["warehouse_uuid"]], 6)
            d_row.update(documents=l_docs, documents_count=len(l_docs), stock_moved=[{"warehouse": x["warehouse"], "qty": x["qty"], "from_variety": x["source_variety_uuid"]} for x in l_docs])
            l_chk = [{"kind": "pv_wh", "product": d_s["uuid"], "variety": s_fv, "warehouse": w, "qty": q} for (s_fv, w), q in d_exp.items()]
            l_chk += [{"kind": "pv_wh", "product": d_t["uuid"], "variety": s_tvu, "warehouse": w, "qty": round(d_tb.get(w, 0.0) + q, 6)} for w, q in d_tgt_add.items()]
            l_ch.append(self._check(l_chk))
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("move_stock_to_variety", l_itemsIn, b_dryRunIn, plan, prepare)

    # ---- pairs that are not duplicates -------------------------------------------
    def mark_not_duplicates(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code_a, code_b, reason?, remove?: bool}]: cards that were checked and are NOT duplicates (e.g. the same model of different brands).
        merge_products and replace_product_in_documents refuse such pairs; remove=true takes the mark off. Writes only the local list, never the base."""
        if not isinstance(l_itemsIn, (list, tuple)) or not l_itemsIn or len(l_itemsIn) > 200:
            raise ValidationError("items має бути непорожнім списком до 200 елементів.")
        c_store, l_rows = self.conn.catalog_not_duplicates, []
        self.conn.guard_write(b_dryRunIn)
        with self.conn.lock:
            self.conn.require_connection()
            l_codes = sorted({_s(d.get(k)) for d in l_itemsIn if isinstance(d, dict) for k in ("code_a", "code_b") if _s(d.get(k))})
            d_cards = self.gw.nodes_by_codes("nomenclature", l_codes)
            for i, d in enumerate(l_itemsIn, 1):
                d_r = {"index": i}
                try:
                    if not isinstance(d, dict):
                        raise ValidationError("Елемент має бути обʼєктом.")
                    l_ab = []
                    for k in ("code_a", "code_b"):
                        s_c = _s(d.get(k))
                        l_hit = [n for n in d_cards.get(s_c, []) if not n.get("is_group")]
                        if len(l_hit) != 1:
                            raise NotFoundError(f"Картку з кодом '{s_c}' не знайдено." if not l_hit else f"Код '{s_c}' неоднозначний.")
                        l_ab.append(l_hit[0])
                    if l_ab[0]["code"] == l_ab[1]["code"]:
                        raise ValidationError("Потрібні дві різні картки.")
                    b_rm = bool(d.get("remove"))
                    d_r.update(a=_view(l_ab[0]), b=_view(l_ab[1]), remove=b_rm)
                    b_has = c_store.has(l_ab[0]["code"], l_ab[1]["code"])
                    if b_has == (not b_rm):
                        d_r["status"] = "unchanged"
                        d_r["reason"] = "Пару вже позначено." if b_has else "Пари немає в списку."
                    elif b_dryRunIn:
                        d_r["status"] = "would_change"
                    else:
                        c_store.remove(l_ab[0]["code"], l_ab[1]["code"]) if b_rm else c_store.add(l_ab[0]["code"], l_ab[1]["code"], _s(d.get("reason")))
                        d_r["status"] = "changed"
                except (ValidationError, NotFoundError) as e:
                    d_r.update(status="error", reason=str(e), reason_code="invalid" if isinstance(e, ValidationError) else "not_found")
                l_rows.append(d_r)
        d_sum = {}
        for r in l_rows:
            d_sum[r["status"]] = d_sum.get(r["status"], 0) + 1
        return {"tool": "mark_not_duplicates", "dry_run": b_dryRunIn, "summary": d_sum, "results": l_rows}

    def list_not_duplicates(self) -> dict:
        return {"pairs": self.conn.catalog_not_duplicates.entries()}

    # ---- application of the part 2 change kinds (called from CatalogEditManager) ------------
    def _apply_merge(self, d_chIn: dict):
        k, gw = d_chIn["kind"], self.gw
        if k == "doc":
            d_map = self._doc_map(d_chIn["type"])
            if d_map.get("kind") == "decompose":
                return {**gw.create_decomposition(d_map, d_chIn["new"]), "map": d_chIn["type"]}
            d_res = gw.create_stock_document(d_map, {"comment": d_chIn["new"].get("comment", "")}, d_chIn["new"]["rows"], True)
            return {**d_res, "map": d_chIn["type"]}
        if k == "regmove":
            d = d_chIn["new"]
            return {"keys": gw.move_records(d_chIn["type"], d["from_owner"], d["from_char"], d["to_owner"], d["to_char"])}
        if k == "check":
            for e in d_chIn["new"]:
                if e["kind"] == "pv_wh":
                    n = round(sum(r["qty"] for r in gw.stock_of("nomenclature", e["product"]) if (r["variety_uuid"] or "") == e["variety"] and r["warehouse_uuid"] == e["warehouse"]), 6)
                    if abs(n - e["qty"]) > 1e-6:
                        raise OneCError(f"Перевірка залишку не пройшла (склад {e['warehouse']}): очікувалось {e['qty']}, у базі {n}. Рядок відкочено.")
                    continue
                n = _total(gw.stock_of(e["kind"], e["uuid"]))
                if abs(n - e["qty"]) > 1e-6:
                    raise OneCError(f"Перевірка залишку не пройшла: очікувалось {e['qty']}, у базі {n}. Рядок відкочено.")
            return None
        raise OneCError(f"Невідомий вид зміни '{k}'.")

    def _revert_merge(self, d_chIn: dict) -> None:
        k, gw = d_chIn["kind"], self.gw
        if k == "doc":
            gw.cancel_document(self._doc_map(d_chIn["type"])["document"], d_chIn["new"]["uuid"])
        elif k == "regmove":
            d = d_chIn["new"]
            gw.move_records(d_chIn["type"], d["to_owner"], d["to_char"], d["from_owner"], d["from_char"], d_chIn["new"].get("keys") or [])
        # 'check' has nothing to revert

    def _differs_merge(self, d_eIn: dict) -> str:
        if d_eIn["kind"] == "doc":
            d_st = self.gw.document_state(self._doc_map(d_eIn["type"])["document"], d_eIn["new"]["uuid"])
            return "" if d_st.get("posted") and not d_st.get("deleted") else "Документ уже скасовано або не проведений."
        return ""
