"""COM side of replace_product_in_documents: finding the rows of a card in documents, editing and re-posting them, units, transactions.

Which documents have a 'Товары'-like table with a product column is probed from the live base (a failed query just drops that document from the list
and is reported), nothing is assumed to exist. Nothing here is verified on a real base with posted documents: see the tool's docs."""
from ._com import uuid_of
from .errors import NotFoundError, OneCError

# candidate documents of УТ 10.3 and the tabular section holding the goods; (document, table)
_DOC_CANDIDATES = [(d, "Товары") for d in (
    "ЗаказПоставщику", "ПоступлениеТоваровУслуг", "ЗаказПокупателя", "РеализацияТоваровУслуг", "ВозвратТоваровОтПокупателя", "ВозвратТоваровПоставщику",
    "ОприходованиеТоваров", "СписаниеТоваров", "ПеремещениеТоваров", "СчетНаОплатуПокупателю", "СчетНаОплатуПоставщика", "ВнутреннийЗаказ",
    "ПередачаТоваров", "ВозвратТоваровМеждуОрганизациями", "ИнвентаризацияТоваровНаСкладах", "ПересортицаТоваров", "ОтчетКомиссионера",
    "ОтчетКомитенту", "ВводОстатков", "ЗаказНаПроизводство")]
# documents that only SET prices: shown in the report, never edited
READONLY_DOCS = {"УстановкаЦенНоменклатуры"}
_OPTIONAL = ("ХарактеристикаНоменклатуры", "ЕдиницаИзмерения", "Коэффициент", "Количество", "Сумма")


class DocGatewayMixin:
    _sections = None

    # ---- discovery -----------------------------------------------------------
    def doc_sections(self) -> list:
        """[{'doc','table','fields': {optional fields present}}] for documents of this base that carry a product column; probed once."""
        if self._sections is not None:
            return self._sections
        l_out, l_missing = [], []
        for s_doc, s_tab in _DOC_CANDIDATES + [(d, "Товары") for d in sorted(READONLY_DOCS)]:
            s_from = f"Документ.{s_doc}.{s_tab} AS Т"
            try:
                self._q(f"SELECT TOP 1 Т.Ссылка AS r, Т.НомерСтроки AS n, Т.Номенклатура AS p FROM {s_from}", {}, 1)
            except OneCError:
                l_missing.append(s_doc)
                continue
            l_f = []
            for s_f in _OPTIONAL:
                try:
                    self._q(f"SELECT TOP 1 Т.{s_f} AS f FROM {s_from}", {}, 1)
                    l_f.append(s_f)
                except OneCError:
                    pass
            l_out.append({"doc": s_doc, "table": s_tab, "fields": l_f, "readonly": s_doc in READONLY_DOCS})
        self._sections, self._missing_docs = l_out, l_missing
        return l_out

    def document_rows(self, s_productUuidIn: str) -> list:
        """Documents with rows of the card: [{'doc','table','uuid','number','date','posted','deleted','readonly','lines':[{'line','variety_uuid','variety_name',
        'unit_uuid','unit_name','unit_coef','unit_class','qty','sum'}]}], oldest first."""
        c_p = self.ref("nomenclature", s_productUuidIn)
        d_docs = {}
        for d_s in self.doc_sections():
            f = d_s["fields"]
            l_sel = ["Т.Ссылка AS docRef", "Т.Ссылка.Номер AS Num", "Т.Ссылка.Дата AS Dt", "Т.Ссылка.Проведен AS Posted", "Т.Ссылка.ПометкаУдаления AS Del", "Т.НомерСтроки AS Line"]
            if "ХарактеристикаНоменклатуры" in f:
                l_sel += ["Т.ХарактеристикаНоменклатуры AS varRef", "Т.ХарактеристикаНоменклатуры.Наименование AS VarName"]
            if "ЕдиницаИзмерения" in f:
                l_sel += ["Т.ЕдиницаИзмерения AS unitRef", "Т.ЕдиницаИзмерения.Наименование AS UnitName", "Т.ЕдиницаИзмерения.Коэффициент AS UnitCoef",
                          "Т.ЕдиницаИзмерения.ЕдиницаПоКлассификатору AS classRef"]
            for s_f, s_a in (("Количество", "Qty"), ("Сумма", "Sum")):
                if s_f in f:
                    l_sel.append(f"Т.{s_f} AS {s_a}")
            for r in self._q(f"SELECT {', '.join(l_sel)} FROM Документ.{d_s['doc']}.{d_s['table']} AS Т WHERE Т.Номенклатура = &P ORDER BY Т.Ссылка.Дата, Т.Ссылка, Т.НомерСтроки",
                             {"P": c_p}, 100000):
                d = d_docs.setdefault((d_s["doc"], r["docRef"]), {"doc": d_s["doc"], "table": d_s["table"], "uuid": r["docRef"], "number": str(r.get("Num", "")).strip(),
                                                                  "date": r.get("Dt"), "posted": bool(r.get("Posted")), "deleted": bool(r.get("Del")),
                                                                  "readonly": d_s["readonly"], "lines": []})
                d["lines"].append({"line": int(r["Line"]), "variety_uuid": r.get("varRef") or "", "variety_name": str(r.get("VarName", "") or ""),
                                   "unit_uuid": r.get("unitRef") or "", "unit_name": str(r.get("UnitName", "") or ""), "unit_coef": r.get("UnitCoef"),
                                   "unit_class": r.get("classRef") or "", "qty": r.get("Qty"), "sum": r.get("Sum")})
        return sorted(d_docs.values(), key=lambda d: (str(d["date"]), d["doc"], d["number"]))

    def units_of(self, s_productUuidIn: str) -> list:
        """Units of the card: [{'uuid','name','coef','class'}] (Справочник.ЕдиницыИзмерения owned by it)."""
        return [{"uuid": r["uRef"], "name": str(r.get("Name", "") or ""), "coef": r.get("Coef"), "class": r.get("clsRef") or ""} for r in self._q(
            "SELECT Е.Ссылка AS uRef, Е.Наименование AS Name, Е.Коэффициент AS Coef, Е.ЕдиницаПоКлассификатору AS clsRef FROM Справочник.ЕдиницыИзмерения AS Е "
            "WHERE Е.Владелец = &P AND Е.ПометкаУдаления = ЛОЖЬ", {"P": self.ref("nomenclature", s_productUuidIn)})]

    def stock_balances(self, l_productUuidsIn: list) -> list:
        """[{'product_uuid','warehouse_uuid','warehouse','variety_uuid','qty'}] balances of the cards."""
        l_out = []
        for u in l_productUuidsIn:
            l_out += [{"product_uuid": u, **r} for r in self.stock_of("nomenclature", u)]
        return l_out

    def settlements_total(self):
        """Sum of the mutual-settlement balances (debts) or None when the register cannot be read: used to show that debts did not move."""
        for s_reg, s_res in (("ВзаиморасчетыСКонтрагентами", "СуммаВзаиморасчетовОстаток"), ("РасчетыСПоставщиками", "СуммаОстаток")):
            try:
                r = self._q(f"SELECT SUM(О.{s_res}) AS S FROM РегистрНакопления.{s_reg}.Остатки AS О", {}, 1)
                return round(float(r[0]["S"] or 0), 4) if r else 0.0
            except OneCError:
                continue
        return None

    # ---- transactions ----------------------------------------------------------
    def _tx(self, s_enIn: str, s_ruIn: str) -> None:
        c = self.c_v8
        try:
            f = getattr(c, s_enIn, None) or getattr(c, s_ruIn)
            f()
        except AttributeError as e:
            raise OneCError(f"Транзакції через COM недоступні ({s_enIn}): пару документів без транзакції не змінюю.") from e

    def tx_begin(self) -> None:
        self._tx("BeginTransaction", "НачатьТранзакцию")

    def tx_commit(self) -> None:
        self._tx("CommitTransaction", "ЗафиксироватьТранзакцию")

    def tx_rollback(self) -> None:
        self._tx("RollbackTransaction", "ОтменитьТранзакцию")

    # ---- editing -----------------------------------------------------------------
    def _doc_ref(self, s_docIn: str, s_uuidIn: str):
        return getattr(self.c_v8.Documents, s_docIn).GetRef(self.c_v8.NewObject("UUID", s_uuidIn))

    def edit_document(self, s_docIn: str, s_uuidIn: str, s_tableIn: str, l_editsIn: list, b_postedIn: bool) -> None:
        """Applies [{'line','product','variety','unit'}] (uuids; None = leave, '' = empty) to the rows of a document and writes it: a posted document is
        posted again (the date and number are not touched), an unposted one is only written."""
        c_obj = self._doc_ref(s_docIn, s_uuidIn).GetObject()
        if c_obj is None:
            raise NotFoundError(f"Документ '{s_docIn}' {s_uuidIn} не знайдено.")
        c_tab = getattr(c_obj, s_tableIn)
        for e in l_editsIn:
            c_row = c_tab.Get(int(e["line"]) - 1)
            if e.get("product"):
                c_row.Номенклатура = self.ref("nomenclature", e["product"])
            if e.get("variety") is not None:
                c_row.ХарактеристикаНоменклатуры = self.ref("variety", e["variety"]) if e["variety"] else self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()
            if e.get("unit") is not None:
                c_row.ЕдиницаИзмерения = self.c_v8.Catalogs.ЕдиницыИзмерения.GetRef(self.c_v8.NewObject("UUID", e["unit"])) if e["unit"] else \
                    self.c_v8.Catalogs.ЕдиницыИзмерения.EmptyRef()
        c_mode = self.c_v8.DocumentWriteMode.Posting if b_postedIn else self.c_v8.DocumentWriteMode.Write
        self.conn.com_write(c_obj, f"документ '{s_docIn}' №{c_obj.Номер}", c_mode)

    def document_lines_state(self, s_docIn: str, s_uuidIn: str, s_tableIn: str, l_linesIn: list) -> list:
        """[{'line','product_uuid','variety_uuid','unit_uuid'}] as the rows hold now (for the undo check)."""
        c_tab = getattr(self._doc_ref(s_docIn, s_uuidIn).GetObject(), s_tableIn)
        l_out = []
        for n in l_linesIn:
            c_row = c_tab.Get(int(n) - 1)
            d = {"line": int(n), "product_uuid": uuid_of(self.c_v8, c_row.Номенклатура)}
            try:
                d["variety_uuid"] = uuid_of(self.c_v8, c_row.ХарактеристикаНоменклатуры) if not c_row.ХарактеристикаНоменклатуры.IsEmpty() else ""
            except Exception:  # noqa: BLE001
                d["variety_uuid"] = ""
            try:
                d["unit_uuid"] = uuid_of(self.c_v8, c_row.ЕдиницаИзмерения) if not c_row.ЕдиницаИзмерения.IsEmpty() else ""
            except Exception:  # noqa: BLE001
                d["unit_uuid"] = ""
            l_out.append(d)
        return l_out
