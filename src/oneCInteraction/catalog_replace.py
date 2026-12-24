"""replace_product_in_documents: a duplicate card is replaced by the main one inside the existing documents (posted ones are posted again).

One pair = one row = one database transaction: the documents are edited, then checked (stock of both cards per warehouse, no new negative balance,
source empty, no rows of the source left, debts total unchanged); any failure rolls the whole pair back. Quantities, prices, sums, VAT, warehouse,
date and number are never touched. Setting-of-prices documents are only listed. NOT verified on a real base: see docs."""
import re

from ._normalize import norm
from .catalog_edit_base import RowError, _Plan, _s, _view, _vtext
from .errors import OneCError, ValidationError

_EPS = 1e-6
_PERIOD = re.compile(r"период|період|period|запрет|заборон|закрыт|закрит|prohibit|closed", re.I)


def _sig(l_propsIn: list) -> frozenset:
    return frozenset((norm(p["prop_name"]), norm(_vtext(p["value"]))) for p in l_propsIn if p["value"] is not None)


def _by_key(l_rowsIn: list) -> dict:
    d = {}
    for r in l_rowsIn:
        k = (r["warehouse_uuid"], r.get("variety_uuid") or "")
        d[k] = round(d.get(k, 0.0) + r["qty"], 6)
    return d


class CatalogReplaceMixin:
    def replace_product_in_documents(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{source_code, target_code, variety_map?: [{source_variety_uuid, target_variety_uuid}], expected_source_name?, expected_target_name?}]."""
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
                return _Plan.refuse("error", "marked_not_duplicates", "Пару позначено як «не дублі»: заміну зупинено (ignore_not_duplicate_mark=true знімає зупинку).", **d_row)
            if c_ctx.in_forbidden(d_s) or c_ctx.in_forbidden(d_t):
                return _Plan.refuse("forbidden", "forbidden_group", "Одна з карток лежить у забороненій групі.", **d_row)
            if d_t["deleted"]:
                raise ValidationError("Цільова картка позначена на видалення.")
            for s_k, d_v in (("expected_source_name", d_s), ("expected_target_name", d_t)):
                c_c = self._check_expected(d, s_k, d_v["name"])
                if c_c:
                    c_c.row = {**c_c.row, **d_row}
                    return c_c
            l_docs = self.gw.document_rows(d_s["uuid"])
            l_edit = [x for x in l_docs if not x["readonly"] and not x["deleted"]]
            l_price = [x for x in l_docs if x["readonly"]]
            n_deleted = sum(1 for x in l_docs if x["deleted"] and not x["readonly"])
            d_row.update(price_documents=[{"document": x["doc"], "number": x["number"], "date": str(x["date"]), "rows": len(x["lines"])} for x in l_price],
                         deleted_documents_skipped=n_deleted, unavailable_documents=sorted(getattr(self.gw, "_missing_docs", []) or []))
            if not l_edit:
                return _Plan("skipped", "У проведених і непроведених документах джерела не знайдено.", "no_references", d_row)
            # ---- units: the row's unit belongs to the card, the target needs its own equal one (same classifier unit and coefficient)
            l_su, l_tu = self.gw.units_of(d_s["uuid"]), self.gw.units_of(d_t["uuid"])
            d_umap, l_bad_units = {}, []
            for u in sorted({ln["unit_uuid"] for x in l_edit for ln in x["lines"] if ln["unit_uuid"]}):
                d_u = next((a for a in l_su if a["uuid"] == u), None)
                l_m = [b for b in l_tu if d_u and b["class"] == d_u["class"] and abs(float(b["coef"] or 0) - float(d_u["coef"] or 0)) < _EPS]
                if len(l_m) == 1:
                    d_umap[u] = l_m[0]["uuid"]
                else:
                    l_bad_units.append({"unit": d_u["name"] if d_u else u, "coef": d_u["coef"] if d_u else None, "matches_in_target": len(l_m)})
            if l_bad_units:
                return _Plan.refuse("error", "unit_differs", "Одиниці виміру або коефіцієнти карток різні: нічого не змінено.", **d_row, units=l_bad_units)
            # ---- varieties
            d_vmap, s_err = self._variety_mapping(d, d_s, d_t, l_edit)
            if s_err:
                return _Plan.refuse("error", s_err[0], s_err[1], **d_row, **s_err[2])
            # ---- changes
            l_before = self.gw.stock_balances([d_s["uuid"], d_t["uuid"]])
            l_ch, l_view = [], []
            for x in l_edit:
                l_old = [{"line": ln["line"], "product": d_s["uuid"], "variety": ln["variety_uuid"], "unit": ln["unit_uuid"] or None} for ln in x["lines"]]
                l_new = [{"line": ln["line"], "product": d_t["uuid"], "variety": d_vmap[ln["variety_uuid"]] if ln["variety_uuid"] else "",
                          "unit": d_umap[ln["unit_uuid"]] if ln["unit_uuid"] else None} for ln in x["lines"]]
                s_title = f"{x['doc']} №{x['number']} від {str(x['date'])[:10]}"
                l_ch.append({"kind": "docedit", "type": x["doc"], "uuid": x["uuid"], "table": x["table"], "field": "rows", "old": l_old, "new": l_new,
                             "posted": x["posted"], "code": x["number"], "name": s_title})
                l_view.append({"document": x["doc"], "number": x["number"], "date": str(x["date"]), "posted": x["posted"], "will_repost": x["posted"],
                               "rows": [{"line": ln["line"], "was": {"product": d_s["code"], "variety": ln["variety_name"], "unit": ln["unit_name"]},
                                         "becomes": {"product": d_t["code"], "variety": self._vname(d_t, d_vmap.get(ln["variety_uuid"], "")) if ln["variety_uuid"] else "",
                                                     "unit": next((b["name"] for b in l_tu if b["uuid"] == d_umap.get(ln["unit_uuid"])), "")},
                                         "qty": ln["qty"], "sum": ln["sum"]} for ln in x["lines"]]})
            l_bc, l_bc_left = self._barcode_moves(d, d_s, d_t, d_vmap)
            l_ch += l_bc
            d_row.update(barcodes_to_move=sum(c["new"]["count"] for c in l_bc), barcodes_not_moved=l_bc_left)
            d_sb, d_tb = _by_key([r for r in l_before if r["product_uuid"] == d_s["uuid"]]), _by_key([r for r in l_before if r["product_uuid"] == d_t["uuid"]])
            d_row.update(documents=l_view, documents_count=len(l_view), to_repost=[f"{v['document']} №{v['number']}" for v in l_view if v["will_repost"]],
                         stock_before={"source": [{"warehouse_uuid": k[0], "variety_uuid": k[1], "qty": q} for k, q in d_sb.items()],
                                       "target": [{"warehouse_uuid": k[0], "variety_uuid": k[1], "qty": q} for k, q in d_tb.items()]},
                         stock_expected_after="Залишок source = 0, залишок target зростає на залишок source по кожному складу (перевіряється після запису).",
                         cost_note="Собівартість: чи зміниться, визначити не можна. Проведені документи перепроводяться, партії й собівартість перераховує 1С.",
                         prices_untouched=True)
            l_ch.append({"kind": "pair_check", "type": "replace", "field": "check", "old": None,
                         "new": {"source": d_s["uuid"], "target": d_t["uuid"], "before": l_before, "settlements": self.gw.settlements_total(),
                                 "documents": [c["uuid"] for c in l_ch if c["kind"] == "docedit"]}})
            return _Plan("ok", d_rowIn=d_row, l_changesIn=l_ch)
        return self._run("replace_product_in_documents", l_itemsIn, b_dryRunIn, plan, prepare)

    def _vname(self, d_cardIn: dict, s_varietyUuidIn: str) -> str:
        return next((v["name"] for v in self.gw.varieties_with_props(d_cardIn["uuid"]) if v["uuid"] == s_varietyUuidIn), s_varietyUuidIn)

    def _variety_mapping(self, d_itemIn: dict, d_sIn: dict, d_tIn: dict, l_docsIn: list):
        """({source variety uuid: target variety uuid}, None) or ({}, (reason_code, text, extra row fields))."""
        l_used = sorted({ln["variety_uuid"] for x in l_docsIn for ln in x["lines"] if ln["variety_uuid"]})
        if not l_used:
            return {}, None
        d_explicit = {}
        for m in d_itemIn.get("variety_map") or []:
            d_explicit[_s(m.get("source_variety_uuid"))] = _s(m.get("target_variety_uuid"))
        l_tv = self.gw.varieties_with_props(d_tIn["uuid"])
        d_tv = {v["uuid"]: v for v in l_tv}
        d_out, l_nf, l_amb = {}, [], []
        d_props = self.gw.object_props("variety", l_used)
        for u in l_used:
            if u in d_explicit:
                if d_explicit[u] not in d_tv:
                    return {}, ("variety_not_found", f"variety_map: варіації {d_explicit[u]} немає серед живих варіацій цільової картки.", {})
                d_out[u] = d_explicit[u]
                continue
            s_sig = _sig([{"prop_name": p["prop_name"], "value": p["value"]} for p in d_props.get(u, [])])
            l_m = [v["uuid"] for v in l_tv if s_sig and _sig(v["props"]) == s_sig]
            if len(l_m) == 1:
                d_out[u] = l_m[0]
            elif not l_m:
                l_nf.append({"variety_uuid": u, "properties": sorted(s_sig)})
            else:
                l_amb.append({"variety_uuid": u, "properties": sorted(s_sig), "candidates": l_m})
        if l_amb:
            return {}, ("variety_ambiguous", "У цільової картки кілька підхожих варіацій: вкажіть variety_map. Нічого не створено.", {"ambiguous": l_amb})
        if l_nf:
            return {}, ("variety_not_found", "У цільової картки немає варіації з такими самими значеннями властивостей: вкажіть variety_map або створіть її. Нічого не створено.", {"not_found": l_nf})
        return d_out, None

    def _barcode_moves(self, d_itemIn: dict, d_sIn: dict, d_tIn: dict, d_vmapIn: dict):
        """Barcodes of the source (and of its varieties) go to the target, so the product scans on the main card.
        Returns (regmove changes, barcodes left in place because their variety has no single counterpart in the target)."""
        l_bc = self.gw.barcodes_of(d_sIn["uuid"])
        if not l_bc:
            return [], []
        d_explicit = {_s(m.get("source_variety_uuid")): _s(m.get("target_variety_uuid")) for m in d_itemIn.get("variety_map") or []}
        l_tv = self.gw.varieties_with_props(d_tIn["uuid"])
        d_tv = {v["uuid"]: v for v in l_tv}
        l_extra = sorted({b["variety_uuid"] for b in l_bc if b["variety_uuid"] and b["variety_uuid"] not in d_vmapIn})
        d_props = self.gw.object_props("variety", l_extra) if l_extra else {}
        d_map = dict(d_vmapIn)
        for u in l_extra:
            if d_explicit.get(u) in d_tv:
                d_map[u] = d_explicit[u]
                continue
            s_sig = _sig([{"prop_name": p["prop_name"], "value": p["value"]} for p in d_props.get(u, [])])
            l_m = [v["uuid"] for v in l_tv if s_sig and _sig(v["props"]) == s_sig]
            if len(l_m) == 1:
                d_map[u] = l_m[0]
        d_groups, l_left = {}, []
        for b in l_bc:
            s_v = b["variety_uuid"] or ""
            if s_v and s_v not in d_map:
                l_left.append({"barcode": b["barcode"], "variety_uuid": s_v, "reason": "variety_not_in_target"})
            else:
                d_groups.setdefault((s_v, d_map.get(s_v, "")), []).append(b["barcode"])
        l_ch = [{"kind": "regmove", "type": "barcodes", "field": "barcodes", "old": None,
                 "new": {"from_owner": d_sIn["uuid"], "from_char": s_f, "to_owner": d_tIn["uuid"], "to_char": s_t, "count": len(l_codes), "barcodes": l_codes}}
                for (s_f, s_t), l_codes in d_groups.items()]
        return l_ch, l_left

    # ---- application (called from CatalogEditManager) -----------------------------------
    def _apply_replace(self, d_chIn: dict):
        gw = self.gw
        if d_chIn["kind"] == "docedit":
            try:
                gw.edit_document(d_chIn["type"], d_chIn["uuid"], d_chIn["table"], d_chIn["new"], d_chIn["posted"])
            except OneCError as e:
                raise RowError("period_closed" if _PERIOD.search(str(e)) else "document_write_failed",
                               f"Документ {d_chIn['name']}: {e}" + (" Рядок (пару) відкочено." if _PERIOD.search(str(e)) else "")) from e
            return None
        d = d_chIn["new"]
        l_after = gw.stock_balances([d["source"], d["target"]])
        d_sa = _by_key([r for r in l_after if r["product_uuid"] == d["source"]])
        if any(abs(q) > _EPS for q in d_sa.values()):
            raise RowError("stock_check_failed", f"Після заміни у source лишився залишок: {d_sa}. Пару відкочено.")
        l_b = d["before"]
        d_tb, d_ta = _by_key([r for r in l_b if r["product_uuid"] == d["target"]]), _by_key([r for r in l_after if r["product_uuid"] == d["target"]])
        d_sb = _by_key([r for r in l_b if r["product_uuid"] == d["source"]])

        def per_wh(d_in):
            o = {}
            for (w, _v), q in d_in.items():
                o[w] = round(o.get(w, 0.0) + q, 6)
            return o
        d_w0, d_w1 = {w: round(per_wh(d_tb).get(w, 0.0) + per_wh(d_sb).get(w, 0.0), 6) for w in set(per_wh(d_tb)) | set(per_wh(d_sb))}, per_wh(d_ta)
        for w in set(d_w0) | set(d_w1):
            if abs(d_w0.get(w, 0.0) - d_w1.get(w, 0.0)) > _EPS:
                raise RowError("stock_check_failed", f"Залишок source+target на складі {w} змінився: було {d_w0.get(w, 0.0)}, стало {d_w1.get(w, 0.0)}. Пару відкочено.")
        for k, q in d_ta.items():
            if q < -_EPS and d_tb.get(k, 0.0) >= -_EPS:
                raise RowError("negative_stock", f"Після заміни виник мінусовий залишок {q} (склад {k[0]}, варіація {k[1] or '—'}), якого не було. Пару відкочено.")
        if gw.document_rows(d["source"]) and any(not x["readonly"] and not x["deleted"] for x in gw.document_rows(d["source"])):
            raise RowError("stock_check_failed", "У проведених чи непроведених документах лишились рядки source. Пару відкочено.")
        n_s = gw.settlements_total()
        if d.get("settlements") is not None and n_s is not None and abs(n_s - d["settlements"]) > 0.005:
            raise RowError("settlements_changed", f"Взаєморозрахунки змінились: було {d['settlements']}, стало {n_s}. Пару відкочено.")
        return None

    def _revert_replace(self, d_chIn: dict) -> None:
        if d_chIn["kind"] == "pair_check":
            return
        try:
            self.gw.edit_document(d_chIn["type"], d_chIn["uuid"], d_chIn["table"], d_chIn["old"], d_chIn["posted"])
        except OneCError as e:
            raise RowError("period_closed" if _PERIOD.search(str(e)) else "document_write_failed", f"Документ {d_chIn['name']}: {e}") from e

    def _differs_replace(self, d_eIn: dict) -> str:
        if d_eIn["kind"] != "docedit":
            return ""
        l_now = {x["line"]: x for x in self.gw.document_lines_state(d_eIn["type"], d_eIn["uuid"], d_eIn["table"], [e["line"] for e in d_eIn["new"]])}
        for e in d_eIn["new"]:
            n = l_now[e["line"]]
            if n["product_uuid"] != e["product"] or (e["variety"] is not None and n["variety_uuid"] != e["variety"]):
                return f"Після операції рядок {e['line']} документа змінили."
        return ""
