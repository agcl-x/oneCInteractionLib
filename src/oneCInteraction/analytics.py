"""Read-only analytics over the 1C database (sales, stock, prices, customers, documents, guarded free query).

Names of registers/fields come from 'Метадані_УТУ_2.3.md' and 'Реквізити_ключових_об'єктів.md'.
All selections are limited (n_limitIn, default cap 1000 rows) and use Query parameters, never string substitution of values.
"""
from datetime import date, datetime, timedelta

from ._com import clamp_limit, sanitize_select
from .errors import NotFoundError, ValidationError
from .log import log_sys

_GROUP_BY = ("product", "group", "day", "month", "counteragent")
_DOC_TYPES = {
    "ЗаказКлиента": "ЗаказПокупателя",  # alias from the task text; the real 1C name is ЗаказПокупателя
    "ЗаказПокупателя": "ЗаказПокупателя",
    "РеализацияТоваровУслуг": "РеализацияТоваровУслуг",
    "ПоступлениеТоваровУслуг": "ПоступлениеТоваровУслуг",
    "СчетНаОплатуПокупателю": "СчетНаОплатуПокупателю",
    "ВозвратТоваровОтПокупателя": "ВозвратТоваровОтПокупателя",
    "ЗаказПоставщику": "ЗаказПоставщику",
    "СчетНаОплатуПоставщика": "СчетНаОплатуПоставщика",
}


def _to_dt(c_valIn, b_endIn: bool = False) -> datetime:
    """date/datetime -> datetime; a bare date (or midnight end) becomes end of that day when b_endIn."""
    if isinstance(c_valIn, datetime):
        if b_endIn and c_valIn.hour == 0 and c_valIn.minute == 0 and c_valIn.second == 0:
            return c_valIn + timedelta(days=1, seconds=-1)
        return c_valIn
    if isinstance(c_valIn, date):
        return datetime(c_valIn.year, c_valIn.month, c_valIn.day) + (timedelta(days=1, seconds=-1) if b_endIn else timedelta())
    raise ValidationError(f"Очікується дата або datetime, отримано: {c_valIn!r}")


def _period(dt_fromIn, dt_toIn) -> dict:
    dt_from, dt_to = _to_dt(dt_fromIn), _to_dt(dt_toIn, True)
    if dt_from > dt_to:
        raise ValidationError("Початок періоду пізніше за його кінець.")
    return {"D1": dt_from, "D2": dt_to}


class AnalyticsManager:
    def __init__(self, c_connectionIn):
        self.c_connection = c_connectionIn

    # ---- helpers -----------------------------------------------------
    def _group_ref(self, s_codeIn: str):
        c_ref = self.c_connection.require_connection().Catalogs.Номенклатура.FindByCode(s_codeIn)
        if c_ref.IsEmpty():
            raise NotFoundError(f"Групу номенклатури з кодом '{s_codeIn}' не знайдено.")
        return c_ref

    def _require_product(self, s_articleIn: str) -> None:
        l_rows = self.c_connection.query_rows(
            "ВЫБРАТЬ ПЕРВЫЕ 1 Код КАК Code ИЗ Справочник.Номенклатура "
            "ГДЕ Артикул = &A И ЭтоГруппа = ЛОЖЬ И ПометкаУдаления = ЛОЖЬ", {"A": s_articleIn}, 1)
        if not l_rows:
            raise NotFoundError(f"Товар з артикулом '{s_articleIn}' не знайдено.")

    # ---- sales -------------------------------------------------------
    def _sales(self, dt_fromIn, dt_toIn, s_groupByIn: str, s_groupCodeIn: str, s_orderIn: str, n_limitIn: int) -> list:
        if s_groupByIn not in _GROUP_BY:
            raise ValidationError(f"Невідоме групування '{s_groupByIn}'. Допустимі: {', '.join(_GROUP_BY)}.")
        n_limit = clamp_limit(n_limitIn, 100)
        d_params = _period(dt_fromIn, dt_toIn)
        s_grp = ""
        if s_groupCodeIn:
            d_params["Grp"] = self._group_ref(s_groupCodeIn)
            s_grp = "И S.Номенклатура В ИЕРАРХИИ(&Grp)"
        # Physical register tables (not .Обороты) on purpose: they expose every field whatever its kind
        # (dimension/attribute); the supplied metadata does not say which is which.
        s_perField = {"day": "НАЧАЛОПЕРИОДА(S.Период, ДЕНЬ)", "month": "НАЧАЛОПЕРИОДА(S.Период, МЕСЯЦ)"}.get(s_groupByIn)
        s_perSel = f", {s_perField} КАК Per" if s_perField else ""
        s_perGrp = f", {s_perField}" if s_perField else ""
        s_key, s_code = {
            "product": ("S.Nom.Наименование", "S.Nom.Артикул"),
            "group": ('ЕСТЬNULL(S.Nom.Родитель.Наименование, "(без групи)")', 'ЕСТЬNULL(S.Nom.Родитель.Код, "")'),
            "counteragent": ("S.Cnt.Наименование", "S.Cnt.Код"),
            "day": ("S.Per", "S.Per"),
            "month": ("S.Per", "S.Per"),
        }[s_groupByIn]
        s_text = f"""
            ВЫБРАТЬ S.Номенклатура КАК Nom, S.Контрагент КАК Cnt, S.ДокументПродажи КАК Doc{s_perSel},
                СУММА(S.Количество) КАК Qty, СУММА(S.Стоимость) КАК Amount
            ПОМЕСТИТЬ Sales
            ИЗ РегистрНакопления.Продажи КАК S
            ГДЕ S.Период >= &D1 И S.Период <= &D2 И S.Активность = ИСТИНА {s_grp}
            СГРУППИРОВАТЬ ПО S.Номенклатура, S.Контрагент, S.ДокументПродажи{s_perGrp};
            ВЫБРАТЬ C.ДокументДвижения КАК Doc, C.Номенклатура КАК Nom, СУММА(C.Стоимость) КАК Cost
            ПОМЕСТИТЬ Cost
            ИЗ РегистрНакопления.ПродажиСебестоимость КАК C
            ГДЕ C.Период >= &D1 И C.Период <= &D2 И C.Активность = ИСТИНА
            СГРУППИРОВАТЬ ПО C.ДокументДвижения, C.Номенклатура;
            ВЫБРАТЬ ПЕРВЫЕ {n_limit}
                {s_key} КАК KeyName, {s_code} КАК KeyCode,
                СУММА(S.Qty) КАК Qty, СУММА(S.Amount) КАК Amount,
                СУММА(ЕСТЬNULL(C.Cost, 0)) КАК Cost,
                СУММА(S.Amount) - СУММА(ЕСТЬNULL(C.Cost, 0)) КАК Profit
            ИЗ Sales КАК S ЛЕВОЕ СОЕДИНЕНИЕ Cost КАК C ПО S.Doc = C.Doc И S.Nom = C.Nom
            СГРУППИРОВАТЬ ПО {s_key}, {s_code}
            УПОРЯДОЧИТЬ ПО {s_orderIn}
        """
        l_out = []
        for r in self.c_connection.query_rows(s_text, d_params, n_limit):
            s_k, s_c = r["KeyName"], r["KeyCode"]
            if s_groupByIn in ("day", "month") and s_k:
                s_k = s_c = s_k[:10 if s_groupByIn == "day" else 7]
            l_out.append({"key": s_k, "code": s_c, "quantity": r["Qty"], "amount": r["Amount"],
                          "cost": r["Cost"], "profit": r["Profit"]})
        return l_out

    def sales_report(self, dt_fromIn, dt_toIn, s_groupByIn: str = "product", s_groupCodeIn: str = "", n_limitIn: int = 100) -> list:
        """Sales grouped by product/group/day/month/counteragent: [{key, code, quantity, amount, cost, profit}].
        Cost comes from ПродажиСебестоимость joined to Продажи by sales document and product."""
        s_order = "KeyName" if s_groupByIn in ("day", "month") else "Amount УБЫВ"
        return self._sales(dt_fromIn, dt_toIn, s_groupByIn, s_groupCodeIn, s_order, n_limitIn)

    def top_products(self, dt_fromIn, dt_toIn, s_metricIn: str = "qty", n_limitIn: int = 20) -> list:
        """Best-selling products by 'qty', 'sum' or 'profit'."""
        s_order = {"qty": "Qty УБЫВ", "sum": "Amount УБЫВ", "profit": "Profit УБЫВ"}.get(s_metricIn)
        if not s_order:
            raise ValidationError(f"Невідома метрика '{s_metricIn}'. Допустимі: qty, sum, profit.")
        return self._sales(dt_fromIn, dt_toIn, "product", "", s_order, n_limitIn)

    # ---- stock -------------------------------------------------------
    def stock_report(self, s_warehouseCodeIn: str = "", b_onlyPositiveIn: bool = True, s_groupCodeIn: str = "", n_limitIn: int = 500) -> list:
        """Stock per product/characteristic/warehouse (ТоварыНаСкладах) with reserve (ТоварыВРезервеНаСкладах).
        Reserve is None when the reserve register cannot be read."""
        n_limit = clamp_limit(n_limitIn, 500)
        d_params, l_where = {}, []
        if s_warehouseCodeIn:
            d_params["W"] = s_warehouseCodeIn
            l_where.append("B.Склад.Код = &W")
        if s_groupCodeIn:
            d_params["Grp"] = self._group_ref(s_groupCodeIn)
            l_where.append("B.Номенклатура В ИЕРАРХИИ(&Grp)")
        if b_onlyPositiveIn:
            l_where.append("B.КоличествоОстаток > 0")
        s_where = ("ГДЕ " + " И ".join(l_where)) if l_where else ""
        l_rows = self.c_connection.query_rows(f"""
            ВЫБРАТЬ ПЕРВЫЕ {n_limit}
                B.Склад.Код КАК WhCode, B.Склад.Наименование КАК Warehouse,
                B.Номенклатура.Код КАК Code, B.Номенклатура.Артикул КАК Article, B.Номенклатура.Наименование КАК Name,
                B.ХарактеристикаНоменклатуры.Наименование КАК Characteristic, B.КоличествоОстаток КАК Qty
            ИЗ РегистрНакопления.ТоварыНаСкладах.Остатки(, ) КАК B
            {s_where}
            УПОРЯДОЧИТЬ ПО B.Номенклатура.Наименование""", d_params, n_limit)
        d_reserve = {}
        try:
            for r in self.c_connection.query_rows("""
                ВЫБРАТЬ R.Склад.Код КАК WhCode, R.Номенклатура.Код КАК Code,
                    R.ХарактеристикаНоменклатуры.Наименование КАК Characteristic, СУММА(R.КоличествоОстаток) КАК Qty
                ИЗ РегистрНакопления.ТоварыВРезервеНаСкладах.Остатки(, ) КАК R
                СГРУППИРОВАТЬ ПО R.Склад.Код, R.Номенклатура.Код, R.ХарактеристикаНоменклатуры.Наименование""", None, 10000):
                d_reserve[(r["WhCode"], r["Code"], r["Characteristic"])] = r["Qty"]
        except Exception as e:  # field names of this register are not in the supplied metadata files
            log_sys(f"stock_report: reserve register not read: {e}", 1)
            d_reserve = None
        l_out = []
        for r in l_rows:
            n_res = None if d_reserve is None else float(d_reserve.get((r["WhCode"], r["Code"], r["Characteristic"]), 0) or 0)
            l_out.append({"warehouse_code": r["WhCode"], "warehouse": r["Warehouse"], "code": r["Code"], "article": r["Article"],
                          "name": r["Name"], "characteristic": r["Characteristic"], "quantity": r["Qty"],
                          "reserve": n_res, "available": None if n_res is None else r["Qty"] - n_res})
        return l_out

    def slow_movers(self, n_daysIn: int = 90, n_limitIn: int = 100) -> list:
        """Products with positive stock and no sales during the last n_daysIn days."""
        if not isinstance(n_daysIn, int) or n_daysIn < 1:
            raise ValidationError("Кількість днів має бути цілим числом більше 0.")
        n_limit = clamp_limit(n_limitIn, 100)
        dt_to = datetime.now()
        return self.c_connection.query_rows(f"""
            ВЫБРАТЬ РАЗЛИЧНЫЕ S.Номенклатура КАК Nom ПОМЕСТИТЬ Sold
            ИЗ РегистрНакопления.Продажи.Обороты(&D1, &D2, , ) КАК S;
            ВЫБРАТЬ ПЕРВЫЕ {n_limit}
                B.Номенклатура.Код КАК code, B.Номенклатура.Артикул КАК article, B.Номенклатура.Наименование КАК name,
                СУММА(B.КоличествоОстаток) КАК quantity
            ИЗ РегистрНакопления.ТоварыНаСкладах.Остатки(, ) КАК B
                ЛЕВОЕ СОЕДИНЕНИЕ Sold КАК Sold ПО B.Номенклатура = Sold.Nom
            ГДЕ Sold.Nom ЕСТЬ NULL
            СГРУППИРОВАТЬ ПО B.Номенклатура.Код, B.Номенклатура.Артикул, B.Номенклатура.Наименование
            ИМЕЮЩИЕ СУММА(B.КоличествоОстаток) > 0
            УПОРЯДОЧИТЬ ПО quantity УБЫВ""", {"D1": dt_to - timedelta(days=n_daysIn), "D2": dt_to}, n_limit)

    # ---- prices ------------------------------------------------------
    def price_history(self, s_articleIn: str, s_priceTypeIn: str = "", n_limitIn: int = 500) -> list:
        """Price records from ЦеныНоменклатуры for an article, newest first."""
        self._require_product(s_articleIn)
        d_params = {"A": s_articleIn}
        s_type = ""
        if s_priceTypeIn:
            d_params["T"] = s_priceTypeIn
            s_type = "И P.ТипЦен.Наименование = &T"
        return self.c_connection.query_rows(f"""
            ВЫБРАТЬ P.Период КАК date, P.ТипЦен.Наименование КАК price_type, P.Цена КАК price,
                P.Валюта.Наименование КАК currency, P.ХарактеристикаНоменклатуры.Наименование КАК characteristic
            ИЗ РегистрСведений.ЦеныНоменклатуры КАК P
            ГДЕ P.Номенклатура.Артикул = &A {s_type}
            УПОРЯДОЧИТЬ ПО P.Период УБЫВ""", d_params, n_limitIn)

    # ---- customers / documents ---------------------------------------
    def customer_summary(self, s_customerCodeIn: str, dt_fromIn, dt_toIn) -> dict:
        """Turnover, average check, last purchase date and settlement balance of a counterparty.
        'balance' is the ВзаиморасчетыСКонтрагентами balance over all contracts (positive = counterparty owes us)."""
        c_ref = self.c_connection.require_connection().Catalogs.Контрагенты.FindByCode(s_customerCodeIn)
        if c_ref.IsEmpty():
            raise NotFoundError(f"Контрагента з кодом '{s_customerCodeIn}' не знайдено.")
        d_params = {**_period(dt_fromIn, dt_toIn), "C": c_ref}
        l_turn = self.c_connection.query_rows("""
            ВЫБРАТЬ ЕСТЬNULL(СУММА(S.Количество), 0) КАК Qty, ЕСТЬNULL(СУММА(S.Стоимость), 0) КАК Amount,
                КОЛИЧЕСТВО(РАЗЛИЧНЫЕ S.ДокументПродажи) КАК Docs
            ИЗ РегистрНакопления.Продажи КАК S
            ГДЕ S.Контрагент = &C И S.Период >= &D1 И S.Период <= &D2 И S.Активность = ИСТИНА""", d_params, 1)
        l_last = self.c_connection.query_rows(
            "ВЫБРАТЬ ПЕРВЫЕ 1 Дата КАК D ИЗ Документ.РеализацияТоваровУслуг ГДЕ Контрагент = &C И Проведен = ИСТИНА УПОРЯДОЧИТЬ ПО Дата УБЫВ",
            {"C": c_ref}, 1)
        l_bal = self.c_connection.query_rows(
            "ВЫБРАТЬ ЕСТЬNULL(СУММА(B.СуммаВзаиморасчетовОстаток), 0) КАК Bal ИЗ РегистрНакопления.ВзаиморасчетыСКонтрагентами.Остатки(, ДоговорКонтрагента.Владелец = &C) КАК B",
            {"C": c_ref}, 1)
        t = l_turn[0] if l_turn else {"Qty": 0, "Amount": 0, "Docs": 0}
        return {"customer_code": s_customerCodeIn, "quantity": t["Qty"], "amount": t["Amount"], "documents": t["Docs"],
                "average_check": (t["Amount"] / t["Docs"]) if t["Docs"] else 0.0,
                "last_purchase": l_last[0]["D"] if l_last else None, "balance": l_bal[0]["Bal"] if l_bal else 0.0}

    def documents_list(self, s_docTypeIn: str, dt_fromIn, dt_toIn, s_statusIn: str = "", n_limitIn: int = 100) -> list:
        """Document register: [{uuid, number, date, counteragent, amount, posted}].
        s_statusIn: '' (all), 'posted', 'unposted'. s_docTypeIn: ЗаказПокупателя (alias ЗаказКлиента), РеализацияТоваровУслуг,
        ПоступлениеТоваровУслуг, СчетНаОплатуПокупателю, ВозвратТоваровОтПокупателя, ЗаказПоставщику, СчетНаОплатуПоставщика."""
        s_doc = _DOC_TYPES.get(s_docTypeIn)
        if not s_doc:
            raise ValidationError(f"Невідомий тип документа '{s_docTypeIn}'. Допустимі: {', '.join(_DOC_TYPES)}.")
        if s_statusIn not in ("", "posted", "unposted"):
            raise ValidationError("Статус має бути '', 'posted' або 'unposted'.")
        s_status = {"posted": "И D.Проведен = ИСТИНА", "unposted": "И D.Проведен = ЛОЖЬ", "": ""}[s_statusIn]
        n_limit = clamp_limit(n_limitIn, 100)
        l_rows = self.c_connection.query_rows(f"""
            ВЫБРАТЬ ПЕРВЫЕ {n_limit} D.Ссылка КАК uuidRef, D.Номер КАК number, D.Дата КАК date,
                D.Контрагент.Наименование КАК counteragent, D.СуммаДокумента КАК amount, D.Проведен КАК posted
            ИЗ Документ.{s_doc} КАК D
            ГДЕ D.Дата >= &D1 И D.Дата <= &D2 И D.ПометкаУдаления = ЛОЖЬ {s_status}
            УПОРЯДОЧИТЬ ПО D.Дата УБЫВ""", _period(dt_fromIn, dt_toIn), n_limit)
        return [{"uuid": r.pop("uuidRef"), **r} for r in l_rows]

    # ---- guarded free query -----------------------------------------
    def run_query(self, s_queryIn: str, d_paramsIn: dict = None, n_limitIn: int = 500) -> list:
        """Runs a single SELECT (ВЫБРАТЬ) only; no temp tables/writes/multiple statements. Rows are capped by n_limitIn
        both in the query text and while reading. Pass values via d_paramsIn (&Name placeholders)."""
        n_limit = clamp_limit(n_limitIn, 500)
        return self.c_connection.query_rows(sanitize_select(s_queryIn, n_limit), d_paramsIn, n_limit)
