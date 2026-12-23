"""COM side of move_stock_to_variety: the document that turns a variety of one card into a variety of another one.

In this base it is КомплектацияНоменклатуры with ВидОперации = «разукомплектация»: the header holds the source (product, variety, qty, unit,
warehouse), the tabular section «Комплектующие» holds one row, the target. Organisation, accounting flags and the responsible person are copied from
the latest posted document of the same operation. Not verified on a real base with writes: see the tool's docs."""
from datetime import datetime

from ._com import com_date, uuid_of
from .errors import NotFoundError, OneCError

_COPY_FROM_LAST = ("Организация", "Подразделение", "ОтражатьВУправленческомУчете", "ОтражатьВБухгалтерскомУчете", "ОтражатьВНалоговомУчете", "Ответственный")


class StockMoveGatewayMixin:
    def _warehouse(self, s_uuidIn: str):
        return self.c_v8.Catalogs.Склады.GetRef(self.c_v8.NewObject("UUID", s_uuidIn))

    # ---- read only ------------------------------------------------------------
    def stock_unit(self, s_productUuidIn: str) -> dict:
        """Unit stock is kept in: {'uuid','name','coef','class'} (ЕдиницаХраненияОстатков of the card)."""
        l_r = self._q("SELECT Н.ЕдиницаХраненияОстатков AS uRef, Н.ЕдиницаХраненияОстатков.Наименование AS Name, Н.ЕдиницаХраненияОстатков.Коэффициент AS Coef, "
                      "Н.ЕдиницаХраненияОстатков.ЕдиницаПоКлассификатору AS clsRef FROM Справочник.Номенклатура AS Н WHERE Н.Ссылка = &P",
                      {"P": self.ref("nomenclature", s_productUuidIn)}, 1)
        if not l_r or not l_r[0].get("uRef"):
            raise NotFoundError("У картки не заповнена одиниця зберігання залишків.")
        r = l_r[0]
        return {"uuid": r["uRef"], "name": str(r.get("Name", "") or ""), "coef": r.get("Coef"), "class": r.get("clsRef") or ""}

    def blocking(self, s_productUuidIn: str, s_varietyUuidIn: str, s_warehouseUuidIn: str = "") -> dict:
        """What stands in the way of moving stock of a variety ('' = no variety): {'reserve': qty, 'orders': {register: qty}, 'unchecked': [register, ...]}."""
        c_empty = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()
        d_par = {"P": self.ref("nomenclature", s_productUuidIn), "C": self.ref("variety", s_varietyUuidIn) if s_varietyUuidIn else c_empty}
        s_where = "Номенклатура = &P AND ХарактеристикаНоменклатуры = &C"
        d_out = {"reserve": 0.0, "orders": {}, "unchecked": []}
        for s_reg, s_w, d_p, s_key in (("ТоварыВРезервеНаСкладах", s_where + (" AND Склад = &W" if s_warehouseUuidIn else ""),
                                        {**d_par, **({"W": self._warehouse(s_warehouseUuidIn)} if s_warehouseUuidIn else {})}, "reserve"),
                                       ("ЗаказыПокупателей", s_where, d_par, "orders"), ("ЗаказыПоставщикам", s_where, d_par, "orders")):
            try:
                l_r = self._q(f"SELECT SUM(О.КоличествоОстаток) AS Qty FROM РегистрНакопления.{s_reg}.Остатки(, {s_w}) AS О", d_p, 1)
            except OneCError:
                d_out["unchecked"].append(s_reg)
                continue
            n = float(l_r[0]["Qty"] or 0) if l_r else 0.0
            if abs(n) > 1e-9:
                if s_key == "reserve":
                    d_out["reserve"] = n
                else:
                    d_out["orders"][s_reg] = n
        return d_out

    # ---- enum values by their presentation ---------------------------------------
    def _attr_md(self, c_collIn, s_nameIn: str):
        for i in range(c_collIn.Количество()):
            c = c_collIn.Получить(i)
            if str(c.Имя) == s_nameIn:
                return c
        raise OneCError(f"Реквізит '{s_nameIn}' не знайдено в метаданих.")

    def _enum_by_synonym(self, c_attrMdIn, s_synonymIn: str):
        """Value of the enumeration that is the type of the attribute, found by its synonym (case ignored)."""
        try:
            c_enum_md = self.c_v8.Метаданные.НайтиПоТипу(c_attrMdIn.Тип.Типы().Получить(0))
            c_enum = getattr(self.c_v8.Перечисления, str(c_enum_md.Имя))
            s_want = s_synonymIn.strip().lower()
            for i in range(c_enum_md.ЗначенияПеречисления.Количество()):
                c_v = c_enum_md.ЗначенияПеречисления.Получить(i)
                if str(c_v.Синоним).strip().lower() == s_want or str(c_v.Имя).lower() == s_want:
                    return getattr(c_enum, str(c_v.Имя))
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Не вдалося знайти значення перерахування '{s_synonymIn}': {e}") from e
        raise OneCError(f"У перерахуванні типу реквізиту '{c_attrMdIn.Имя}' немає значення '{s_synonymIn}'.")

    # ---- writing ------------------------------------------------------------------
    def create_decomposition(self, d_cfgIn: dict, d_inIn: dict) -> dict:
        """Creates and posts one document 'source variety -> target variety'. d_inIn: {'source': {'product','variety','unit','coef'}, 'target': {...},
        'qty', 'warehouse_uuid', 'comment'} (product/variety/unit are UUIDs, variety '' = none). Returns {'uuid','number','document'}."""
        s_doc, s_tab = d_cfgIn["document"], d_cfgIn.get("table", "Комплектующие")
        c_md = getattr(self.c_v8.Метаданные.Документы, s_doc)
        c_tab_md = next((c_md.ТабличныеЧасти.Получить(i) for i in range(c_md.ТабличныеЧасти.Количество()) if str(c_md.ТабличныеЧасти.Получить(i).Имя) == s_tab), None)
        if c_tab_md is None:
            raise OneCError(f"У документі '{s_doc}' немає табличної частини '{s_tab}'.")
        c_kind = self._enum_by_synonym(self._attr_md(c_md.Реквизиты, "ВидОперации"), d_cfgIn.get("operation", "разукомплектация"))
        c_doc_mgr = getattr(self.c_v8.Documents, s_doc)
        c_doc = c_doc_mgr.CreateDocument()
        c_doc.Дата = com_date(datetime.now(self.conn.tz_kiev).replace(tzinfo=None))
        c_doc.ВидОперации = c_kind
        # requisites as in the latest posted document of the same operation
        l_last = self._q(f"SELECT TOP 1 Ссылка AS docRef FROM Документ.{s_doc} WHERE Проведен = ИСТИНА AND ПометкаУдаления = ЛОЖЬ AND ВидОперации = &K ORDER BY Дата DESC",
                         {"K": c_kind}, 1)
        if l_last:
            c_last = c_doc_mgr.GetRef(self.c_v8.NewObject("UUID", l_last[0]["docRef"])).GetObject()
            for s_f in d_cfgIn.get("copy_from_last", _COPY_FROM_LAST):
                try:
                    setattr(c_doc, s_f, getattr(c_last, s_f))
                except Exception:
                    pass        # a requisite that this base does not have
        d_s, d_t = d_inIn["source"], d_inIn["target"]
        c_empty_char = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()
        c_unit_mgr = self.c_v8.Catalogs.ЕдиницыИзмерения
        c_issue = self._enum_by_synonym(self._attr_md(c_md.Реквизиты, "СпособСписанияОстаткаТоваров"), d_cfgIn.get("issue_method", "Со склада"))
        c_doc.Склад = self._warehouse(d_inIn["warehouse_uuid"])
        c_doc.Комментарий = d_inIn.get("comment", "")
        c_doc.Номенклатура = self.ref("nomenclature", d_s["product"])
        c_doc.ХарактеристикаНоменклатуры = self.ref("variety", d_s["variety"]) if d_s["variety"] else c_empty_char
        c_doc.Количество = d_inIn["qty"]
        c_doc.ЕдиницаИзмерения = c_unit_mgr.GetRef(self.c_v8.NewObject("UUID", d_s["unit"]))
        c_doc.Коэффициент = d_s["coef"]
        try:
            c_doc.СпособСписанияОстаткаТоваров = c_issue
        except Exception:
            pass
        c_row = getattr(c_doc, s_tab).Add()
        c_row.Номенклатура = self.ref("nomenclature", d_t["product"])
        c_row.ХарактеристикаНоменклатуры = self.ref("variety", d_t["variety"]) if d_t["variety"] else c_empty_char
        c_row.Количество = d_inIn["qty"]
        c_row.ЕдиницаИзмерения = c_unit_mgr.GetRef(self.c_v8.NewObject("UUID", d_t["unit"]))
        c_row.Коэффициент = d_t["coef"]
        c_row.ДоляСтоимости = 1
        try:
            c_row.СпособСписанияОстаткаТоваров = c_issue
        except Exception:
            pass
        self.conn.com_write(c_doc, f"документ '{s_doc}'", self.c_v8.DocumentWriteMode.Posting)
        return {"uuid": uuid_of(self.c_v8, c_doc.Ссылка), "number": str(c_doc.Номер), "document": s_doc}
