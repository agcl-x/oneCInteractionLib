import re
from datetime import datetime

from ._com import clamp_limit, com_date, type_of
from ._normalize import closest, norm
from .errors import NotFoundError, ValidationError
from .log import log_sys
from . import structures

class PropertiesManager:
    """Manages reading, writing, and deleting product properties in 1C (РегистрСведений.ЗначенияСвойствОбъектов)."""

    def __init__(self, c_connectionIn):
        self.c_connection = c_connectionIn

    @property
    def c_v8(self):
        return self.c_connection.c_v8

    def _resolve_product_ref(self, c_productIn):
        """Resolves a product input (Nomenclature, COM Ref, or string ID/code/article) into a 1C COM Reference."""
        if not self.c_v8 or c_productIn is None:
            return None

        # 1. If it's a Nomenclature object
        if hasattr(c_productIn, "s_uuid") and c_productIn.s_uuid:
            try:
                v8_uuid = self.c_v8.NewObject("UUID", c_productIn.s_uuid)
                c_ref = self.c_v8.Catalogs.Номенклатура.GetRef(v8_uuid)
                if not c_ref.IsEmpty():
                    return c_ref
            except Exception:
                pass
            
            # Fallback to article or code if UUID fails
            c_productIn = c_productIn.s_article or c_productIn.s_code

        # 2. If it's a string identifier (UUID, article, or code)
        if isinstance(c_productIn, str):
            s_val = c_productIn.strip()
            
            # Try UUID first
            if len(s_val) == 36 and "-" in s_val:
                try:
                    v8_uuid = self.c_v8.NewObject("UUID", s_val)
                    c_ref = self.c_v8.Catalogs.Номенклатура.GetRef(v8_uuid)
                    if not c_ref.IsEmpty():
                        return c_ref
                except Exception:
                    pass

            # Query by code or article
            try:
                c_query = self.c_v8.NewObject("Query")
                c_query.Text = """
                    SELECT TOP 1 Ссылка FROM Справочник.Номенклатура 
                    WHERE (Код = &Val OR Артикул = &Val) AND ЭтоГруппа = ЛОЖЬ AND ПометкаУдаления = ЛОЖЬ
                """
                c_query.SetParameter("Val", s_val)
                c_res = c_query.Execute()
                if c_res is not None and not c_res.IsEmpty():
                    c_sel = c_res.Select()
                    c_sel.Next()
                    return c_sel.Ссылка
            except Exception as e:
                log_sys(f"Error resolving product reference by string: {e}", 1)
                
            return None

        # 3. Otherwise assume it's already a 1C COM Reference
        return c_productIn

    @staticmethod
    def _is_characteristic_assignment(s_nameIn: str) -> bool:
        return "характеристик" in (s_nameIn or "").lower()

    def _is_characteristic(self, c_refIn) -> bool:
        """True when the reference is a characteristic (variety) of a product: its properties have the assignment «Характеристики номенклатуры»."""
        try:
            return c_refIn is not None and str(c_refIn.Метаданные().Имя) == "ХарактеристикиНоменклатуры"
        except Exception:
            return False

    def _resolve_property_ref(self, s_nameOrCodeIn: str, c_productRef, b_characteristicIn: bool = False):
        """Resolves a property name or code to a 1C PlanOfCharacteristicTypes.СвойстваОбъектов reference.
        b_characteristicIn=True: only a property assigned to the characteristics catalog («Характеристики номенклатуры»), never the card's twin of the same name."""
        if not self.c_v8 or not s_nameOrCodeIn:
            return None, False

        prop_name_or_code = s_nameOrCodeIn.strip()
        
        try:
            # Query by Name or Code in ПланыВидовХарактеристик.СвойстваОбъектов
            q_prop = self.c_v8.NewObject("Query")
            q_prop.Text = """
                SELECT
                    Свойства.Ссылка AS Ref,
                    Свойства.ПометкаУдаления AS DeletionMark,
                    Свойства.НазначениеСвойства AS Assignment,
                    ISNULL(Свойства.НазначениеСвойства.Наименование, "") AS AssignmentName
                FROM
                    ПланВидовХарактеристик.СвойстваОбъектов AS Свойства
                WHERE
                    Свойства.Наименование = &SearchVal OR Свойства.Код = &SearchVal
            """
            q_prop.SetParameter("SearchVal", prop_name_or_code)
            res_prop = q_prop.Execute()

            candidates = []
            if not res_prop.IsEmpty():
                sel_p = res_prop.Select()
                while sel_p.Next():
                    candidates.append({
                        "ref": sel_p.Ref,
                        "is_deleted": bool(sel_p.DeletionMark),
                        "assignment": sel_p.Assignment,
                        "assignment_name": str(sel_p.AssignmentName)
                    })

            if b_characteristicIn:
                candidates = [c for c in candidates if self._is_characteristic_assignment(c["assignment_name"])]
                candidates.sort(key=lambda c: c["is_deleted"])
                return (candidates[0]["ref"], candidates[0]["is_deleted"]) if candidates else (None, False)
            if not candidates:
                return None, False

            chosen_cand = None

            # 1. Match specific product's parent folders (closest parent first)
            parent_refs = []
            try:
                current_parent = c_productRef.Родитель
                while current_parent and not current_parent.IsEmpty():
                    parent_refs.append(current_parent)
                    current_parent = current_parent.Родитель
            except Exception:
                pass

            def is_equal_1c(ref1, ref2):
                if not ref1 or not ref2:
                    return False
                try:
                    return str(self.c_v8.String(ref1.UUID())) == str(self.c_v8.String(ref2.UUID()))
                except Exception:
                    return str(ref1) == str(ref2)

            for p_ref in parent_refs:
                for cand in candidates:
                    if is_equal_1c(cand["assignment"], p_ref):
                        chosen_cand = cand
                        break
                if chosen_cand:
                    break

            # 2. General "Номенклатура" assignment
            if not chosen_cand:
                for cand in candidates:
                    assign_name = cand["assignment_name"].lower()
                    if "номенклатура" in assign_name:
                        chosen_cand = cand
                        break

            # 3. Fallback to first non-deleted candidate
            if not chosen_cand:
                for cand in candidates:
                    if not cand["is_deleted"]:
                        chosen_cand = cand
                        break

            # 4. Ultimate fallback to first candidate
            if not chosen_cand:
                chosen_cand = candidates[0]

            return chosen_cand["ref"], chosen_cand["is_deleted"]

        except Exception as e:
            log_sys(f"Error resolving property '{s_nameOrCodeIn}': {e}", 1)
            return None, False

    def get_assigned_properties(self, c_productIn) -> list:
        """
        Retrieves properties assigned to a specific product.
        Returns a list of structures.Property objects.
        """
        if not self.c_v8:
            log_sys("Failed to get assigned properties: No connection to 1C.", 1)
            return []

        c_productRef = self._resolve_product_ref(c_productIn)
        if c_productRef is None or c_productRef.IsEmpty():
            log_sys(f"Failed to get properties: Product reference could not be resolved for input {c_productIn}", 1)
            return []

        l_properties = []
        try:
            c_propQuery = self.c_v8.NewObject("Query")
            c_propQuery.Text = """
                SELECT
                    Properties.Свойство.Наименование AS PropName,
                    Properties.Значение.Наименование AS ValName
                FROM
                    РегистрСведений.ЗначенияСвойствОбъектов AS Properties
                WHERE
                    Properties.Объект = &ProductRef
            """
            c_propQuery.SetParameter("ProductRef", c_productRef)
            c_propRes = c_propQuery.Execute()
            if c_propRes is not None and not c_propRes.IsEmpty():
                c_sel = c_propRes.Select()
                while c_sel.Next():
                    l_properties.append(structures.Property(c_sel.PropName, c_sel.ValName))
        except Exception as e:
            log_sys(f"Error fetching properties: {e}", 1)

        return l_properties

    # ---- strict resolution (no writes) ------------------------------------
    def _rows(self, s_textIn: str, d_paramsIn: dict, *l_colsIn) -> list:
        c_q = self.c_v8.NewObject("Query")
        c_q.Text = s_textIn
        for s_k, c_v in d_paramsIn.items():
            c_q.SetParameter(s_k, c_v)
        c_res, l_out = c_q.Execute(), []
        if c_res is not None and not c_res.IsEmpty():
            c_sel = c_res.Select()
            while c_sel.Next():
                l_out.append(tuple(getattr(c_sel, s) for s in l_colsIn))
        return l_out

    def _all_properties(self, b_characteristicIn: bool = False) -> list:
        """[(ref, name)] of all living properties (b_characteristicIn: only those assigned to characteristics)."""
        l_rows = self._rows(
            "SELECT Свойства.Ссылка AS Ref, Свойства.Наименование AS Name, ISNULL(Свойства.НазначениеСвойства.Наименование, \"\") AS AssignmentName "
            "FROM ПланВидовХарактеристик.СвойстваОбъектов AS Свойства WHERE Свойства.ПометкаУдаления = ЛОЖЬ", {}, "Ref", "Name", "AssignmentName")
        return [(c_r, str(s_n)) for c_r, s_n, s_a in l_rows if not b_characteristicIn or self._is_characteristic_assignment(str(s_a))]

    def _find_property(self, s_nameIn: str, c_productRefIn, d_cacheIn: dict, b_characteristicIn: bool = False) -> dict:
        """Exact match first (as before), then by norm() among living properties.
        Returns {'ref', 'name', 'deleted', 'ambiguous', 'suggestions'}; ref None = not found."""
        d_out = {"ref": None, "name": s_nameIn, "deleted": False, "ambiguous": [], "suggestions": []}
        c_ref, b_deleted = self._resolve_property_ref(s_nameIn, c_productRefIn, b_characteristicIn)
        if c_ref is not None and not c_ref.IsEmpty():
            d_out.update(ref=c_ref, deleted=b_deleted)
        else:
            if "props" not in d_cacheIn:
                d_cacheIn["props"] = self._all_properties(b_characteristicIn)
            l_all = d_cacheIn["props"]
            l_hit = [(r, n) for r, n in l_all if norm(n) == norm(s_nameIn)]
            l_names = sorted({n for _, n in l_hit})
            if len(l_names) == 1:
                c_ref, b_deleted = self._resolve_property_ref(l_names[0], c_productRefIn, b_characteristicIn)
                d_out.update(ref=c_ref or l_hit[0][0], name=l_names[0], deleted=bool(b_deleted))
            elif l_names:
                d_out["ambiguous"] = l_names
            else:
                d_out["suggestions"] = closest(s_nameIn, [n for _, n in l_all], 5)
        if d_out["ref"] is not None and d_out["name"] == s_nameIn:
            try:
                d_out["name"] = str(self.c_v8.String(d_out["ref"].Наименование))
            except Exception:
                pass
        return d_out

    def _value_kind(self, c_propRefIn) -> str:
        """'catalog' | 'boolean' | 'number' | 'string' | 'date' from ТипЗначения. Unknown/unreadable -> 'catalog' (strictest)."""
        try:
            c_td, c_v8 = c_propRefIn.ТипЗначения, self.c_v8
            for s_kind, c_sample in (("catalog", c_v8.Catalogs.ЗначенияСвойствОбъектов.EmptyRef()), ("boolean", True), ("number", 0),
                                     ("string", ""), ("date", com_date(datetime(2000, 1, 1)))):
                if c_td.ContainsType(type_of(c_v8, c_sample)):
                    return s_kind
        except Exception as e:
            log_sys(f"Cannot read ТипЗначения of property, assuming catalog: {e}", 1)
        return "catalog"

    @staticmethod
    def _parse_typed(s_kindIn: str, s_valueIn: str):
        """Parses a value for a non-catalog property; ValueError if it does not fit the type."""
        if s_kindIn == "number":
            s = norm(s_valueIn)
            if not re.match(r"^[+-]?\d+(\.\d+)?$", s):
                raise ValueError("не число")
            n = float(s)
            return int(n) if n == int(n) else n
        if s_kindIn == "boolean":
            s = norm(s_valueIn)
            if s in ("true", "так", "1", "да", "yes", "істина"):
                return True
            if s in ("false", "ні", "0", "нет", "no", "хиба"):
                return False
            raise ValueError("не булеве (так/ні)")
        if s_kindIn == "date":
            for s_fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y %H:%M:%S"):
                try:
                    return com_date(datetime.strptime(s_valueIn.strip(), s_fmt))
                except ValueError:
                    pass
            raise ValueError("не дата (РРРР-ММ-ДД або ДД.ММ.РРРР)")
        return s_valueIn.strip()

    def _catalog_values(self, c_propRefIn) -> list:
        """[(ref, name)] of living values of a property (Справочник.ЗначенияСвойствОбъектов, Владелец = property)."""
        return [(c_r, str(s_n)) for c_r, s_n in self._rows(
            "SELECT Значения.Ссылка AS Ref, Значения.Наименование AS Name FROM Справочник.ЗначенияСвойствОбъектов AS Значения "
            "WHERE Значения.Владелец = &Owner AND Значения.ПометкаУдаления = ЛОЖЬ", {"Owner": c_propRefIn}, "Ref", "Name")]

    def _find_value(self, c_propRefIn, s_valueIn: str) -> tuple:
        """(ref, canonical name, suggestions, all names): exact first, then by norm()."""
        l_vals = self._catalog_values(c_propRefIn)
        l_names = [n for _, n in l_vals]
        for c_pred in (lambda n: n == s_valueIn, lambda n: norm(n) == norm(s_valueIn)):
            for c_r, s_n in l_vals:
                if c_pred(s_n):
                    return c_r, s_n, [], l_names
        return None, s_valueIn, closest(s_valueIn, l_names, 5), l_names

    def _plan(self, l_propertiesIn: list, c_productRefIn, b_createIn: bool, b_characteristicIn=None) -> dict:
        """Resolves every property/value WITHOUT writing anything. Returns {'items', 'errors', 'warnings', 'would_create'}.
        c_productRefIn may be None (product not created yet): only the assignment-based tie-break is lost."""
        d_cache, l_items, l_err, l_warn, l_new = {}, [], [], [], []
        b_char = self._is_characteristic(c_productRefIn) if b_characteristicIn is None else bool(b_characteristicIn)
        for prop in l_propertiesIn:
            if hasattr(prop, "s_name") and hasattr(prop, "s_value"):
                s_name, s_value = prop.s_name, prop.s_value
            elif isinstance(prop, dict) and "name" in prop and "value" in prop:
                s_name, s_value = prop["name"], prop["value"]
            else:
                continue
            s_name, s_value = str(s_name).strip(), str(s_value).strip()
            if not s_name or not s_value:
                continue
            if s_name.lower() == "код":
                log_sys("Skipped: Property name/code is 'Код'. Cannot modify.", 1)
                continue
            d_p = self._find_property(s_name, c_productRefIn, d_cache, b_char)
            if d_p["deleted"]:
                log_sys(f"Skipped: Property '{s_name}' is marked for deletion in 1C.", 1)
                continue
            if d_p["ambiguous"]:
                l_err.append(f"Властивість '{s_name}' неоднозначна, у 1С є кілька схожих: {', '.join(d_p['ambiguous'])}. Вкажіть точну назву.")
                continue
            d_item = {"name_in": s_name, "prop_ref": d_p["ref"], "prop_name": d_p["name"], "create_prop": False, "kind": "catalog",
                      "val_ref": None, "value": s_value, "value_text": s_value, "create_val": False}
            if d_p["ref"] is None:
                if not b_createIn:
                    l_err.append(f"Властивість '{s_name}' не знайдено. Схожі наявні: {', '.join(d_p['suggestions']) or 'немає'}. "
                                 f"Значення '{s_value}' не записано. Щоб створити нову властивість, дозвольте створення явно.")
                    continue
                d_item.update(create_prop=True, create_val=True)
                l_new += [{"kind": "property", "name": s_name, "value": None}, {"kind": "value", "name": s_name, "value": s_value}]
            else:
                d_item["kind"] = self._value_kind(d_p["ref"])
                if d_item["kind"] == "catalog":
                    c_vr, s_canon, l_sugg, l_all = self._find_value(d_p["ref"], s_value)
                    if c_vr is not None:
                        d_item.update(val_ref=c_vr, value=s_canon, value_text=s_canon)
                    elif b_createIn:
                        d_item["create_val"] = True
                        l_new.append({"kind": "value", "name": d_p["name"], "value": s_value})
                    else:
                        l_err.append(f"Значення '{s_value}' не знайдено для властивості '{d_p['name']}'. "
                                     f"Схожі наявні: {', '.join(l_sugg or l_all[:5]) or 'немає'}. Щоб створити нове значення, дозвольте створення явно.")
                        continue
                else:
                    try:
                        d_item["value"] = self._parse_typed(d_item["kind"], s_value)
                    except ValueError as e:
                        l_err.append(f"Значення '{s_value}' не підходить для властивості '{d_p['name']}' (тип {d_item['kind']}): {e}.")
                        continue
            l_items.append(d_item)
        return {"items": l_items, "errors": l_err, "warnings": l_warn, "would_create": l_new}

    def resolve(self, s_nameIn: str, s_valueIn: str) -> dict:
        """Read only 'check before create': does the property/value exist (after norm()), what is its canonical spelling,
        what are the closest existing ones, and what is the value type ('catalog'|'number'|'string'|'date'|'boolean')."""
        self.c_connection.require_connection()
        d_out = {"property": {"found": False, "name": s_nameIn, "suggestions": []},
                 "value": {"found": False, "name": s_valueIn, "suggestions": [], "value_type": None}}
        with self.c_connection.lock:
            d_p = self._find_property(str(s_nameIn).strip(), None, {})
            d_out["property"].update(found=d_p["ref"] is not None, name=d_p["name"], suggestions=d_p["suggestions"] or d_p["ambiguous"])
            if d_p["ref"] is None:
                return d_out
            s_kind = self._value_kind(d_p["ref"])
            d_out["value"]["value_type"] = s_kind
            if s_kind == "catalog":
                c_vr, s_canon, l_sugg, _ = self._find_value(d_p["ref"], str(s_valueIn).strip())
                d_out["value"].update(found=c_vr is not None, name=s_canon, suggestions=l_sugg)
            else:
                try:
                    self._parse_typed(s_kind, str(s_valueIn))
                    d_out["value"]["found"] = True
                except ValueError:
                    pass
        return d_out

    def list_values(self, s_propertyNameIn: str, n_limitIn: int = 200) -> list:
        """Allowed values of a property: catalog values (living, Владелец = property), or for non-catalog properties the
        values actually used in РегистрСведений.ЗначенияСвойствОбъектов."""
        self.c_connection.require_connection()
        n_limit = clamp_limit(n_limitIn, 200)
        with self.c_connection.lock:
            d_p = self._find_property(str(s_propertyNameIn).strip(), None, {})
            if d_p["ref"] is None:
                raise NotFoundError(f"Властивість '{s_propertyNameIn}' не знайдено. Схожі: {', '.join(d_p['suggestions'] or d_p['ambiguous']) or 'немає'}.")
            if self._value_kind(d_p["ref"]) == "catalog":
                l_names = [n for _, n in self._catalog_values(d_p["ref"])]
            else:
                l_names = [str(n) for (n,) in self._rows(
                    "SELECT DISTINCT ПРЕДСТАВЛЕНИЕ(З.Значение) AS Name FROM РегистрСведений.ЗначенияСвойствОбъектов AS З "
                    "WHERE З.Свойство = &P", {"P": d_p["ref"]}, "Name")]
        return sorted(set(l_names))[:n_limit]

    def write_batch(self, c_productIn, l_propertiesIn: list, b_forceIn: bool = False,
                    b_createMissingIn: bool = None, b_dryRunIn: bool = False):
        """
        Writes/updates multiple properties for a product using a single 1C RecordSet.
        Each property can be a structures.Property object or a dict {"name": "...", "value": "..."}.
        If b_forceIn is True, removes all other product properties (except 'Код') first.

        Properties/values are found by exact match, then by norm() (typos in script, case, NBSP, '42.0'); the spelling already
        in 1C is used. Everything is resolved BEFORE anything is written: if one is missing and creation is not allowed,
        ValidationError (with closest existing variants) is raised and nothing is written.
        b_createMissingIn: False = never create; True = create what is missing; None = legacy (create), returns a plain list.
        Returns: legacy (None) -> [{"name","value"}]; otherwise WriteResult with d_fields {"properties": [...], "created": [...]}.
        b_dryRunIn=True -> WriteResult, nothing written (d_resolved = what was found, l_errors = what is missing).
        """
        self.c_connection.guard_write(b_dryRunIn)
        b_legacy = b_createMissingIn is None and not b_dryRunIn
        b_create = True if b_createMissingIn is None else bool(b_createMissingIn)
        if not self.c_v8:
            log_sys("Failed to write properties: No connection to 1C.", 1)
            return [] if b_legacy else structures.WriteResult("write_properties", b_dryRunIn, l_errors=["Немає з'єднання з 1С."])

        c_productRef = self._resolve_product_ref(c_productIn) if c_productIn is not None else None
        if c_productRef is None or c_productRef.IsEmpty():
            if not (b_dryRunIn and c_productIn is None):
                log_sys(f"Failed to write properties: Product reference could not be resolved for input {c_productIn}", 1)
                if b_legacy:
                    return []
                raise NotFoundError(f"Товар/характеристику '{c_productIn}' не знайдено.")
            c_productRef = None

        written_properties = []
        properties_to_write = []
        l_created = []

        with self.c_connection.lock:
            c_plan = self._plan(l_propertiesIn, c_productRef, b_create)
            c_result = structures.WriteResult("write_properties", b_dryRunIn, l_errors=list(c_plan["errors"]), l_warnings=c_plan["warnings"])
            c_result.d_resolved = {"properties": [{"name": d["prop_name"], "value": d["value_text"], "type": d["kind"],
                                                   "exists": not d["create_prop"], "value_exists": not d["create_val"]} for d in c_plan["items"]]}
            c_result.d_fields = {"properties": [{"name": d["prop_name"] if not d["create_prop"] else d["name_in"], "value": d["value_text"]}
                                                for d in c_plan["items"]], "created": c_plan["would_create"]}
            if b_dryRunIn:
                return c_result
            if c_plan["errors"]:
                raise ValidationError("; ".join(c_plan["errors"]), c_plan["errors"])

            d_newProps = {}
            for d_item in c_plan["items"]:
                prop_name_or_code, prop_value = d_item["name_in"], d_item["value_text"]
                try:
                    prop_ref = d_item["prop_ref"]
                    # 1. Create Property if not found (only when creation is allowed)
                    if d_item["create_prop"]:
                        s_key = norm(prop_name_or_code)
                        if s_key not in d_newProps:
                            log_sys(f"Property '{prop_name_or_code}' not found. Creating in ПланыВидовХарактеристик.СвойстваОбъектов...")
                            new_prop = self.c_v8.ChartsOfCharacteristicTypes.СвойстваОбъектов.CreateItem()
                            new_prop.Description = prop_name_or_code
                            try:
                                type_descr = self.c_v8.NewObject("TypeDescription", "СправочникСсылка.ЗначенияСвойствОбъектов")
                                new_prop.ТипЗначения = type_descr
                            except Exception as e_type:
                                log_sys(f"Warning setting value type for property '{prop_name_or_code}': {e_type}", 1)
                            new_prop.Write()
                            d_newProps[s_key] = new_prop.Ref
                            l_created.append({"kind": "property", "name": prop_name_or_code, "value": None})
                        prop_ref = d_newProps[s_key]
                    # 2. Value: found reference, typed value, or a new catalog item
                    val_ref = d_item["val_ref"] if d_item["kind"] == "catalog" else d_item["value"]
                    if d_item["create_val"]:
                        log_sys(f"Creating value '{prop_value}' for property '{prop_name_or_code}' in Справочники.ЗначенияСвойствОбъектов...")
                        new_val = self.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem()
                        new_val.Owner = prop_ref
                        new_val.Description = prop_value
                        new_val.Write()
                        val_ref = new_val.Ref
                        l_created.append({"kind": "value", "name": prop_name_or_code, "value": prop_value})

                    canonical_name = d_item["prop_name"]
                    properties_to_write.append({
                        "prop_ref": prop_ref,
                        "val_ref": val_ref,
                        "name": canonical_name,
                        "value": prop_value
                    })
                    written_properties.append({"name": canonical_name, "value": prop_value})
                except Exception as e:
                    log_sys(f"Failed to prepare property '{prop_name_or_code}' for writing to 1C: {e}", 1)

        # Write to register via RecordSet
        if (properties_to_write or b_forceIn) and self.c_v8:
            try:
                record_set = self.c_v8.InformationRegisters.ЗначенияСвойствОбъектов.CreateRecordSet()
                
                filter_obj = record_set.Filter.Объект
                try:
                    filter_obj.Set(c_productRef)
                except Exception:
                    try:
                        filter_obj.Установить(c_productRef)
                    except Exception:
                        try:
                            filter_obj.Value = c_productRef
                            filter_obj.Use = True
                        except Exception:
                            filter_obj.Значение = c_productRef
                            filter_obj.Использование = True

                record_set.Read()

                # Build existing records map
                existing_records = {}
                count = 0
                try:
                    count = record_set.Count()
                except Exception:
                    try:
                        count = record_set.Количество()
                    except Exception:
                        pass

                if b_forceIn:
                    log_sys("Clearing all existing properties except 'Код'...")
                    for i in range(count - 1, -1, -1):
                        try:
                            rec = record_set.Get(i)
                        except Exception:
                            rec = record_set.Получить(i)

                        if isinstance(rec, (tuple, list)) and len(rec) > 0:
                            rec = rec[0]

                        try:
                            p_name = str(self.c_v8.String(rec.Свойство.Наименование))
                        except Exception:
                            try:
                                p_name = str(rec.Свойство.Наименование)
                            except Exception:
                                p_name = ""

                        if p_name.lower() != "код":
                            try:
                                record_set.Delete(i)
                            except Exception:
                                try:
                                    record_set.Удалить(i)
                                except Exception as e_del:
                                    log_sys(f"Failed to delete record at index {i}: {e_del}", 1)

                    # Recompute count
                    try:
                        count = record_set.Count()
                    except Exception:
                        try:
                            count = record_set.Количество()
                        except Exception:
                            count = 0

                for i in range(count):
                    try:
                        rec = record_set.Get(i)
                    except Exception:
                        rec = record_set.Получить(i)

                    if isinstance(rec, (tuple, list)):
                        if len(rec) > 0:
                            rec = rec[0]
                        else:
                            continue

                    try:
                        p_uuid = str(self.c_v8.String(rec.Свойство.UUID()))
                    except Exception:
                        p_uuid = str(rec.Свойство)
                    existing_records[p_uuid] = rec

                for prop_info in properties_to_write:
                    p_ref = prop_info["prop_ref"]
                    v_ref = prop_info["val_ref"]
                    p_name = prop_info["name"]
                    p_val = prop_info["value"]

                    try:
                        p_uuid = str(self.c_v8.String(p_ref.UUID()))
                    except Exception:
                        p_uuid = str(p_ref)

                    if p_uuid in existing_records:
                        rec = existing_records[p_uuid]
                        if isinstance(rec, (tuple, list)):
                            if len(rec) > 0:
                                rec = rec[0]

                        try:
                            old_val = rec.Значение
                        except Exception:
                            old_val = rec.Value

                        if old_val != v_ref:
                            try:
                                rec.Значение = v_ref
                            except Exception:
                                rec.Value = v_ref
                            log_sys(f"Updated property '{p_name}' = '{p_val}' in record set.")
                        else:
                            log_sys(f"Property '{p_name}' already set to '{p_val}'. Skipping update.")
                    else:
                        try:
                            new_rec = record_set.Add()
                        except Exception:
                            new_rec = record_set.Добавить()

                        if isinstance(new_rec, (tuple, list)):
                            if len(new_rec) > 0:
                                new_rec = new_rec[0]

                        new_rec.Объект = c_productRef
                        new_rec.Свойство = p_ref
                        try:
                            new_rec.Значение = v_ref
                        except Exception:
                            new_rec.Value = v_ref
                        log_sys(f"Added property '{p_name}' = '{p_val}' to record set.")

                try:
                    record_set.Write(True)
                except Exception:
                    record_set.Записать(True)
                log_sys("Successfully wrote properties to 1C register.")
            except Exception as e_write:
                log_sys(f"Failed to write record set to 1C: {e_write}", 1)
                written_properties = []
                l_created = []

        if b_legacy:
            return written_properties
        c_result.d_fields = {"properties": written_properties, "created": l_created}
        return c_result

    def write(self, c_productIn, s_propertyNameOrCodeIn: str, s_propertyValueIn: str) -> bool:
        """
        Writes or updates a single property value for a product.
        Returns True if successful, False otherwise.
        """
        res = self.write_batch(c_productIn, [{"name": s_propertyNameOrCodeIn, "value": s_propertyValueIn}], b_forceIn=False, b_createMissingIn=None)
        return len(res) > 0

    def delete(self, c_productIn, s_propertyNameOrCodeIn: str) -> bool:
        """
        Removes a specific property from a product in 1C register.
        Returns True if successful, False otherwise.
        """
        if not self.c_v8:
            log_sys("Failed to delete property: No connection to 1C.", 1)
            return False

        c_productRef = self._resolve_product_ref(c_productIn)
        if c_productRef is None or c_productRef.IsEmpty():
            log_sys(f"Failed to delete property: Product reference could not be resolved for input {c_productIn}", 1)
            return False

        prop_ref, is_deleted = self._resolve_property_ref(s_propertyNameOrCodeIn, c_productRef)
        if prop_ref is None or prop_ref.IsEmpty():
            log_sys(f"Property '{s_propertyNameOrCodeIn}' not found. Skipping deletion.", 1)
            return False

        try:
            record_set = self.c_v8.InformationRegisters.ЗначенияСвойствОбъектов.CreateRecordSet()
            
            filter_obj = record_set.Filter.Объект
            try:
                filter_obj.Set(c_productRef)
            except Exception:
                try:
                    filter_obj.Установить(c_productRef)
                except Exception:
                    try:
                        filter_obj.Value = c_productRef
                        filter_obj.Use = True
                    except Exception:
                        filter_obj.Значение = c_productRef
                        filter_obj.Использование = True

            record_set.Read()

            # Find and delete
            count = 0
            try:
                count = record_set.Count()
            except Exception:
                try:
                    count = record_set.Количество()
                except Exception:
                    pass

            deleted = False
            
            try:
                target_uuid = str(self.c_v8.String(prop_ref.UUID()))
            except Exception:
                target_uuid = str(prop_ref)

            for i in range(count - 1, -1, -1):
                try:
                    rec = record_set.Get(i)
                except Exception:
                    rec = record_set.Получить(i)

                if isinstance(rec, (tuple, list)) and len(rec) > 0:
                    rec = rec[0]

                try:
                    p_uuid = str(self.c_v8.String(rec.Свойство.UUID()))
                except Exception:
                    p_uuid = str(rec.Свойство)

                if p_uuid == target_uuid:
                    try:
                        record_set.Delete(i)
                    except Exception:
                        try:
                            record_set.Удалить(i)
                        except Exception as e_del:
                            log_sys(f"Failed to delete record at index {i}: {e_del}", 1)
                            return False
                    deleted = True
                    break

            if deleted:
                try:
                    record_set.Write(True)
                except Exception:
                    record_set.Записать(True)
                log_sys(f"Successfully deleted property '{s_propertyNameOrCodeIn}' for product.")
                return True
            else:
                log_sys(f"Property '{s_propertyNameOrCodeIn}' was not set on product. Skipping deletion.")
                return True
        except Exception as e:
            log_sys(f"Failed to delete property '{s_propertyNameOrCodeIn}': {e}", 1)
            return False

    def get_all_definitions(self) -> list:
        """
        Retrieves definitions of all active properties in 1C PlanOfCharacteristicTypes.СвойстваОбъектов.
        Returns a list of dictionaries: [{"name": "...", "code": "...", "assignment": "...", "deleted": False}].
        """
        if not self.c_v8:
            log_sys("Failed to retrieve property definitions: No connection to 1C.", 1)
            return []

        properties_metadata = []
        try:
            query = self.c_v8.NewObject("Query")
            query.Text = """
                SELECT
                    Свойства.Наименование AS Name,
                    Свойства.Код AS Code,
                    Свойства.ПометкаУдаления AS DeletionMark,
                    ISNULL(Свойства.НазначениеСвойства.Наименование, "") AS AssignmentName
                FROM
                    ПланВидовХарактеристик.СвойстваОбъектов AS Свойства
                WHERE
                    Свойства.ПометкаУдаления = ЛОЖЬ
                ORDER BY
                    Name
            """
            res = query.Execute()
            if not res.IsEmpty():
                sel = res.Select()
                while sel.Next():
                    properties_metadata.append({
                        "name": str(sel.Name).strip(),
                        "code": str(sel.Code).strip(),
                        "assignment": str(sel.AssignmentName).strip() if sel.AssignmentName else "General",
                        "deleted": bool(sel.DeletionMark)
                    })
        except Exception as e:
            log_sys(f"Error querying property definitions: {e}", 1)

        return properties_metadata

    def list_definitions_for(self, s_productArticleIn: str = "") -> list:
        """get_all_definitions() narrowed to properties usable for a product: general ones ('Номенклатура'/General)
        plus those assigned to a group in the product's parent chain. Empty article = same as get_all_definitions()."""
        l_defs = self.get_all_definitions()
        if not s_productArticleIn:
            return l_defs
        c_ref = self._resolve_product_ref(s_productArticleIn)
        if c_ref is None:
            raise NotFoundError(f"Товар з артикулом '{s_productArticleIn}' не знайдено.")
        l_groups = []
        try:
            c_parent = c_ref.Родитель
            while c_parent and not c_parent.IsEmpty():
                l_groups.append(str(c_parent.Наименование))
                c_parent = c_parent.Родитель
        except Exception:
            pass
        return [d for d in l_defs if d["assignment"] == "General" or "номенклатура" in d["assignment"].lower() or d["assignment"] in l_groups]
