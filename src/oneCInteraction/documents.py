"""Document creation/reading/posting: sales order, realization (also without an order), receipt, invoice, return.

Rules for every create_* method:
  * guard_write first (ReadOnlyError before any call to 1C; dry runs are allowed and write nothing),
  * all validation problems are collected in WriteResult.l_errors (dry run returns them, a real run raises ValidationError),
  * documents are only saved unposted unless b_postIn=True (a failed posting falls back to a plain save + warning),
  * nothing is ever deleted.
Metadata names come from 'Реквізити_ключових_об'єктів.md'.
"""
import re
from datetime import datetime, timedelta

from ._com import com_date, to_simple, uuid_of
from ._normalize import closest, norm
from .errors import NotFoundError, OneCError, ValidationError
from .log import log_sys
from . import structures

_DOC_TYPES = {
    "ЗаказКлиента": "ЗаказПокупателя", "ЗаказПокупателя": "ЗаказПокупателя",
    "РеализацияТоваровУслуг": "РеализацияТоваровУслуг", "ПоступлениеТоваровУслуг": "ПоступлениеТоваровУслуг",
    "СчетНаОплатуПокупателю": "СчетНаОплатуПокупателю", "ВозвратТоваровОтПокупателя": "ВозвратТоваровОтПокупателя",
    "ЗаказПоставщику": "ЗаказПоставщику", "СчетНаОплатуПоставщика": "СчетНаОплатуПоставщика",
}
_PRINT_FORMS = {
    "ЗаказПокупателя": ["ЗаказПокупателя", "Заказ", "СчетЗаказ", "Счет"],
    "РеализацияТоваровУслуг": ["Накладная", "РасходнаяНакладная", "РеализацияТоваровУслуг"],
    "СчетНаОплатуПокупателю": ["СчетНаОплатуПокупателю", "СчетЗаказ", "Счет", "СчетНаОплату"],
    "ПоступлениеТоваровУслуг": ["ПоступлениеТоваровУслуг"],
    "ЗаказПоставщику": ["ЗаказПоставщику", "Заказ"],
    "ВозвратТоваровОтПокупателя": ["ВозвратТоваровОтПокупателя"],
}
_MAX_TABLE_ROWS = 1000


def _fail(c_planIn: structures.WriteResult) -> structures.WriteResult:
    if c_planIn.l_errors and not c_planIn.b_dry_run:
        raise ValidationError("; ".join(c_planIn.l_errors), c_planIn.l_errors)
    return c_planIn


class DocumentsManager:
    def __init__(self, c_connectionIn):
        self.c_connection = c_connectionIn

    @property
    def c_v8(self):
        return self.c_connection.c_v8

    # ---- lookups -------------------------------------------------------
    @staticmethod
    def _doc_name(s_docTypeIn: str) -> str:
        s_name = _DOC_TYPES.get(s_docTypeIn)
        if not s_name:
            raise ValidationError(f"Невідомий тип документа '{s_docTypeIn}'. Допустимі: {', '.join(_DOC_TYPES)}.")
        return s_name

    def _ref_by_uuid(self, s_docNameIn: str, s_uuidIn: str):
        """Reference of an existing document by UUID or None (GetRef alone does not prove the document exists)."""
        try:
            c_ref = getattr(self.c_v8.Documents, s_docNameIn).GetRef(self.c_v8.NewObject("UUID", s_uuidIn))
        except Exception:
            return None
        return c_ref if self.c_connection.first_ref(f"SELECT TOP 1 Ссылка AS Ref FROM Документ.{s_docNameIn} WHERE Ссылка = &R", {"R": c_ref}) is not None else None

    def _find_doc(self, s_docTypeIn: str, s_idIn: str):
        """Document reference by UUID or by number (latest first). Raises NotFoundError."""
        self.c_connection.require_connection()
        s_name, s_id = self._doc_name(s_docTypeIn), str(s_idIn).strip()
        c_ref = self._ref_by_uuid(s_name, s_id) if "-" in s_id and len(s_id) in (32, 36) else None
        if c_ref is None:
            c_ref = self.c_connection.first_ref(
                f"SELECT TOP 1 Ссылка AS Ref FROM Документ.{s_name} WHERE Номер = &N ORDER BY Дата DESC", {"N": s_id})
        if c_ref is None:
            raise NotFoundError(f"Документ {s_name} '{s_id}' не знайдено.")
        return c_ref

    def _find_uuid_any_type(self, s_uuidIn: str):
        for s_name in dict.fromkeys(_DOC_TYPES.values()):
            c_ref = self._ref_by_uuid(s_name, s_uuidIn)
            if c_ref is not None:
                return s_name, c_ref
        raise NotFoundError(f"Документ з UUID '{s_uuidIn}' не знайдено серед підтримуваних типів.")

    # ---- reading / posting / printing ----------------------------------
    def get(self, s_docTypeIn: str, s_numberOrUuidIn: str) -> dict:
        """Full document: {type, uuid, number, date, posted, header{...}, tables{name: [row,...]}} as simple values."""
        with self.c_connection.lock:
            c_ref = self._find_doc(s_docTypeIn, s_numberOrUuidIn)
            c_obj = c_ref.GetObject()
            c_md = c_obj.Метаданные()
            f = lambda v: to_simple(self.c_v8, v)
            d_header = {}
            for c_attr in c_md.Реквизиты:
                d_header[str(c_attr.Имя)] = f(getattr(c_obj, str(c_attr.Имя)))
            d_tables = {}
            for c_ts in c_md.ТабличныеЧасти:
                l_names = [str(a.Имя) for a in c_ts.Реквизиты]
                l_rows = []
                for c_row in getattr(c_obj, str(c_ts.Имя)):
                    if len(l_rows) >= _MAX_TABLE_ROWS:
                        break
                    l_rows.append({s: f(getattr(c_row, s)) for s in l_names})
                d_tables[str(c_ts.Имя)] = l_rows
            return {"type": self._doc_name(s_docTypeIn), "uuid": uuid_of(self.c_v8, c_ref), "number": str(c_obj.Номер),
                    "date": f(c_obj.Дата), "posted": bool(c_obj.Проведен), "header": d_header, "tables": d_tables}

    def _post_op(self, s_uuidIn: str, b_postIn: bool, b_dryRunIn: bool) -> structures.WriteResult:
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("post" if b_postIn else "unpost", b_dryRunIn)
        with self.c_connection.lock:
            self.c_connection.require_connection()
            s_name, c_ref = self._find_uuid_any_type(s_uuidIn)
            c_obj = c_ref.GetObject()
            c_plan.s_uuid, c_plan.s_number = s_uuidIn, str(c_obj.Номер)
            c_plan.d_fields = {"type": s_name, "was_posted": bool(c_obj.Проведен), "now_posted": b_postIn}
            if bool(c_obj.Проведен) == b_postIn:
                c_plan.l_warnings.append("Документ вже в потрібному стані, нічого не змінено.")
                c_plan.b_posted = b_postIn
                return c_plan
            if not b_dryRunIn:
                c_mode = self.c_v8.DocumentWriteMode.Posting if b_postIn else self.c_v8.DocumentWriteMode.UndoPosting
                self.c_connection.com_write(c_obj, f"документ {s_name} №{c_plan.s_number}", c_mode)
            c_plan.b_posted = b_postIn
        return c_plan

    def post(self, s_uuidIn: str, b_dryRunIn: bool = False) -> structures.WriteResult:
        """Posts an existing document (blocked by read_only)."""
        return self._post_op(s_uuidIn, True, b_dryRunIn)

    def unpost(self, s_uuidIn: str, b_dryRunIn: bool = False) -> structures.WriteResult:
        """Cancels posting of a document (blocked by read_only). The document itself stays."""
        return self._post_op(s_uuidIn, False, b_dryRunIn)

    def print(self, s_docTypeIn: str, s_idIn: str, s_formIn: str = "") -> bytes:
        """PDF bytes of the printed form (s_formIn = template name; default forms per document type)."""
        with self.c_connection.lock:
            c_ref = self._find_doc(s_docTypeIn, s_idIn)
            l_forms = ([s_formIn] if s_formIn else []) + _PRINT_FORMS.get(self._doc_name(s_docTypeIn), [])
            c_pdf = self.c_connection.orders.print_document(c_ref.GetObject(), l_forms)
        if not c_pdf:
            raise OneCError(f"Не вдалося сформувати PDF для {s_docTypeIn} '{s_idIn}' (форми: {', '.join(l_forms)}).")
        return c_pdf

    # ---- shared validation ---------------------------------------------
    def _org(self, c_planIn):
        """Organisation from Connection.s_organisation_code; without a code the only organisation of the base is used
        (several organisations: an error that lists them, so the caller can configure the code)."""
        s_code = self.c_connection.s_organisation_code
        if s_code:
            return self._try(c_planIn, lambda: self.c_connection.find_ref("Организации", s_codeIn=s_code, s_whatIn="Організацію"))
        l_orgs = self.c_connection.query_rows(
            "SELECT TOP 6 Ссылка AS OrgRef, Код AS Code, Наименование AS Name FROM Справочник.Организации WHERE ПометкаУдаления = ЛОЖЬ", None, 6)
        if len(l_orgs) == 1:
            c_planIn.l_warnings.append(f"Код організації не задано: використано єдину організацію '{l_orgs[0]['Name']}' (код {l_orgs[0]['Code']}).")
            return self._try(c_planIn, lambda: self.c_connection.find_ref("Организации", s_codeIn=l_orgs[0]["Code"], s_whatIn="Організацію"))
        s_list = "; ".join(f"{o['Name']} (код {o['Code']})" for o in l_orgs) or "жодної"
        c_planIn.l_errors.append("Не задано код організації (Connection.s_organisation_code; для MCP змінна ONEC_ORGANISATION_CODE у .env). "
                                 f"Організації бази: {s_list}.")
        return None

    def _warehouse(self, c_planIn, s_valueIn: str):
        """Warehouse by 1C code, then by exact name, then by name ignoring case/spaces/look-alike letters.
        Not found: the error lists the closest names, so the caller can retry with the right value."""
        s_value = str(s_valueIn or "").strip()
        if not s_value:
            c_planIn.l_errors.append("Не вказано склад (код або назву).")
            return None
        c_cat = self.c_v8.Catalogs.Склады
        for fn in (lambda: c_cat.FindByCode(s_value), lambda: c_cat.FindByDescription(s_value, True)):
            try:
                c_ref = fn()
            except Exception:
                continue
            if c_ref is not None and not c_ref.IsEmpty():
                return c_ref
        l_rows = self.c_connection.query_rows(
            "SELECT Ссылка AS WhRef, Код AS Code, Наименование AS Name FROM Справочник.Склады WHERE ПометкаУдаления = ЛОЖЬ", None, 500)
        l_hit = [r for r in l_rows if norm(r["Name"]) == norm(s_value) or norm(r["Code"]) == norm(s_value)]
        if len(l_hit) == 1:
            return self.c_connection.find_ref("Склады", s_codeIn=l_hit[0]["Code"], s_whatIn="Склад")
        if len(l_hit) > 1:
            c_planIn.l_errors.append(f"Склад '{s_value}' неоднозначний: " + "; ".join(f"{r['Name']} (код {r['Code']})" for r in l_hit[:5]) + ". Вкажіть код.")
            return None
        l_near = closest(s_value, [r["Name"] for r in l_rows])
        s_hint = ("Схожі: " + "; ".join(l_near) + ".") if l_near else "Список: get_catalog warehouses."
        c_planIn.l_errors.append(f"Склад '{s_value}' не знайдено ні за кодом, ні за назвою. {s_hint}")
        return None

    @staticmethod
    def _try(c_planIn, fn):
        try:
            return fn()
        except NotFoundError as e:
            c_planIn.l_errors.append(str(e))
            return None

    def _party(self, c_planIn, s_codeIn: str, b_supplierIn: bool):
        """Counterparty + its main contract. A customer without a contract gets one (real run) like orders.push does;
        a supplier without a contract is an error (no purchase contract is invented)."""
        s_role = "постачальника" if b_supplierIn else "контрагента"
        c_ref = self._try(c_planIn, lambda: self.c_connection.find_ref("Контрагенты", s_codeIn=s_codeIn, s_whatIn=s_role.capitalize()))
        if c_ref is None:
            return None, None
        c_planIn.d_resolved["counteragent"] = str(self.c_v8.String(c_ref))
        if c_ref.ОсновнойДоговорКонтрагента.IsEmpty():
            if b_supplierIn:
                c_planIn.l_errors.append(f"У постачальника '{s_codeIn}' немає основного договору.")
                return c_ref, None
            if c_planIn.b_dry_run:
                c_planIn.l_warnings.append("У контрагента немає договору: його буде створено автоматично.")
                return c_ref, None
            self.c_connection.customers.ensure_default_contract(c_ref)
            if c_ref.ОсновнойДоговорКонтрагента.IsEmpty():
                c_planIn.l_errors.append(f"Не вдалося створити договір для контрагента '{s_codeIn}'.")
                return c_ref, None
        return c_ref, c_ref.ОсновнойДоговорКонтрагента

    def _items(self, c_planIn, l_itemsIn: list, c_whRefIn, c_priceTypeIn, dt_in, b_priceRequiredIn: bool, b_discountOkIn: bool = True,
               b_pricesIn: bool = True, b_stockErrorIn: bool = False) -> list:
        """Validates and resolves items: {article|code, characteristic, quantity, price, discount}. Missing price is taken
        from the price type (ЦеныНоменклатуры, latest). Low stock is a warning, not an error.
        b_pricesIn=False: no prices at all (transfers); b_stockErrorIn=True: the quantities of all rows together may not exceed the warehouse stock (an error)."""
        l_out = []
        if not l_itemsIn:
            c_planIn.l_errors.append("Список позицій порожній.")
        for i, d in enumerate(l_itemsIn or [], 1):
            s_pos = f"Позиція {i}"
            s_art, s_code = str(d.get("article", "") or "").strip(), str(d.get("code", "") or "").strip()
            if not s_art and not s_code:
                c_planIn.l_errors.append(f"{s_pos}: не вказано артикул або код товару.")
                continue
            if s_code:
                c_nom = self._try(c_planIn, lambda: self.c_connection.find_ref("Номенклатура", s_codeIn=s_code, s_whatIn=f"{s_pos}: товар з кодом"))
            else:
                c_nom = self.c_connection.first_ref(
                    "SELECT TOP 1 Ссылка AS Ref FROM Справочник.Номенклатура WHERE Артикул = &A AND ЭтоГруппа = ЛОЖЬ AND ПометкаУдаления = ЛОЖЬ", {"A": s_art})
                if c_nom is None:
                    c_planIn.l_errors.append(f"{s_pos}: товар з артикулом '{s_art}' не знайдено.")
            if c_nom is None:
                continue
            try:
                n_qty = float(d.get("quantity", 0))
            except (TypeError, ValueError):
                n_qty = 0.0
            if n_qty <= 0:
                c_planIn.l_errors.append(f"{s_pos} ({s_art or s_code}): кількість має бути більше 0.")
            c_char = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()
            s_char = str(d.get("characteristic", "") or "").strip()
            if s_char:
                if "-" in s_char and len(s_char) == 36:
                    c_char = self._try(c_planIn, lambda: self.c_connection.find_by_uuid("ХарактеристикиНоменклатуры", s_char, "Характеристику")) or c_char
                else:
                    c_char = self.c_connection.orders.resolve_characteristic(c_nom, s_char)
                if c_char.IsEmpty():
                    c_planIn.l_errors.append(f"{s_pos} ({s_art or s_code}): характеристику '{s_char}' не знайдено.")
            n_disc, n_price = 0.0, 0.0
            if b_pricesIn:
                n_disc = float(d.get("discount", 0) or 0)
                if not 0 <= n_disc <= 100 or (n_disc and not b_discountOkIn):
                    c_planIn.l_errors.append(f"{s_pos}: знижка {n_disc}% неприпустима для цього документа.")
                n_price = d.get("price")
                if n_price is None and not b_priceRequiredIn and c_priceTypeIn is not None and not c_priceTypeIn.IsEmpty():
                    l_p = self.c_connection.query_rows(
                        "SELECT Цена AS Price FROM РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&D, ТипЦен = &T И Номенклатура = &N И ХарактеристикаНоменклатуры = &C)",
                        {"D": dt_in, "T": c_priceTypeIn, "N": c_nom, "C": c_char}, 1)
                    n_price = l_p[0]["Price"] if l_p else None
                if n_price is None:
                    c_planIn.l_errors.append(f"{s_pos} ({s_art or s_code}): ціну не вказано і не знайдено у виді цін; вкажіть price.")
                    continue
                if float(n_price) < 0:
                    c_planIn.l_errors.append(f"{s_pos} ({s_art or s_code}): ціна від'ємна ({n_price}).")
            if c_whRefIn is not None:
                l_stock = self.c_connection.query_rows(
                    "SELECT ЕСТЬNULL(СУММА(КоличествоОстаток), 0) AS Qty FROM РегистрНакопления.ТоварыНаСкладах.Остатки(, Склад = &W И Номенклатура = &N И ХарактеристикаНоменклатуры = &C)",
                    {"W": c_whRefIn, "N": c_nom, "C": c_char}, 1)
                n_have = (l_stock[0]["Qty"] if l_stock else 0) or 0
                if n_qty > n_have and not b_stockErrorIn:
                    c_planIn.l_warnings.append(f"{s_pos} ({s_art or s_code}): на складі {n_have}, потрібно {n_qty}.")
            else:
                n_have = None
            l_out.append({"nom": c_nom, "char": c_char, "qty": n_qty, "price": float(n_price), "disc": n_disc, "stock": n_have, "pos": s_pos,
                          "name": str(self.c_v8.String(c_nom)), "article": s_art or s_code, "characteristic": s_char})
        if b_stockErrorIn and c_whRefIn is not None:
            d_need = {}
            for r in l_out:
                k = (uuid_of(self.c_v8, r["nom"]), uuid_of(self.c_v8, r["char"]))
                d_need[k] = d_need.get(k, 0.0) + r["qty"]
            for r in l_out:
                k = (uuid_of(self.c_v8, r["nom"]), uuid_of(self.c_v8, r["char"]))
                if d_need.get(k) is not None and d_need[k] > (r["stock"] or 0) + 1e-9:
                    c_planIn.l_errors.append(f"{r['pos']} ({r['article']}{', ' + r['characteristic'] if r['characteristic'] else ''}): на складі-відправнику {r['stock'] or 0}, "
                                             f"потрібно {round(d_need[k], 6)}.")
                    d_need[k] = None            # one error per product/characteristic
        return l_out

    def _price_type(self, c_planIn, s_nameIn: str):
        """Price type by name (ТипыЦенНоменклатуры); an unknown name is an error (the list is in get_catalog('price_types'))."""
        c_ref = self.c_connection.first_ref("SELECT TOP 1 Ссылка AS Ref FROM Справочник.ТипыЦенНоменклатуры WHERE Наименование = &N", {"N": s_nameIn})
        if c_ref is None:
            c_planIn.l_errors.append(f"Тип цін '{s_nameIn}' не знайдено (див. get_catalog('price_types')).")
            return None
        c_planIn.d_fields["price_type"] = s_nameIn
        return c_ref

    @staticmethod
    def _set_first(c_docIn, l_attrsIn: tuple, c_valueIn) -> bool:
        """Sets the first attribute that this document type has (configurations differ); False when none exists."""
        for s_attr in l_attrsIn:
            try:
                setattr(c_docIn, s_attr, c_valueIn)
                return True
            except Exception:
                continue
        return False

    def _vat_percent(self, c_rateIn) -> float:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(self.c_v8.String(c_rateIn)))
        return float(m.group(1).replace(",", ".")) if m else 0.0

    def _fill_row_sums(self, c_docIn, c_rowIn, n_qtyIn: float, n_priceIn: float, n_discIn: float) -> float:
        """Sets Сумма/СуммаНДС of a row (VAT from the row rate; best effort, check on a base copy) and returns the row's contribution to the total."""
        n_sum = round(n_qtyIn * n_priceIn * (1 - n_discIn / 100), 2)
        c_rowIn.Сумма = n_sum
        try:
            if c_docIn.УчитыватьНДС:
                n_rate = self._vat_percent(c_rowIn.СтавкаНДС)
                n_vat = round(n_sum * n_rate / (100 + n_rate), 2) if c_docIn.СуммаВключаетНДС else round(n_sum * n_rate / 100, 2)
                c_rowIn.СуммаНДС = n_vat
                return n_sum if c_docIn.СуммаВключаетНДС else n_sum + n_vat
        except Exception as e:
            log_sys(f"VAT not calculated for a row: {e}", 1)
        return n_sum

    def _save(self, c_planIn, c_docIn, b_postIn: bool, s_whatIn: str) -> None:
        c_mode_write = self.c_v8.DocumentWriteMode.Write
        if b_postIn:
            try:
                c_docIn.Write(self.c_v8.DocumentWriteMode.Posting)
                c_planIn.b_posted = True
            except Exception as e:
                c_planIn.l_warnings.append(f"Документ збережено без проведення: {e}")
        if not c_planIn.b_posted:
            self.c_connection.com_write(c_docIn, s_whatIn, c_mode_write)
        c_planIn.s_number = str(c_docIn.Номер)
        c_planIn.s_uuid = uuid_of(self.c_v8, c_docIn.Ссылка)
        log_sys(f"{s_whatIn} №{c_planIn.s_number} created (posted={c_planIn.b_posted})")

    def _summary(self, c_planIn, l_itemsIn: list) -> None:
        c_planIn.d_fields["items"] = [{"article": r["article"], "name": r["name"], "characteristic": r["characteristic"],
                                       "quantity": r["qty"], "price": r["price"], "discount": r["disc"],
                                       "sum": round(r["qty"] * r["price"] * (1 - r["disc"] / 100), 2)} for r in l_itemsIn]
        c_planIn.d_fields["total"] = round(sum(i["sum"] for i in c_planIn.d_fields["items"]), 2)

    # ---- sales-like documents (realization / invoice) and receipt ------
    def _create_goods_document(self, s_docNameIn: str, s_whatIn: str, s_partyCodeIn: str, s_warehouseCodeIn: str, l_itemsIn: list,
                               b_dryRunIn: bool, b_postIn: bool, b_supplierIn: bool, dt_dateIn, d_headerIn: dict = None,
                               s_priceTypeIn: str = "") -> structures.WriteResult:
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult(f"create_{s_docNameIn}", b_dryRunIn)
        with self.c_connection.lock:
            self.c_connection.require_connection()
            dt_date = dt_dateIn or datetime.now(self.c_connection.tz_kiev).replace(tzinfo=None)
            if not hasattr(self.c_v8.Documents, s_docNameIn):
                raise OneCError(f"У конфігурації 1С немає документа '{s_docNameIn}' (перевірте describe_metadata('Документы')).")
            c_party, c_contract = self._party(c_plan, s_partyCodeIn, b_supplierIn)
            c_wh = self._warehouse(c_plan, s_warehouseCodeIn)
            c_org = self._org(c_plan)
            c_ptype = None
            if s_priceTypeIn and not b_supplierIn:
                c_ptype = self._price_type(c_plan, s_priceTypeIn)
            elif c_contract is not None and not b_supplierIn:
                c_ptype = c_contract.ТипЦен
            l_rows = self._items(c_plan, l_itemsIn, c_wh, c_ptype, dt_date, b_priceRequiredIn=b_supplierIn, b_discountOkIn=not b_supplierIn)
            c_plan.d_fields.update({"counteragent": s_partyCodeIn, "warehouse": s_warehouseCodeIn, "date": dt_date.isoformat(),
                                    "posted_requested": b_postIn, **(d_headerIn or {})})
            self._summary(c_plan, l_rows)
            if c_plan.l_errors or b_dryRunIn:
                return _fail(c_plan)
            c_doc = getattr(self.c_v8.Documents, s_docNameIn).CreateDocument()
            try:
                c_doc.Заполнить(None)  # let 1C fill defaults (operation kind, VAT flags, ...); explicit values below win
            except Exception as e:
                log_sys(f"{s_docNameIn}: default filling skipped: {e}", 1)
            c_doc.Дата = com_date(dt_date)
            c_doc.Организация, c_doc.Контрагент, c_doc.ДоговорКонтрагента = c_org, c_party, c_contract
            c_doc.ВалютаДокумента = self.c_connection.find_ref("Валюты", s_codeIn="980", s_whatIn="Валюту")
            c_doc.КурсВзаиморасчетов, c_doc.КратностьВзаиморасчетов = 1.0, 1
            c_doc.Комментарий = (d_headerIn or {}).get("comment") or "Створено через oneCInteraction"
            if (d_headerIn or {}).get("comment"):
                c_plan.d_fields["comment"] = d_headerIn["comment"]
            if b_supplierIn:
                if s_docNameIn == "ЗаказПоставщику":
                    self._set_first(c_doc, ("Склад", "СкладГруппа"), c_wh)
                else:
                    c_doc.СкладОрдер = c_wh
                if (d_headerIn or {}).get("incoming_number"):
                    self._set_first(c_doc, ("НомерВходящегоДокумента",), d_headerIn["incoming_number"])
            else:
                if s_docNameIn == "ЗаказПокупателя":
                    self._set_first(c_doc, ("СкладГруппа", "Склад"), c_wh)
                else:
                    c_doc.Склад = c_wh
                if c_ptype is not None and not c_ptype.IsEmpty():
                    c_doc.ТипЦен = c_ptype
            n_total = 0.0
            for r in l_rows:
                c_row = c_doc.Товары.Add()
                c_row.Номенклатура, c_row.ХарактеристикаНоменклатуры = r["nom"], r["char"]
                c_row.ЕдиницаИзмерения, c_row.Коэффициент = r["nom"].ЕдиницаХраненияОстатков, 1
                c_row.Количество, c_row.Цена = r["qty"], r["price"]
                c_row.СтавкаНДС = r["nom"].СтавкаНДС
                if s_docNameIn in ("РеализацияТоваровУслуг", "ПоступлениеТоваровУслуг"):
                    c_row.Склад = c_wh
                if not b_supplierIn:
                    c_row.ПроцентСкидкиНаценки = r["disc"]
                n_total += self._fill_row_sums(c_doc, c_row, r["qty"], r["price"], r["disc"])
            c_doc.СуммаДокумента = round(n_total, 2)
            self._save(c_plan, c_doc, b_postIn, s_whatIn)
        return c_plan

    # ---- transfer between warehouses -------------------------------------
    def create_transfer(self, s_fromWarehouseIn: str, s_toWarehouseIn: str, l_itemsIn: list, b_dryRunIn: bool = False,
                        s_commentIn: str = "", dt_dateIn=None) -> structures.WriteResult:
        """Unposted «Перемещение товаров»: sender warehouse, receiver warehouse, rows [{code|article, characteristic?, quantity}].
        The balance on the sender warehouse is checked (all rows of one product/characteristic together): not enough is an error.
        Post it afterwards with post_document. Metadata names are taken from the live base; defaults (operation kind, accounting flags)
        come from 1C itself (Заполнить)."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("create_transfer", b_dryRunIn)
        with self.c_connection.lock:
            self.c_connection.require_connection()
            dt_date = dt_dateIn or datetime.now(self.c_connection.tz_kiev).replace(tzinfo=None)
            if not hasattr(self.c_v8.Documents, "ПеремещениеТоваров"):
                raise OneCError("У конфігурації 1С немає документа 'ПеремещениеТоваров' (перевірте describe_metadata('Документы')).")
            c_from, c_to = self._warehouse(c_plan, s_fromWarehouseIn), self._warehouse(c_plan, s_toWarehouseIn)
            if c_from is not None and c_to is not None and uuid_of(self.c_v8, c_from) == uuid_of(self.c_v8, c_to):
                c_plan.l_errors.append("Склад-відправник і склад-отримувач однакові.")
            c_org = self._org(c_plan)
            l_rows = self._items(c_plan, l_itemsIn, c_from, None, dt_date, b_priceRequiredIn=False, b_pricesIn=False, b_stockErrorIn=True)
            c_plan.d_fields.update({"from_warehouse": s_fromWarehouseIn, "to_warehouse": s_toWarehouseIn, "date": dt_date.isoformat(), "comment": s_commentIn,
                                    "items": [{"article": r["article"], "name": r["name"], "characteristic": r["characteristic"], "quantity": r["qty"],
                                               "stock_on_sender": r["stock"]} for r in l_rows],
                                    "total_quantity": round(sum(r["qty"] for r in l_rows), 6), "posted": False})
            if c_plan.l_errors or b_dryRunIn:
                return _fail(c_plan)
            c_doc = self.c_v8.Documents.ПеремещениеТоваров.CreateDocument()
            try:
                c_doc.Заполнить(None)
            except Exception as e:
                log_sys(f"ПеремещениеТоваров: default filling skipped: {e}", 1)
            c_doc.Дата = com_date(dt_date)
            c_doc.Организация, c_doc.СкладОтправитель, c_doc.СкладПолучатель = c_org, c_from, c_to
            c_doc.Комментарий = s_commentIn or "Створено через oneCInteraction"
            for r in l_rows:
                c_row = c_doc.Товары.Add()
                c_row.Номенклатура, c_row.ХарактеристикаНоменклатуры = r["nom"], r["char"]
                c_row.ЕдиницаИзмерения, c_row.Коэффициент, c_row.Количество = r["nom"].ЕдиницаХраненияОстатков, 1, r["qty"]
            self._save(c_plan, c_doc, False, "документ «Перемещение товаров»")
        return c_plan

    def _price_rows_to_fill(self, c_objIn, b_fillIn: bool) -> int:
        """УстановкаЦенНоменклатуры: rows whose СпособРасчетаЦены is empty while the price type has one (1C refuses to post them).
        Emptiness is judged by the presentation in a query (a COM enumeration value has no reliable 'is empty' test). b_fillIn=True fills such
        rows with the price type's value (the price itself is never recalculated). Returns the number of such rows."""
        l_rows = self.c_connection.query_rows(
            "SELECT Т.НомерСтроки AS RowNo, ПРЕДСТАВЛЕНИЕССЫЛКИ(Т.СпособРасчетаЦены) AS RowWay, ПРЕДСТАВЛЕНИЕССЫЛКИ(Т.ТипЦен.СпособРасчетаЦены) AS TypeWay "
            "FROM Документ.УстановкаЦенНоменклатуры.Товары AS Т WHERE Т.Ссылка = &R ORDER BY Т.НомерСтроки", {"R": c_objIn.Ссылка}, 5000)
        l_todo = [int(r["RowNo"]) for r in l_rows if not str(r["RowWay"] or "").strip() and str(r["TypeWay"] or "").strip()]
        if b_fillIn:
            c_tab = c_objIn.Товары
            for n_no in l_todo:
                c_row = c_tab.Получить(n_no - 1)
                c_row.СпособРасчетаЦены = c_row.ТипЦен.СпособРасчетаЦены
        return len(l_todo)

    # ---- posting any document ----------------------------------------------
    def post_document(self, s_docTypeIn: str, s_numberOrUuidIn: str, b_dryRunIn: bool = False, s_dateIn: str = "") -> structures.WriteResult:
        """Posts an existing document of ANY type of the configuration (by number or UUID). A deletion-marked document is refused, a posted one is
        left as it is. The same number can exist in different years: s_dateIn ('YYYY-MM-DD', or just 'YYYY') picks the document by its date;
        without it an ambiguous number is an error that lists the candidates. 1C may refuse to post (closed period, not enough stock, ...): the error text says why and the document stays as it was."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("post_document", b_dryRunIn)
        s_name, s_id = str(s_docTypeIn or "").strip(), str(s_numberOrUuidIn or "").strip()
        if not re.fullmatch(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ0-9_]+", s_name) or not s_id:
            raise ValidationError("Потрібні тип документа (імʼя з конфігурації, наприклад ПеремещениеТоваров) і номер або UUID.")
        with self.c_connection.lock:
            self.c_connection.require_connection()
            if not hasattr(self.c_v8.Documents, s_name):
                raise NotFoundError(f"Типу документа '{s_name}' немає в конфігурації (describe_metadata('Документы')).")
            c_ref = self._ref_by_uuid(s_name, s_id) if "-" in s_id and len(s_id) in (32, 36) else None
            if c_ref is None:
                s_date = str(s_dateIn or "").strip()
                if s_date and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", s_date):
                    raise ValidationError("date: формат РРРР-ММ-ДД (або лише РРРР чи РРРР-ММ).")
                d_params = {"N": s_id}
                s_where = "Номер = &N"
                if s_date:
                    l_p = [int(x) for x in s_date.split("-")]
                    dt_from = datetime(l_p[0], l_p[1] if len(l_p) > 1 else 1, l_p[2] if len(l_p) > 2 else 1)
                    if len(l_p) == 3:
                        dt_to = dt_from + timedelta(days=1)
                    elif len(l_p) == 2:
                        dt_to = datetime(l_p[0] + (l_p[1] == 12), l_p[1] % 12 + 1, 1)
                    else:
                        dt_to = datetime(l_p[0] + 1, 1, 1)
                    d_params.update({"D1": com_date(dt_from), "D2": com_date(dt_to)})
                    s_where += " И Дата >= &D1 И Дата < &D2"
                l_hit = self.c_connection.query_rows(
                    f"SELECT TOP 6 Ссылка AS docRef, Дата AS DocDate FROM Документ.{s_name} WHERE {s_where} ORDER BY Дата DESC", d_params, 6)
                if not l_hit:
                    raise NotFoundError(f"Документ {s_name} '{s_id}'{' за ' + s_date if s_date else ''} не знайдено.")
                if len(l_hit) > 1:
                    s_list = "; ".join(f"{to_simple(self.c_v8, h['DocDate'])} (UUID {h['docRef']})" for h in l_hit)
                    raise ValidationError(f"Номер '{s_id}' є в кількох документів {s_name}: вкажіть date (РРРР-ММ-ДД) або UUID. Знайдено: {s_list}.")
                c_ref = self._ref_by_uuid(s_name, l_hit[0]["docRef"])
            c_obj = c_ref.GetObject()
            c_plan.s_uuid, c_plan.s_number = uuid_of(self.c_v8, c_ref), str(c_obj.Номер)
            c_plan.d_fields = {"type": s_name, "number": c_plan.s_number, "date": to_simple(self.c_v8, c_obj.Дата), "was_posted": bool(c_obj.Проведен),
                               "deletion_mark": bool(c_obj.ПометкаУдаления), "now_posted": True}
            if bool(c_obj.ПометкаУдаления):
                c_plan.l_errors.append("Документ позначено на видалення: його не проводять.")
                return _fail(c_plan)
            if bool(c_obj.Проведен):
                c_plan.l_warnings.append("Документ уже проведений, нічого не змінено.")
                c_plan.b_posted = True
                return c_plan
            if s_name == "УстановкаЦенНоменклатуры":
                n_fix = self._price_rows_to_fill(c_obj, not b_dryRunIn)
                if n_fix:
                    c_plan.d_fields["price_rows_without_method"] = n_fix
                    c_plan.l_warnings.append(f"У {n_fix} рядках не було способу розрахунку ціни: " + ("додано зі виду цін (ціни не змінено)." if not b_dryRunIn else "буде додано зі виду цін (ціни не зміняться)."))
            if not b_dryRunIn:
                self.c_connection.com_write(c_obj, f"документ {s_name} №{c_plan.s_number}", self.c_v8.DocumentWriteMode.Posting)
            c_plan.b_posted = True
        return c_plan

    def create_realization(self, s_customerCodeIn: str = "", s_warehouseCodeIn: str = "", l_itemsIn: list = None,
                           s_orderCodeIn: str = "", b_dryRunIn: bool = False, b_postIn: bool = False, dt_dateIn: datetime = None,
                           s_commentIn: str = "", s_priceTypeIn: str = "") -> structures.WriteResult:
        """Realization (РеализацияТоваровУслуг). With s_orderCodeIn it is created from that order (customer/warehouse/items come
        from the order); otherwise directly from l_itemsIn = [{article|code, characteristic, quantity, price?, discount?}].
        s_priceTypeIn (name, e.g. "Розничная") overrides the contract's price type; ignored with an order."""
        if s_orderCodeIn:
            self.c_connection.guard_write(b_dryRunIn)
            c_plan = structures.WriteResult("create_realization_from_order", b_dryRunIn, d_fields={"order": s_orderCodeIn})
            with self.c_connection.lock:
                self.c_connection.require_connection()
                if self.c_connection.orders.find_order_ref(s_orderCodeIn) is None:
                    c_plan.l_errors.append(f"Замовлення '{s_orderCodeIn}' не знайдено.")
                if c_plan.l_errors or b_dryRunIn:
                    return _fail(c_plan)
                d_res = self.c_connection.orders.create_or_post_realization(s_orderCodeIn, post_existing_draft=False, b_postIn=b_postIn)
            if not d_res.get("success"):
                raise OneCError(d_res.get("error", "Не вдалося створити реалізацію."))
            c_plan.s_number, c_plan.s_uuid, c_plan.b_posted = d_res["realization_number"], d_res["realization_uuid"], d_res["is_posted"]
            if d_res.get("already_existed"):
                c_plan.l_warnings.append("Реалізація для цього замовлення вже існувала, нову не створено.")
            if d_res.get("warning"):
                c_plan.l_warnings.append(d_res["warning"])
            return c_plan
        return self._create_goods_document("РеализацияТоваровУслуг", "Реалізацію", s_customerCodeIn, s_warehouseCodeIn, l_itemsIn,
                                           b_dryRunIn, b_postIn, False, dt_dateIn, {"comment": s_commentIn} if s_commentIn else None, s_priceTypeIn)

    def create_invoice(self, s_customerCodeIn: str, s_warehouseCodeIn: str, l_itemsIn: list, b_dryRunIn: bool = False,
                       b_postIn: bool = False, dt_dateIn: datetime = None, s_commentIn: str = "",
                       s_priceTypeIn: str = "") -> structures.WriteResult:
        """Invoice for payment (СчетНаОплатуПокупателю) without an order. Items and s_priceTypeIn as in create_realization."""
        return self._create_goods_document("СчетНаОплатуПокупателю", "Рахунок на оплату", s_customerCodeIn, s_warehouseCodeIn, l_itemsIn,
                                           b_dryRunIn, b_postIn, False, dt_dateIn, {"comment": s_commentIn} if s_commentIn else None, s_priceTypeIn)

    def create_customer_order(self, s_customerCodeIn: str, s_warehouseCodeIn: str, l_itemsIn: list, b_dryRunIn: bool = False,
                              b_postIn: bool = False, dt_dateIn: datetime = None, s_commentIn: str = "",
                              s_priceTypeIn: str = "") -> structures.WriteResult:
        """Customer order (ЗаказПокупателя), unposted by default. Items [{article|code, characteristic?, quantity, price?, discount?}]:
        a missing price comes from the price type (s_priceTypeIn by name, else the contract's). Products are looked up, never created;
        a customer without a contract gets one (real run). Unlike create_sales_order it needs no Order object and has a full dry run."""
        return self._create_goods_document("ЗаказПокупателя", "Замовлення покупця", s_customerCodeIn, s_warehouseCodeIn, l_itemsIn,
                                           b_dryRunIn, b_postIn, False, dt_dateIn, {"comment": s_commentIn} if s_commentIn else None, s_priceTypeIn)

    def create_receipt(self, s_supplierCodeIn: str, s_warehouseCodeIn: str, l_itemsIn: list, b_dryRunIn: bool = False,
                       b_postIn: bool = False, s_incomingNumberIn: str = "", dt_dateIn: datetime = None, s_commentIn: str = "") -> structures.WriteResult:
        """Goods receipt from a supplier (ПоступлениеТоваровУслуг). The purchase price is required in every item; no discounts.
        s_commentIn goes to the document comment (e.g. the supplier's invoice number)."""
        d_header = {k: v for k, v in (("incoming_number", s_incomingNumberIn), ("comment", s_commentIn)) if v}
        return self._create_goods_document("ПоступлениеТоваровУслуг", "Надходження", s_supplierCodeIn, s_warehouseCodeIn, l_itemsIn,
                                           b_dryRunIn, b_postIn, True, dt_dateIn, d_header)

    def create_supplier_order(self, s_supplierCodeIn: str, s_warehouseCodeIn: str, l_itemsIn: list, b_dryRunIn: bool = False,
                              b_postIn: bool = False, s_commentIn: str = "", s_incomingNumberIn: str = "",
                              dt_dateIn: datetime = None) -> structures.WriteResult:
        """Order to a supplier (ЗаказПоставщику), unposted by default. Items [{article|code, characteristic?, quantity, price}]:
        the purchase price is required, no discounts. s_commentIn goes to the document comment (e.g. the supplier's invoice
        number); s_warehouseCodeIn is a warehouse code or name. Existing products are looked up by article/code, never created."""
        d_header = {k: v for k, v in (("incoming_number", s_incomingNumberIn), ("comment", s_commentIn)) if v}
        return self._create_goods_document("ЗаказПоставщику", "Замовлення постачальнику", s_supplierCodeIn, s_warehouseCodeIn, l_itemsIn,
                                           b_dryRunIn, b_postIn, True, dt_dateIn, d_header)

    # ---- return ----------------------------------------------------------
    def create_return(self, s_realizationUuidIn: str, l_itemsIn: list = None, b_dryRunIn: bool = False, b_postIn: bool = False) -> structures.WriteResult:
        """Return from a customer (ВозвратТоваровОтПокупателя) based on a realization. l_itemsIn = [{article, characteristic?,
        quantity}] (quantity <= sold); empty list returns everything."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("create_return", b_dryRunIn, d_fields={"realization": s_realizationUuidIn})
        with self.c_connection.lock:
            self.c_connection.require_connection()
            c_real = self._ref_by_uuid("РеализацияТоваровУслуг", s_realizationUuidIn)
            if c_real is None:
                raise NotFoundError(f"Реалізацію з UUID '{s_realizationUuidIn}' не знайдено.")
            c_robj = c_real.GetObject()
            if not c_robj.Проведен:
                c_plan.l_errors.append("Реалізація не проведена: повернення можливе лише за проведеною реалізацією.")
            d_sold = {}
            for c_row in c_robj.Товары:
                k = (str(c_row.Номенклатура.Артикул), str(self.c_v8.String(c_row.ХарактеристикаНоменклатуры)))
                d_sold[k] = d_sold.get(k, 0.0) + float(c_row.Количество)
            d_want = {}
            for i, d in enumerate(l_itemsIn or [], 1):
                s_art, s_char = str(d.get("article", "")).strip(), str(d.get("characteristic", "") or "").strip()
                try:
                    n_qty = float(d.get("quantity", 0))
                except (TypeError, ValueError):
                    n_qty = 0.0
                if n_qty <= 0:
                    c_plan.l_errors.append(f"Позиція {i} ({s_art}): кількість має бути більше 0.")
                    continue
                l_keys = [k for k in d_sold if k[0] == s_art and (not s_char or k[1] == s_char)]
                if len(l_keys) != 1:
                    c_plan.l_errors.append(f"Позиція {i}: товар '{s_art}' {s_char} " + ("відсутній у реалізації." if not l_keys else "неоднозначний, вкажіть characteristic."))
                    continue
                if n_qty > d_sold[l_keys[0]]:
                    c_plan.l_errors.append(f"Позиція {i} ({s_art}): повертається {n_qty}, а продано {d_sold[l_keys[0]]}.")
                    continue
                d_want[l_keys[0]] = d_want.get(l_keys[0], 0.0) + n_qty
            if not l_itemsIn:
                d_want = dict(d_sold)
                c_plan.l_warnings.append("Позиції не вказано: повертається все з реалізації.")
            c_plan.d_fields["items"] = [{"article": k[0], "characteristic": k[1], "quantity": q} for k, q in d_want.items()]
            if c_plan.l_errors or b_dryRunIn:
                return _fail(c_plan)
            c_doc = self.c_v8.Documents.ВозвратТоваровОтПокупателя.CreateDocument()
            c_doc.Заполнить(c_real)
            c_doc.Дата = com_date(datetime.now(self.c_connection.tz_kiev).replace(tzinfo=None))
            if c_doc.Товары.Count() == 0:
                raise OneCError("Документ повернення не заповнився на основі реалізації.")
            n_total = 0.0
            for c_row in [r for r in c_doc.Товары]:
                k = (str(c_row.Номенклатура.Артикул), str(self.c_v8.String(c_row.ХарактеристикаНоменклатуры)))
                if k not in d_want:
                    c_doc.Товары.Delete(c_row)  # row of the unsaved return document, not data in the base
                    continue
                c_row.Количество = d_want[k]
                n_total += self._fill_row_sums(c_doc, c_row, d_want[k], float(c_row.Цена), float(c_row.ПроцентСкидкиНаценки or 0))
            c_doc.СуммаДокумента = round(n_total, 2)
            c_doc.Комментарий = "Створено через oneCInteraction"
            self._save(c_plan, c_doc, b_postIn, "Повернення від покупця")
        return c_plan

    # ---- sales order (wrapper over orders.push) ----------------------------
    def create_sales_order(self, c_orderIn: structures.Order, b_dryRunIn: bool = False, b_postIn: bool = False) -> structures.WriteResult:
        """Customer order via orders.push (unposted by default). Items use OrderItem.s_productCode (1C code).
        A customer without a code is created by push (real run); the dry run only warns about it."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("create_sales_order", b_dryRunIn)
        with self.c_connection.lock:
            self.c_connection.require_connection()
            if not self.c_connection.s_warehouse_code or not self.c_connection.s_organisation_code:
                c_plan.l_errors.append("Не задано код складу та/або організації (Connection.s_warehouse_code / s_organisation_code).")
            c_customer = c_orderIn.c_orderCustomer
            if c_customer is None:
                c_plan.l_errors.append("У замовленні не вказано контрагента.")
            elif c_customer.s_customerCode:
                self._try(c_plan, lambda: self.c_connection.find_ref("Контрагенты", s_codeIn=c_customer.s_customerCode, s_whatIn="Контрагента"))
            else:
                c_plan.l_warnings.append("Код контрагента не вказано: його буде створено.")
            if not c_orderIn.l_orderItemsList:
                c_plan.l_errors.append("Список позицій порожній.")
            for i, c_item in enumerate(c_orderIn.l_orderItemsList, 1):
                if not c_item.n_productCount or c_item.n_productCount <= 0:
                    c_plan.l_errors.append(f"Позиція {i} ({c_item.s_productCode}): кількість має бути більше 0.")
                self._try(c_plan, lambda: self.c_connection.find_ref("Номенклатура", s_codeIn=c_item.s_productCode, s_whatIn=f"Позиція {i}: товар з кодом"))
            c_plan.d_fields = {"items": [{"code": c.s_productCode, "quantity": c.n_productCount} for c in c_orderIn.l_orderItemsList],
                               "posted_requested": b_postIn}
            if c_plan.l_errors or b_dryRunIn:
                return _fail(c_plan)
            s_number = self.c_connection.orders.push(c_orderIn, b_postIn=b_postIn)
            if not s_number:
                raise OneCError("Замовлення не створено (деталі в логах бібліотеки).")
            c_plan.s_number, c_plan.s_uuid, c_plan.b_posted = str(s_number), c_orderIn.s_uuid, bool(b_postIn)
        return c_plan
