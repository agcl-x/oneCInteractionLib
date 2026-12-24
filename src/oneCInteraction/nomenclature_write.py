"""Write side of NomenclatureManager: create/update/add_variety/set_prices/attach_image + suggest_duplicates.
Metadata names come from 'Реквізити_ключових_об'єктів.md'. Every write method: guard_write -> validate -> (dry run returns
WriteResult) -> write. Real runs raise ValidationError/NotFoundError; dry runs collect the same problems in WriteResult.l_errors."""
import difflib
import os
import re
from datetime import datetime

from ._com import clamp_limit, com_date, uuid_of
from .errors import NotFoundError, OneCError, ValidationError
from ._normalize import norm
from .log import log_sys
from . import structures

_UPDATABLE = {"name": "Наименование", "full_name": "НаименованиеПолное", "description": "ДополнительноеОписаниеНоменклатуры",
              "article": "Артикул", "group": "Родитель", "unit": "БазоваяЕдиницаИзмерения"}


def _finish(c_planIn: structures.WriteResult) -> structures.WriteResult:
    """Dry run -> return plan; real run -> raise if the plan has errors."""
    if c_planIn.l_errors and not c_planIn.b_dry_run:
        raise ValidationError("; ".join(c_planIn.l_errors), c_planIn.l_errors, c_planIn.d_resolved.get("existing"))
    return c_planIn


def _try(c_planIn, s_whatIn, fn):
    """Resolves a 1C object; a NotFoundError becomes a plan error instead of aborting (so a dry run reports everything)."""
    try:
        return fn()
    except NotFoundError as e:
        c_planIn.l_errors.append(str(e))
        return None


def _check_properties(c_selfIn, c_planIn, l_propsIn, c_refIn, b_createIn: bool, b_characteristicIn=None) -> None:
    """Resolves properties/values without writing; missing ones become plan errors (with suggestions) unless creation is allowed."""
    c_p = c_selfIn.c_connection.properties._plan(l_propsIn, c_refIn, b_createIn, b_characteristicIn)
    c_planIn.l_errors += c_p["errors"]
    c_planIn.l_warnings += c_p["warnings"]
    c_planIn.d_resolved["properties"] = [{"name": d["prop_name"], "value": d["value_text"], "type": d["kind"],
                                          "exists": not d["create_prop"], "value_exists": not d["create_val"]} for d in c_p["items"]]
    if c_p["would_create"]:
        c_planIn.d_fields["created"] = c_p["would_create"]
    return c_p


class NomenclatureWriteMixin:
    # ---- lookups -------------------------------------------------------
    def _product_ref(self, s_articleIn: str):
        c_ref = self.c_connection.first_ref(
            "SELECT TOP 1 Ссылка AS Ref FROM Справочник.Номенклатура "
            "WHERE Артикул = &A AND ЭтоГруппа = ЛОЖЬ AND ПометкаУдаления = ЛОЖЬ", {"A": s_articleIn})
        if c_ref is None:
            raise NotFoundError(f"Товар з артикулом '{s_articleIn}' не знайдено.")
        return c_ref

    def _article_conflict(self, s_articleIn: str, c_exceptRefIn=None):
        """Returns {'code','name','uuid'} of an existing product with this article, or None."""
        s_extra, d_params = "", {"A": s_articleIn}
        if c_exceptRefIn is not None:
            s_extra, d_params["Self"] = " И Ссылка <> &Self", c_exceptRefIn
        l_rows = self.c_connection.query_rows(
            f"SELECT TOP 1 Код AS Code, Наименование AS Name, Ссылка AS uuidRef FROM Справочник.Номенклатура "
            f"WHERE Артикул = &A И ЭтоГруппа = ЛОЖЬ И ПометкаУдаления = ЛОЖЬ{s_extra}", d_params, 1)
        return {"code": l_rows[0]["Code"], "name": l_rows[0]["Name"], "uuid": l_rows[0]["uuidRef"]} if l_rows else None

    def _resolve_group(self, c_planIn, s_uuidIn: str, s_nameIn: str):
        if s_uuidIn:
            c_ref = _try(c_planIn, "групу", lambda: self.c_connection.find_by_uuid("Номенклатура", s_uuidIn, "Групу"))
        elif s_nameIn:
            c_grp = self.c_connection.groups.get_by_name(s_nameIn)
            c_ref = c_grp.c_ref if c_grp else None
            if c_ref is None:
                c_planIn.l_errors.append(f"Групу '{s_nameIn}' не знайдено в довіднику Номенклатура.")
        else:
            return None
        if c_ref is not None:
            c_planIn.d_resolved["group"] = str(self.c_v8.String(c_ref))
        return c_ref

    def _resolve_unit(self, c_planIn, s_unitIn: str):
        """Unit is looked up in КлассификаторЕдиницИзмерения by name; a missing unit is an error (never created silently)."""
        def _find():
            l_names = [s_unitIn]
            s_alt = s_unitIn.rstrip(".") if s_unitIn.endswith(".") else s_unitIn + "."   # «шт» <-> «шт.»
            l_names.append(s_alt)
            for s_name in l_names:
                try:
                    return self.c_connection.find_ref("КлассификаторЕдиницИзмерения", s_nameIn=s_name, s_whatIn="Одиницю виміру")
                except NotFoundError:
                    continue
            raise NotFoundError(f"Одиницю виміру '{s_unitIn}' не знайдено (пробувалось також '{s_alt}'). Список: get_catalog units.")
        c_ref = _try(c_planIn, "одиницю", _find)
        if c_ref is not None:
            c_planIn.d_resolved["unit"] = s_unitIn
        return c_ref

    # ---- create --------------------------------------------------------
    def create(self, c_nomenclatureIn: structures.Nomenclature, b_dryRunIn: bool = False, b_createMissingPropertiesIn: bool = False):
        """Creates a product card. Returns the stored Nomenclature, or WriteResult for b_dryRunIn=True.
        Required: name, article (unique), unit. Optional: full name, description, group (UUID or name), kind, VAT rate,
        category, properties (written through properties.write_batch). Properties/values that do not exist in 1C are an
        error (with suggestions) unless b_createMissingPropertiesIn=True; the dry run shows what was found and what is missing."""
        self.c_connection.guard_write(b_dryRunIn)
        c_n = c_nomenclatureIn
        c_plan = structures.WriteResult("create_nomenclature", b_dryRunIn)
        with self.c_connection.lock:
            self.c_connection.require_connection()
            if not (c_n.s_name or "").strip():
                c_plan.l_errors.append("Найменування товару обов'язкове.")
            if not (c_n.s_article or "").strip():
                c_plan.l_errors.append("Артикул товару обов'язковий.")
            else:
                d_dup = self._article_conflict(c_n.s_article)
                if d_dup:
                    c_plan.d_resolved["existing"] = d_dup
                    c_plan.l_errors.append(f"Товар з артикулом '{c_n.s_article}' вже існує: {d_dup['name']} (код {d_dup['code']}, UUID {d_dup['uuid']}).")
            c_plan.d_fields = {"name": c_n.s_name, "full_name": c_n.s_full_name or c_n.s_name, "article": c_n.s_article,
                               "description": c_n.s_description, "unit": c_n.s_unit, "group": c_n.s_parent_uuid or c_n.s_group_name,
                               "kind": c_n.s_kind, "vat_rate": c_n.s_vat_rate, "category": c_n.s_category,
                               "properties": [{"name": p.s_name, "value": p.s_value} if hasattr(p, "s_name") else p for p in c_n.l_properties]}
            c_group = self._resolve_group(c_plan, c_n.s_parent_uuid, c_n.s_group_name)
            c_unit = self._resolve_unit(c_plan, c_n.s_unit or "шт.")
            c_kind = c_vat = c_cat = None
            if not c_n.s_kind:
                c_kind = self._default_kind(c_plan)     # у УТ 10.3 вид номенклатури обов'язковий для запису
            if c_n.s_kind:
                c_kind = _try(c_plan, "вид", lambda: self.c_connection.find_ref("ВидыНоменклатуры", s_nameIn=c_n.s_kind, s_whatIn="Вид номенклатури"))
            if c_n.s_vat_rate:
                c_vat = _try(c_plan, "ПДВ", lambda: self.c_connection.find_enum("СтавкиНДС", c_n.s_vat_rate, "Ставку ПДВ"))
            if c_n.s_category:
                c_cat = _try(c_plan, "категорію", lambda: self.c_connection.find_ref("КатегорииОбъектов", s_nameIn=c_n.s_category, s_whatIn="Категорію"))
            if c_n.l_properties:
                _check_properties(self, c_plan, c_n.l_properties, None, b_createMissingPropertiesIn)
            if c_plan.l_errors or b_dryRunIn:
                return _finish(c_plan)

            c_item = self.c_v8.Catalogs.Номенклатура.CreateItem()
            c_item.Наименование = c_n.s_name
            c_item.НаименованиеПолное = c_n.s_full_name or c_n.s_name
            c_item.Артикул = c_n.s_article
            if c_n.s_description:
                c_item.ДополнительноеОписаниеНоменклатуры = c_n.s_description
            if c_group is not None:
                c_item.Родитель = c_group
            c_item.БазоваяЕдиницаИзмерения = c_unit
            if c_kind is not None:
                c_item.ВидНоменклатуры = c_kind
            if c_vat is not None:
                c_item.СтавкаНДС = c_vat
            self.c_connection.com_write(c_item, f"товар '{c_n.s_name}'")
            c_ref = c_item.Ссылка
            self._ensure_storage_unit(c_item, c_ref, c_unit)
            if c_cat is not None:
                self._set_category(c_ref, c_cat)
            if c_n.l_properties:
                self.c_connection.properties.write_batch(c_ref, c_n.l_properties, b_createMissingIn=b_createMissingPropertiesIn)
            log_sys(f"Nomenclature created: '{c_n.s_name}' article '{c_n.s_article}'")
        c_created = self.get(s_articleIn=c_n.s_article)
        if c_created is None:
            raise OneCError(f"Товар '{c_n.s_article}' записано, але не вдалося його прочитати назад.")
        return c_created

    def _default_kind(self, c_planIn):
        """Kind for a product created without one: 'Товар' by name, else the first non-deleted kind (reported in d_resolved)."""
        for s_name in ("Товар", "Товары"):
            try:
                c_ref = self.c_connection.find_ref("ВидыНоменклатуры", s_nameIn=s_name)
                c_planIn.d_resolved["kind"] = s_name + " (за замовчуванням)"
                return c_ref
            except NotFoundError:
                pass
        c_ref = self.c_connection.first_ref("SELECT TOP 1 Ссылка AS Ref FROM Справочник.ВидыНоменклатуры WHERE ПометкаУдаления = ЛОЖЬ ORDER BY Наименование")
        if c_ref is not None:
            c_planIn.d_resolved["kind"] = "перший вид у довіднику (за замовчуванням)"
        return c_ref

    def _ensure_storage_unit(self, c_itemObjIn, c_refIn, c_classifierUnitIn) -> None:
        """УТ 10.3 keeps per-product units in ЕдиницыИзмерения (owner = product): create the base one and make it the storage unit."""
        c_unit = self.c_v8.Catalogs.ЕдиницыИзмерения.CreateItem()
        c_unit.Владелец = c_refIn
        c_unit.Наименование = str(self.c_v8.String(c_classifierUnitIn))
        c_unit.ЕдиницаПоКлассификатору = c_classifierUnitIn
        c_unit.Коэффициент = 1
        self.c_connection.com_write(c_unit, "одиницю виміру товару")
        c_obj = c_refIn.GetObject()
        c_obj.ЕдиницаХраненияОстатков = c_unit.Ссылка
        c_obj.ЕдиницаДляОтчетов = c_unit.Ссылка
        self.c_connection.com_write(c_obj, "товар (одиниця зберігання)")

    def _set_category(self, c_refIn, c_catRefIn) -> None:
        c_set = self.c_v8.InformationRegisters.КатегорииОбъектов.CreateRecordSet()
        c_set.Filter.Объект.Set(c_refIn)
        c_rec = c_set.Add()
        c_rec.Объект = c_refIn
        c_rec.Категория = c_catRefIn
        self.c_connection.com_write(c_set, "категорію товару")

    # ---- update --------------------------------------------------------
    def update(self, s_articleIn: str, d_fieldsIn: dict, b_dryRunIn: bool = False,
               b_createMissingPropertiesIn: bool = False) -> structures.WriteResult:
        """Changes only the passed fields: name, full_name, description, article, group (name), unit (name), properties.
        Returns WriteResult whose d_fields is the diff {field: {'was', 'now'}}."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("update_nomenclature", b_dryRunIn)
        l_bad = [k for k in d_fieldsIn if k not in _UPDATABLE and k != "properties"]
        if l_bad:
            raise ValidationError(f"Поля {l_bad} змінювати не можна. Дозволені: {sorted(_UPDATABLE) + ['properties']}.")
        with self.c_connection.lock:
            c_ref = self._product_ref(s_articleIn)
            c_obj = c_ref.GetObject()
            c_plan.s_uuid, c_plan.s_code = uuid_of(self.c_v8, c_ref), str(self.c_v8.String(c_obj.Код))
            d_new = {}
            for s_key, s_val in d_fieldsIn.items():
                if s_key == "properties":
                    c_plan.d_fields["properties"] = {"was": None, "now": s_val}
                    _check_properties(self, c_plan, s_val, c_ref, b_createMissingPropertiesIn)
                    continue
                s_attr = _UPDATABLE[s_key]
                if s_key == "group":
                    c_g = self._resolve_group(c_plan, "", s_val)
                    c_cur, c_set = c_obj.Родитель, c_g
                    s_was, s_now = str(self.c_v8.String(c_cur)), s_val
                elif s_key == "unit":
                    c_set = self._resolve_unit(c_plan, s_val)
                    s_was, s_now = str(self.c_v8.String(c_obj.БазоваяЕдиницаИзмерения)), s_val
                else:
                    if s_key == "article" and s_val:
                        d_dup = self._article_conflict(s_val, c_ref)
                        if d_dup:
                            c_plan.l_errors.append(f"Артикул '{s_val}' вже має товар: {d_dup['name']} (код {d_dup['code']}).")
                    if s_key == "name" and not str(s_val).strip():
                        c_plan.l_errors.append("Найменування не може бути порожнім.")
                    c_set, s_was, s_now = s_val, str(getattr(c_obj, s_attr)), s_val
                if s_was != str(s_now):
                    c_plan.d_fields[s_key] = {"was": s_was, "now": s_now}
                    d_new[s_attr] = c_set
            if not c_plan.d_fields:
                c_plan.l_warnings.append("Жодне поле не змінюється.")
            if c_plan.l_errors or b_dryRunIn or not c_plan.d_fields:
                return _finish(c_plan)
            for s_attr, c_val in d_new.items():
                setattr(c_obj, s_attr, c_val)
            if d_new:
                self.c_connection.com_write(c_obj, f"товар '{s_articleIn}'")
            if "properties" in d_fieldsIn:
                self.c_connection.properties.write_batch(c_ref, d_fieldsIn["properties"], b_createMissingIn=b_createMissingPropertiesIn)
        return c_plan

    # ---- prices --------------------------------------------------------
    def _price_document(self, c_planIn, c_prodRefIn, c_charRefIn, d_pricesIn: dict, dt_dateIn, b_postIn: bool):
        """Fills (and, unless dry run, writes) УстановкаЦенНоменклатуры for one product/characteristic."""
        if not d_pricesIn:
            c_planIn.l_errors.append("Не передано жодної ціни.")
            return
        l_types = []
        for s_type, n_price in d_pricesIn.items():
            try:
                n_val = float(n_price)
            except (TypeError, ValueError):
                c_planIn.l_errors.append(f"Ціна для '{s_type}' не є числом: {n_price!r}.")
                continue
            if n_val < 0:
                c_planIn.l_errors.append(f"Ціна для '{s_type}' від'ємна: {n_val}.")
            c_t = _try(c_planIn, "вид ціни", lambda: self.c_connection.find_ref("ТипыЦенНоменклатуры", s_nameIn=s_type, s_whatIn="Вид ціни"))
            l_types.append((s_type, c_t, n_val))
        c_planIn.d_fields["prices"] = {t: v for t, _, v in l_types}
        if c_planIn.l_errors or c_planIn.b_dry_run:
            return
        c_cur = self.c_connection.find_ref("Валюты", s_codeIn="980", s_whatIn="Валюту")
        c_doc = self.c_v8.Documents.УстановкаЦенНоменклатуры.CreateDocument()
        c_doc.Дата = com_date(dt_dateIn or datetime.now(self.c_connection.tz_kiev).replace(tzinfo=None))
        c_doc.Комментарий = "Створено через oneCInteraction"
        c_unit = c_prodRefIn.ЕдиницаХраненияОстатков
        for _, c_t, n_val in l_types:
            c_doc.ТипыЦен.Add().ТипЦен = c_t
            c_row = c_doc.Товары.Add()
            c_row.Номенклатура = c_prodRefIn
            if c_charRefIn is not None:
                c_row.ХарактеристикаНоменклатуры = c_charRefIn
            c_row.ТипЦен, c_row.Цена, c_row.Валюта, c_row.ЕдиницаИзмерения = c_t, n_val, c_cur, c_unit
            # as the 1C form does: the price type's calculation method (posting refuses a dependent type without it) and its percent
            for s_attr in ("СпособРасчетаЦены", "ПроцентСкидкиНаценки"):
                try:
                    setattr(c_row, s_attr, getattr(c_t, s_attr))
                except Exception as e:
                    if s_attr == "СпособРасчетаЦены":
                        raise OneCError(f"Не вдалося заповнити спосіб розрахунку ціни для виду цін: {e}") from e
                    log_sys(f"УстановкаЦенНоменклатуры: {s_attr} not copied: {e}", 1)
        try:
            c_doc.Информация = ", ".join(t for t, _, _ in l_types)
        except Exception:
            pass
        c_mode = self.c_v8.DocumentWriteMode.Posting if b_postIn else self.c_v8.DocumentWriteMode.Write
        b_posted = bool(b_postIn)
        try:
            self.c_connection.com_write(c_doc, "документ «Установка цін номенклатури»", c_mode)
        except OneCError as e:
            if not b_postIn:
                raise
            c_planIn.l_warnings.append(f"Документ установки цін не проведено ({e}); збережено непроведеним.")
            self.c_connection.com_write(c_doc, "документ «Установка цін номенклатури»")
            b_posted = False
        c_planIn.s_number, c_planIn.b_posted = str(c_doc.Номер), b_posted
        c_planIn.s_uuid = uuid_of(self.c_v8, c_doc.Ссылка)

    def set_prices(self, s_articleIn: str, d_pricesIn: dict, dt_dateIn: datetime = None, b_dryRunIn: bool = False,
                   b_postIn: bool = False) -> structures.WriteResult:
        """Writes prices {price type name: price} as a document УстановкаЦенНоменклатуры (not posted by default)."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("set_prices", b_dryRunIn)
        with self.c_connection.lock:
            c_ref = self._product_ref(s_articleIn)
            self._price_document(c_plan, c_ref, None, d_pricesIn, dt_dateIn, b_postIn)
        return _finish(c_plan)

    def _price_target(self, c_planIn, s_codeIn: str, s_varietyUuidIn: str):
        """(product ref, variety ref or None) by the product's 1C code (or article) and an optional variety UUID; problems go to the plan."""
        c_prod = self.c_connection.first_ref(
            "SELECT TOP 1 Ссылка AS Ref FROM Справочник.Номенклатура WHERE (Код = &C ИЛИ Артикул = &C) AND ЭтоГруппа = ЛОЖЬ AND ПометкаУдаления = ЛОЖЬ", {"C": s_codeIn})
        if c_prod is None:
            c_planIn.l_errors.append(f"Товар '{s_codeIn}' не знайдено (код або артикул).")
            return None, None
        if not s_varietyUuidIn:
            return c_prod, None
        c_char = _try(c_planIn, "характеристику", lambda: self.c_connection.find_by_uuid("ХарактеристикиНоменклатуры", s_varietyUuidIn, "Характеристику"))
        if c_char is not None and uuid_of(self.c_v8, c_char.Владелец) != uuid_of(self.c_v8, c_prod):
            c_planIn.l_errors.append(f"Характеристика {s_varietyUuidIn} належить іншому товару.")
        return c_prod, c_char

    def set_prices_batch(self, l_itemsIn: list, b_dryRunIn: bool = False, dt_dateIn: datetime = None) -> list:
        """Items [{code, variety_uuid?, prices: {price type name: price}}], up to 200. For each row one POSTED УстановкаЦенНоменклатуры
        (posting refused by 1C: saved unposted with a warning). Rows are independent: a problem in one row stops only that row.
        Returns [{row, code, variety_uuid, status ('ok'|'dry_run'|'error'), prices, document_number, document_uuid, posted, errors, warnings}]."""
        self.c_connection.guard_write(b_dryRunIn)
        if not isinstance(l_itemsIn, list) or not l_itemsIn or len(l_itemsIn) > 200:
            raise ValidationError("items: від 1 до 200 рядків.")
        l_out = []
        with self.c_connection.lock:
            for i, d in enumerate(l_itemsIn, 1):
                d = d if isinstance(d, dict) else {}
                s_code, s_var = str(d.get("code", "") or "").strip(), str(d.get("variety_uuid", "") or "").strip()
                c_plan = structures.WriteResult("set_prices", b_dryRunIn)
                if not s_code:
                    c_plan.l_errors.append("Не вказано code товару.")
                else:
                    try:
                        c_prod, c_char = self._price_target(c_plan, s_code, s_var)
                        if c_prod is not None and not c_plan.l_errors:
                            self._price_document(c_plan, c_prod, c_char, d.get("prices") or {}, dt_dateIn, True)
                    except OneCError as e:
                        c_plan.l_errors.append(str(e))
                s_status = "error" if c_plan.l_errors else ("dry_run" if b_dryRunIn else "ok")
                l_out.append({"row": i, "code": s_code, "variety_uuid": s_var, "status": s_status, "prices": c_plan.d_fields.get("prices", {}),
                              "document_number": c_plan.s_number, "document_uuid": c_plan.s_uuid, "posted": c_plan.b_posted,
                              "errors": list(c_plan.l_errors), "warnings": list(c_plan.l_warnings)})
        return l_out

    # ---- varieties -----------------------------------------------------
    def add_variety(self, s_articleIn: str, l_characteristicsIn: list, d_pricesIn: dict = None,
                    b_dryRunIn: bool = False, b_createMissingValuesIn: bool = False, b_reuseExistingIn: bool = True) -> structures.WriteResult:
        """Creates a characteristic (variety) of a product from [Characteristic | {'name','value'}] and, if d_pricesIn is
        given, a POSTED price document for it (saved unposted with a warning when posting fails). Pair order does not matter: pairs are sorted and the product's existing
        characteristics with the same (property, value) set are looked up first; with b_reuseExistingIn=True that one is
        returned (nothing created, prices untouched), otherwise it is an error. Properties/values missing in 1C are an
        error with suggestions unless b_createMissingValuesIn=True."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("add_variety", b_dryRunIn)
        l_props = [{"name": c.s_name, "value": c.s_value} if hasattr(c, "s_name") else dict(c) for c in (l_characteristicsIn or [])]
        if not l_props or any(not str(p.get("name", "")).strip() or not str(p.get("value", "")).strip() for p in l_props):
            raise ValidationError("Потрібна хоча б одна характеристика, у кожної має бути назва й значення.")
        l_props = sorted(({"name": str(p["name"]).strip(), "value": str(p["value"]).strip()} for p in l_props), key=lambda p: norm(p["name"]))
        with self.c_connection.lock:
            c_prod = self._product_ref(s_articleIn)
            c_p = _check_properties(self, c_plan, l_props, None, b_createMissingValuesIn, True)
            d_canon = {norm(d["name_in"]): (d["prop_name"], d["value_text"]) for d in c_p["items"]}  # spelling already in 1C
            l_props = [{"name": d_canon.get(norm(p["name"]), (p["name"], p["value"]))[0],
                        "value": d_canon.get(norm(p["name"]), (p["name"], p["value"]))[1]} for p in l_props]
            s_name = ", ".join(p["value"] for p in l_props)          # «Синій, L»: values only, properties in name order
            c_plan.d_fields.update({"name": s_name, "properties": l_props})
            s_key = {(norm(p["name"]), norm(p["value"])) for p in l_props}
            d_exist = next((d for d in self.c_connection.characteristics.for_ref(c_prod)
                            if {(norm(q["name"]), norm(q["value"])) for q in d["properties"]} == s_key), None)
            if d_exist is None:
                l_dup = self.c_connection.query_rows(
                    "SELECT TOP 1 NULL AS Code, Ссылка AS uuidRef FROM Справочник.ХарактеристикиНоменклатуры WHERE Владелец = &O AND Наименование = &N AND ПометкаУдаления = ЛОЖЬ",
                    {"O": c_prod, "N": s_name}, 1)
                if l_dup:
                    d_exist = {"code": l_dup[0].get("uuidRef", ""), "uuid": l_dup[0].get("uuidRef", ""), "name": s_name}
            if d_exist:
                c_plan.d_resolved["existing"] = d_exist
                if b_reuseExistingIn:
                    c_plan.s_uuid, c_plan.s_code = d_exist["uuid"], d_exist["code"]
                    c_plan.l_warnings.append(f"Використано наявну характеристику '{s_name}' (код {d_exist['code']}); нічого не створено.")
                    if d_pricesIn:
                        c_plan.l_warnings.append("Ціни не змінено: характеристика вже існувала.")
                    return c_plan
                c_plan.l_errors.insert(0, f"Характеристика '{s_name}' у товару '{s_articleIn}' вже існує (код {d_exist['code']}).")
            if d_pricesIn:  # validate prices/types now, write the document only after the characteristic exists
                c_check = structures.WriteResult("check", True)
                self._price_document(c_check, c_prod, None, d_pricesIn, None, False)
                c_plan.l_errors += c_check.l_errors
                c_plan.d_fields["prices"] = c_check.d_fields.get("prices")
            if c_plan.l_errors or b_dryRunIn:
                return _finish(c_plan)
            c_char = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.CreateItem()
            c_char.Владелец, c_char.Наименование = c_prod, s_name
            self.c_connection.com_write(c_char, f"характеристику '{s_name}'")
            c_plan.s_uuid = uuid_of(self.c_v8, c_char.Ссылка)
            c_plan.s_code = c_plan.s_uuid  # varieties have no code in 1C: the UUID stands in for it
            c_res = self.c_connection.properties.write_batch(c_char.Ссылка, l_props, b_createMissingIn=b_createMissingValuesIn)
            if isinstance(c_res, structures.WriteResult) and c_res.d_fields.get("created"):
                c_plan.d_fields["created"] = c_res.d_fields["created"]
            if d_pricesIn:
                self._price_document(c_plan, c_prod, c_char.Ссылка, d_pricesIn, None, True)
        return c_plan

    # ---- images --------------------------------------------------------
    def attach_image(self, s_articleIn: str, s_filePathIn: str, b_mainIn: bool = False, b_dryRunIn: bool = False) -> structures.WriteResult:
        """Adds an image file to ХранилищеДополнительнойИнформации for the product (reverse of get_images)."""
        self.c_connection.guard_write(b_dryRunIn)
        c_plan = structures.WriteResult("attach_image", b_dryRunIn)
        if not os.path.isfile(s_filePathIn):
            raise ValidationError(f"Файл '{s_filePathIn}' не знайдено.")
        if os.path.splitext(s_filePathIn)[1].lower() not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"):
            raise ValidationError("Підтримуються лише зображення: jpg, png, webp, gif, bmp.")
        c_plan.d_fields = {"file": os.path.basename(s_filePathIn), "size": os.path.getsize(s_filePathIn), "main": b_mainIn}
        with self.c_connection.lock:
            c_prod = self._product_ref(s_articleIn)
            if b_dryRunIn:
                return c_plan
            c_bin = self.c_v8.NewObject("BinaryData", os.path.abspath(s_filePathIn))
            c_img = self.c_v8.Catalogs.ХранилищеДополнительнойИнформации.CreateItem()
            c_img.Объект = c_prod
            c_img.Наименование = os.path.basename(s_filePathIn)
            c_img.ИмяФайла = os.path.basename(s_filePathIn)
            c_img.Хранилище = self.c_v8.NewObject("ValueStorage", c_bin)
            self.c_connection.com_write(c_img, "зображення товару")
            c_plan.s_uuid = uuid_of(self.c_v8, c_img.Ссылка)
            if b_mainIn:
                c_obj = c_prod.GetObject()
                c_obj.ОсновноеИзображение = c_img.Ссылка
                self.c_connection.com_write(c_obj, f"товар '{s_articleIn}' (головне зображення)")
        return c_plan

    # ---- duplicates (read only) -----------------------------------------
    def suggest_duplicates(self, s_nameIn: str, s_articleIn: str = "", n_limitIn: int = 10) -> list:
        """Similar products by name tokens and article: [{code, article, name, uuid, score}], best first."""
        n_limit = clamp_limit(n_limitIn, 10)
        l_tokens = [t for t in re.sub(r"[%_\[\]~]", " ", s_nameIn or "").split() if len(t) >= 3][:5]
        l_cond, d_params = [], {}
        for i, s_tok in enumerate(l_tokens):
            l_cond.append(f'Наименование ПОДОБНО &T{i} СПЕЦСИМВОЛ "~"')
            d_params[f"T{i}"] = f"%{s_tok}%"
        if s_articleIn:
            l_cond.append("Артикул = &A")
            d_params["A"] = s_articleIn
        if not l_cond:
            return []
        l_rows = self.c_connection.query_rows(
            f"SELECT TOP 300 Код AS Code, Артикул AS Article, Наименование AS Name, Ссылка AS uuidRef FROM Справочник.Номенклатура "
            f"WHERE ({' ИЛИ '.join(l_cond)}) AND ЭтоГруппа = ЛОЖЬ AND ПометкаУдаления = ЛОЖЬ", d_params, 300)
        l_out = []
        for r in l_rows:
            n_score = difflib.SequenceMatcher(None, (s_nameIn or "").lower(), r["Name"].lower()).ratio()
            if s_articleIn and r["Article"] == s_articleIn:
                n_score = max(n_score, 1.0)
            if n_score >= 0.5:
                l_out.append({"code": r["Code"], "article": r["Article"], "name": r["Name"], "uuid": r["uuidRef"], "score": round(n_score, 3)})
        return sorted(l_out, key=lambda d: -d["score"])[:n_limit]
