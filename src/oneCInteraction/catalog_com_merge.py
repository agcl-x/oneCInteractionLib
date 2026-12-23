"""COM side of part 2 (duplicates): stock, references, prices/barcodes, attachments, correction documents.

Names of documents and their fields that are NOT in the metadata dump (КорректировкаСерийИХарактеристикТоваров, the document that moves
stock between cards) are read from the live metadata and compared with `Connection.catalog_documents` before anything is written."""
from ._com import uuid_of
from .errors import NotFoundError, OneCError, ValidationError

# registers holding the product/characteristic: name -> (owner field, characteristic field, key fields kept when moving)
_REGS = {
    "prices": ("РегистрСведений", "ЦеныНоменклатуры", "Номенклатура", "ХарактеристикаНоменклатуры", ["Период", "ТипЦен"]),
    "barcodes": ("РегистрСведений", "Штрихкоды", "Владелец", "ХарактеристикаНоменклатуры", ["Штрихкод"]),
}
# tables searched by find_references: (kind, object, table, product field, characteristic field)
_DOC_TABLES = [("Документ", n, "Товары", "Номенклатура", "ХарактеристикаНоменклатуры") for n in (
    "ЗаказПокупателя", "РеализацияТоваровУслуг", "СчетНаОплатуПокупателю", "ВозвратТоваровОтПокупателя", "ПоступлениеТоваровУслуг",
    "УстановкаЦенНоменклатуры", "ЗаказПоставщику", "СчетНаОплатуПоставщика")]
_ACC_REGS = ["ТоварыНаСкладах", "Продажи", "ПродажиСебестоимость", "Закупки", "ЗаказыПокупателей", "ЗаказыПоставщикам"]


class MergeGatewayMixin:
    def _owner_char_params(self, s_kindIn: str, s_uuidIn: str):
        """(where text on fields Номенклатура/Характеристика, params) for a card (all its varieties) or one variety."""
        if s_kindIn == "variety":
            d = self.nodes_by_uuid("variety", [s_uuidIn]).get(s_uuidIn)
            if d is None:
                raise NotFoundError(f"Варіацію '{s_uuidIn}' не знайдено.")
            return "Номенклатура = &P AND ХарактеристикаНоменклатуры = &C", {"P": self.ref("nomenclature", d["owner_uuid"]), "C": self.ref("variety", s_uuidIn)}
        return "Номенклатура = &P", {"P": self.ref("nomenclature", s_uuidIn)}

    # ---- stock and references (read only) ---------------------------------
    def stock_of(self, s_kindIn: str, s_uuidIn: str) -> list:
        """[{warehouse_uuid, warehouse, variety_uuid, qty}] of non-zero balances (ТоварыНаСкладах) of a card or a variety."""
        s_where, d_par = self._owner_char_params(s_kindIn, s_uuidIn)
        return [{"warehouse_uuid": r["whRef"], "warehouse": r["Wh"], "variety_uuid": r["charRef"], "qty": float(r["Qty"])} for r in self._q(
            f"SELECT О.Склад AS whRef, О.Склад.Наименование AS Wh, О.ХарактеристикаНоменклатуры AS charRef, О.КоличествоОстаток AS Qty "
            f"FROM РегистрНакопления.ТоварыНаСкладах.Остатки(, {s_where}) AS О WHERE О.КоличествоОстаток <> 0", d_par)]

    def open_orders(self, s_kindIn: str, s_uuidIn: str) -> dict:
        """Non-zero balances of the order registers: {'ЗаказыПокупателей': qty, 'ЗаказыПоставщикам': qty} (only non-zero ones)."""
        s_where, d_par = self._owner_char_params(s_kindIn, s_uuidIn)
        d_out = {}
        for s_reg in ("ЗаказыПокупателей", "ЗаказыПоставщикам"):
            try:
                l_r = self._q(f"SELECT SUM(О.КоличествоОстаток) AS Qty FROM РегистрНакопления.{s_reg}.Остатки(, {s_where}) AS О", d_par, 1)
            except OneCError as e:
                d_out[s_reg] = f"не вдалося перевірити: {e}"
                continue
            n = float(l_r[0]["Qty"] or 0) if l_r else 0.0
            if n:
                d_out[s_reg] = n
        return d_out

    def reference_counts(self, s_kindIn: str, s_uuidIn: str) -> dict:
        """Where a card/variety is used: documents (rows and distinct documents per type), registers (records), prices, barcodes, attachments."""
        s_where, d_par = self._owner_char_params(s_kindIn, s_uuidIn)
        d_out = {"documents": {}, "registers": {}, "prices": 0, "barcodes": 0, "attachments": 0, "unavailable": []}
        for s_k, s_obj, s_tab, s_prod, s_char in _DOC_TABLES:
            s_w = s_where.replace("Номенклатура", f"Т.{s_prod}").replace("ХарактеристикаНоменклатуры", f"Т.{s_char}")
            try:
                r = self._q(f"SELECT COUNT(DISTINCT Т.Ссылка) AS Docs, COUNT(*) AS Строки FROM Документ.{s_obj}.{s_tab} AS Т WHERE {s_w}", d_par, 1)
                if r and int(r[0]["Docs"]):
                    d_out["documents"][s_obj] = {"documents": int(r[0]["Docs"]), "rows": int(r[0]["Строки"])}
            except OneCError as e:
                d_out["unavailable"].append(f"Документ.{s_obj}: {e}")
        for s_reg in _ACC_REGS:
            try:
                r = self._q(f"SELECT COUNT(*) AS N FROM РегистрНакопления.{s_reg} AS Р WHERE {s_where.replace('Номенклатура', 'Р.Номенклатура').replace('ХарактеристикаНоменклатуры', 'Р.ХарактеристикаНоменклатуры')}", d_par, 1)
                if r and int(r[0]["N"]):
                    d_out["registers"][s_reg] = int(r[0]["N"])
            except OneCError as e:
                d_out["unavailable"].append(f"РегистрНакопления.{s_reg}: {e}")
        for s_key, (s_rk, s_rn, s_own, s_ch, _) in _REGS.items():
            s_w = s_where.replace("Номенклатура", f"Р.{s_own}").replace("ХарактеристикаНоменклатуры", f"Р.{s_ch}")
            try:
                r = self._q(f"SELECT COUNT(*) AS N FROM {s_rk}.{s_rn} AS Р WHERE {s_w}", d_par, 1)
                d_out[s_key] = int(r[0]["N"]) if r else 0
            except OneCError as e:
                d_out["unavailable"].append(f"{s_rn}: {e}")
        if s_kindIn == "nomenclature":
            d_out["attachments"] = len(self.attachments_of(s_uuidIn))
        return d_out

    def prices_of(self, s_kindIn: str, s_uuidIn: str) -> list:
        """Latest prices: [{price_type, price, variety_uuid}]."""
        s_where, d_par = self._owner_char_params(s_kindIn, s_uuidIn)
        return [{"price_type": r["PT"], "price": float(r["Price"] or 0), "variety_uuid": r["charRef"]} for r in self._q(
            f"SELECT Ц.ТипЦен.Наименование AS PT, Ц.Цена AS Price, Ц.ХарактеристикаНоменклатуры AS charRef FROM РегистрСведений.ЦеныНоменклатуры.СрезПоследних(, {s_where}) AS Ц", d_par)]

    def attachments_of(self, s_productUuidIn: str) -> list:
        return [r["uuidRef"] for r in self._q("SELECT Ссылка AS uuidRef FROM Справочник.ХранилищеДополнительнойИнформации WHERE Объект = &P AND ПометкаУдаления = ЛОЖЬ",
                                              {"P": self.ref("nomenclature", s_productUuidIn)})]

    def barcodes_of(self, s_productUuidIn: str) -> list:
        return [{"barcode": r["Code"], "variety_uuid": r["charRef"]} for r in self._q(
            "SELECT Штрихкод AS Code, ХарактеристикаНоменклатуры AS charRef FROM РегистрСведений.Штрихкоды WHERE Владелец = &P",
            {"P": self.ref("nomenclature", s_productUuidIn)})]

    # ---- moving register records -------------------------------------------
    def _reg_fields(self, s_kindIn: str, s_nameIn: str) -> list:
        c_md = getattr(self.c_v8.Метаданные.РегистрыСведений, s_nameIn)
        l_out = []
        for s_coll in ("Измерения", "Ресурсы", "Реквизиты"):
            c = getattr(c_md, s_coll)
            l_out += [str(c.Получить(i).Имя) for i in range(c.Количество())]
        return l_out

    def move_records(self, s_regIn: str, s_fromOwnerIn: str, s_fromCharIn, s_toOwnerIn: str, s_toCharIn, l_keysIn=None) -> list:
        """Moves the records of РС prices/barcodes from (owner, characteristic) to another (owner, characteristic) by rewriting them:
        copy first, then drop the originals. A characteristic argument of None means 'any' (source) / 'keep the record's own' (target);
        '' means the empty characteristic. Records already present at the target by key are left alone and not moved.
        l_keysIn restricts to those keys (used by undo). Returns the keys moved ([{'Период': .., 'ТипЦен': ..} / {'Штрихкод': ..}])."""
        s_rk, s_rn, s_own, s_ch, l_key = _REGS[s_regIn]
        l_fields = self._reg_fields(s_rk, s_rn)
        c_reg = getattr(self.c_v8.InformationRegisters, s_rn)

        def _char(s_uuid):
            return self.ref("variety", s_uuid) if s_uuid else self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()

        def _read(s_owner, s_char):
            c_set = c_reg.CreateRecordSet()
            getattr(c_set.Filter, s_own).Set(self.ref("nomenclature", s_owner))
            if s_char is not None:
                getattr(c_set.Filter, s_ch).Set(_char(s_char))
            c_set.Read()
            return c_set

        def _key(c_rec) -> dict:
            return {k: str(self.c_v8.String(getattr(c_rec, k))) for k in l_key if k in l_fields}

        c_src, c_dst = _read(s_fromOwnerIn, s_fromCharIn), _read(s_toOwnerIn, s_toCharIn)
        s_have = {tuple(sorted(_key(c_dst.Get(i)).items())) for i in range(c_dst.Count())}
        l_move, l_done = [], []
        for i in range(c_src.Count()):
            c_rec = c_src.Get(i)
            d_k = _key(c_rec)
            if (l_keysIn is not None and d_k not in l_keysIn) or tuple(sorted(d_k.items())) in s_have:
                continue
            l_move.append(c_rec)
            l_done.append(d_k)
        if not l_move:
            return []
        l_keep = [c_src.Get(i) for i in range(c_src.Count()) if _key(c_src.Get(i)) not in l_done]
        c_new = c_reg.CreateRecordSet()
        for c_rec in l_move:
            c_row = c_new.Add()
            for s_f in l_fields:
                setattr(c_row, s_f, getattr(c_rec, s_f))
            setattr(c_row, s_own, self.ref("nomenclature", s_toOwnerIn))
            if s_toCharIn is not None:
                setattr(c_row, s_ch, _char(s_toCharIn))
        c_new.Write(False)
        c_src.Clear()
        for c_rec in l_keep:
            c_row = c_src.Add()
            for s_f in l_fields:
                setattr(c_row, s_f, getattr(c_rec, s_f))
        c_src.Write(True)
        return l_done

    def set_owner(self, s_kindIn: str, s_uuidIn: str, s_ownerUuidIn: str) -> None:
        """Variety -> another product (Владелец), attachment -> another product (Объект). One COM write."""
        c_obj = self.ref(s_kindIn, s_uuidIn).GetObject()
        if c_obj is None:
            raise NotFoundError(f"Об'єкт {s_kindIn} '{s_uuidIn}' не знайдено.")
        c_ref = self.ref("nomenclature", s_ownerUuidIn)
        if s_kindIn == "variety":
            c_obj.Владелец = c_ref
        else:
            c_obj.Объект = c_ref
        self.conn.com_write(c_obj, f"власника {s_kindIn}")

    # ---- documents (schema is probed, never assumed) --------------------------
    def doc_schema(self, s_docIn: str) -> dict:
        try:
            c_md = getattr(self.c_v8.Метаданные.Документы, s_docIn)
            d = {"name": s_docIn, "header": [str(c_md.Реквизиты.Получить(i).Имя) for i in range(c_md.Реквизиты.Количество())], "tables": {}}
            for j in range(c_md.ТабличныеЧасти.Количество()):
                c_t = c_md.ТабличныеЧасти.Получить(j)
                d["tables"][str(c_t.Имя)] = [str(c_t.Реквизиты.Получить(i).Имя) for i in range(c_t.Реквизиты.Количество())]
            return d
        except Exception as e:
            raise OneCError(f"Документ '{s_docIn}' не знайдено в метаданих бази: {e}") from e

    def create_stock_document(self, d_mapIn: dict, d_headerIn: dict, l_rowsIn: list, b_postIn: bool = True) -> dict:
        """Creates (and posts) a document by a mapping {'document','table','header':{field: value-key},'row':{field: value-key}}.
        d_headerIn / l_rowsIn hold the values by value-key: product, from_variety, to_variety, to_product, qty, warehouse, comment.
        Every mapped field must exist in the live schema, otherwise OneCError names the real fields and nothing is created."""
        d_sch = self.doc_schema(d_mapIn["document"])
        l_tab = d_sch["tables"].get(d_mapIn["table"])
        if l_tab is None:
            raise OneCError(f"У документі '{d_mapIn['document']}' немає табличної частини '{d_mapIn['table']}'. Є: {list(d_sch['tables'])}.")
        l_bad = [f for f in d_mapIn["row"] if f not in l_tab] + [f for f in d_mapIn.get("header", {}) if f not in d_sch["header"]]
        if l_bad:
            raise OneCError(f"Поля {l_bad} не знайдено в документі '{d_mapIn['document']}'. Шапка: {d_sch['header']}; таблиця '{d_mapIn['table']}': {l_tab}. "
                            f"Задайте Connection.catalog_documents під цю базу.")
        c_doc = getattr(self.c_v8.Documents, d_mapIn["document"]).CreateDocument()

        def _val(s_key, d_src):
            v = d_src.get(s_key)
            if isinstance(v, dict) and v.get("catalog"):
                return getattr(self.c_v8.Catalogs, v["catalog"]).GetRef(self.c_v8.NewObject("UUID", v["uuid"]))
            if isinstance(v, dict) and v.get("kind"):
                return self.ref(v["kind"], v["uuid"])
            return v
        for s_f, s_k in d_mapIn.get("header", {}).items():
            setattr(c_doc, s_f, _val(s_k, d_headerIn))
        c_tab = getattr(c_doc, d_mapIn["table"])
        for d_row in l_rowsIn:
            c_r = c_tab.Add()
            for s_f, s_k in d_mapIn["row"].items():
                setattr(c_r, s_f, _val(s_k, d_row))
        c_mode = self.c_v8.DocumentWriteMode.Posting if b_postIn else self.c_v8.DocumentWriteMode.Write
        self.conn.com_write(c_doc, f"документ '{d_mapIn['document']}'", c_mode)
        return {"uuid": uuid_of(self.c_v8, c_doc.Ссылка), "number": str(c_doc.Номер), "document": d_mapIn["document"]}

    def cancel_document(self, s_docIn: str, s_uuidIn: str) -> None:
        """Undo posting and set the deletion mark (the document is kept)."""
        c_ref = getattr(self.c_v8.Documents, s_docIn).GetRef(self.c_v8.NewObject("UUID", s_uuidIn))
        c_obj = c_ref.GetObject()
        if c_obj is None:
            raise NotFoundError(f"Документ '{s_uuidIn}' не знайдено.")
        c_obj.Write(self.c_v8.DocumentWriteMode.UndoPosting)
        c_obj.ПометкаУдаления = True
        self.conn.com_write(c_obj, "скасування документа")

    def document_state(self, s_docIn: str, s_uuidIn: str) -> dict:
        r = self._q(f"SELECT Проведен AS Posted, ПометкаУдаления AS Deleted FROM Документ.{s_docIn} WHERE Ссылка = &R",
                    {"R": getattr(self.c_v8.Documents, s_docIn).GetRef(self.c_v8.NewObject("UUID", s_uuidIn))}, 1)
        return {"posted": bool(r[0]["Posted"]), "deleted": bool(r[0]["Deleted"])} if r else {}
