"""COM gateway for catalog editing: the only place that talks to 1C for `CatalogEditManager`.

Nodes are plain dicts (JSON-friendly). Kinds: 'nomenclature' (cards and groups), 'variety' (ХарактеристикиНоменклатуры),
'value' (Справочник.ЗначенияСвойствОбъектов, owner = property), 'property' (ПВХ.СвойстваОбъектов).
Metadata names come from the 1Cv8.cf dump of УТ для України 2.3 (УТ 10.3); the register НазначенияСвойствОбъектов
is NOT in that dump, so its fields are probed at run time (see `assignment_schema`)."""
from ._com import has_member, type_of, uuid_of
from .errors import NotFoundError, OneCError, ValidationError
from .log import log_sys
from .catalog_com_docs import DocGatewayMixin
from .catalog_com_merge import MergeGatewayMixin
from .catalog_com_stockmove import StockMoveGatewayMixin

_KINDS = {
    "nomenclature": ("Справочник.Номенклатура", "Catalogs", "Номенклатура",
                     "Родитель AS parentRef, ЭтоГруппа AS IsGroup"),
    "variety": ("Справочник.ХарактеристикиНоменклатуры", "Catalogs", "ХарактеристикиНоменклатуры",
                "Владелец AS ownerRef, ВЫБОР КОГДА Владелец ССЫЛКА Справочник.Номенклатура ТОГДА ИСТИНА ИНАЧЕ ЛОЖЬ КОНЕЦ AS OwnerIsProduct"),
    "value": ("Справочник.ЗначенияСвойствОбъектов", "Catalogs", "ЗначенияСвойствОбъектов", "Владелец AS ownerRef"),
    "attachment": ("Справочник.ХранилищеДополнительнойИнформации", "Catalogs", "ХранилищеДополнительнойИнформации", "Объект AS objectRef"),
    "property": ("ПланВидовХарактеристик.СвойстваОбъектов", "ChartsOfCharacteristicTypes", "СвойстваОбъектов",
                 'НазначениеСвойства AS assignmentRef, ISNULL(НазначениеСвойства.Наименование, "") AS AssignmentName'),
}
_KINDS["image"] = ("Справочник.ХранилищеДополнительнойИнформации", "Catalogs", "ХранилищеДополнительнойИнформации", "")
_REG_VALUES = "РегистрСведений.ЗначенияСвойствОбъектов"


def to_node(s_kindIn: str, r: dict) -> dict:
    d = {"uuid": r.get("uuidRef", ""), "code": str(r.get("Code", "") or "").strip(), "name": str(r.get("Name", "") or ""),
         "deleted": bool(r.get("Deleted"))}
    if s_kindIn == "variety" and not d["code"]:
        d["code"] = d["uuid"]               # varieties have no code in 1C: the UUID stands in for it in answers
    if s_kindIn == "nomenclature":
        d.update(parent_uuid=r.get("parentRef", "") or "", is_group=bool(r.get("IsGroup")))
    elif s_kindIn == "variety":
        d.update(owner_uuid=r.get("ownerRef", "") or "", owner_is_product=bool(r.get("OwnerIsProduct")))
    elif s_kindIn == "value":
        d.update(owner_uuid=r.get("ownerRef", "") or "")
    elif s_kindIn == "property":
        d.update(assignment_uuid=r.get("assignmentRef", "") or "", assignment_name=str(r.get("AssignmentName", "") or ""))
    return d


def value_desc(r: dict):
    """Value descriptor of a register row: {'uuid','code','name'} for a catalog value, a scalar, or None (empty)."""
    if r.get("valRef"):
        return {"uuid": r["valRef"], "code": str(r.get("ValCode", "") or "").strip(), "name": str(r.get("ValText", "") or "")}
    v = r.get("Val")
    return None if v is None or v == "" else v


class ComGateway(MergeGatewayMixin, DocGatewayMixin, StockMoveGatewayMixin):
    """Real 1C access. One instance per Connection; all methods must run in the connection's COM thread."""

    def __init__(self, c_connectionIn):
        self.conn = c_connectionIn
        self._refs = {}

    @property
    def c_v8(self):
        return self.conn.require_connection()

    # ---- helpers -------------------------------------------------------
    def _q(self, s_textIn: str, d_paramsIn: dict = None, n_limitIn: int = 10000) -> list:
        return self.conn.query_rows(s_textIn, d_paramsIn, n_limitIn)

    def _array(self, l_itemsIn):
        c_arr = self.c_v8.NewObject("Array")
        for x in l_itemsIn:
            c_arr.Add(x)
        return c_arr

    def _mgr(self, s_kindIn: str):
        _, s_coll, s_name, _ = _KINDS[s_kindIn]
        return getattr(getattr(self.c_v8, s_coll), s_name)

    def ref(self, s_kindIn: str, s_uuidIn: str):
        """COM reference by UUID (cached for the connection's life)."""
        s_key = (s_kindIn, s_uuidIn)
        if s_key not in self._refs:
            c_ref = self._mgr(s_kindIn).GetRef(self.c_v8.NewObject("UUID", s_uuidIn))
            if c_ref is None or c_ref.IsEmpty():
                raise NotFoundError(f"Об'єкт {s_kindIn} з UUID '{s_uuidIn}' не знайдено.")
            self._refs[s_key] = c_ref
        return self._refs[s_key]

    def _cols(self, s_kindIn: str) -> str:
        s_code = 'NULL AS Code' if s_kindIn == "variety" else "Код AS Code"      # ХарактеристикиНоменклатуры has no code: varieties go by UUID
        return f"Ссылка AS uuidRef, {s_code}, Наименование AS Name, ПометкаУдаления AS Deleted, {_KINDS[s_kindIn][3]}"

    # ---- reading nodes -------------------------------------------------
    def nodes_by_uuid(self, s_kindIn: str, l_uuidsIn: list) -> dict:
        d_out = {}
        for i in range(0, len(l_uuidsIn), 200):
            l_chunk = l_uuidsIn[i:i + 200]
            l_rows = self._q(f"SELECT {self._cols(s_kindIn)} FROM {_KINDS[s_kindIn][0]} WHERE Ссылка В (&R)",
                             {"R": self._array([self.ref(s_kindIn, s) for s in l_chunk])})
            d_out.update({r["uuidRef"]: to_node(s_kindIn, r) for r in l_rows})
        return d_out

    def nodes_by_codes(self, s_kindIn: str, l_codesIn: list) -> dict:
        """code -> [nodes] (a code is normally unique, a list lets the caller detect ambiguity)."""
        d_out = {}
        for i in range(0, len(l_codesIn), 200):
            l_rows = self._q(f"SELECT {self._cols(s_kindIn)} FROM {_KINDS[s_kindIn][0]} WHERE Код В (&C)",
                             {"C": self._array(list(l_codesIn[i:i + 200]))})
            for r in l_rows:
                n = to_node(s_kindIn, r)
                d_out.setdefault(n["code"], []).append(n)
        return d_out

    def groups(self) -> list:
        """All groups of the nomenclature tree (also deleted ones; the caller filters)."""
        return [to_node("nomenclature", r) for r in self._q(
            f"SELECT {self._cols('nomenclature')} FROM Справочник.Номенклатура WHERE ЭтоГруппа = ИСТИНА")]

    def has_living_children(self, s_groupUuidIn: str) -> bool:
        return bool(self._q("SELECT TOP 1 Ссылка AS uuidRef FROM Справочник.Номенклатура WHERE Родитель = &G AND ПометкаУдаления = ЛОЖЬ",
                            {"G": self.ref("nomenclature", s_groupUuidIn)}, 1))

    def properties_all(self) -> list:
        return [to_node("property", r) for r in self._q(f"SELECT {self._cols('property')} FROM {_KINDS['property'][0]}")]

    def property_kind(self, s_propUuidIn: str) -> str:
        """'catalog' | 'number' | 'string' | 'boolean' | 'date' (the library's own detection from ТипЗначения)."""
        return self.conn.properties._value_kind(self.ref("property", s_propUuidIn))

    def values_of(self, s_propUuidIn: str) -> list:
        return [to_node("value", r) for r in self._q(
            f"SELECT {self._cols('value')} FROM {_KINDS['value'][0]} WHERE Владелец = &P", {"P": self.ref("property", s_propUuidIn)})]

    def varieties_with_props(self, s_ownerUuidIn: str) -> list:
        """Living varieties of a product with their property values: [{node..., 'props': [{prop_uuid, prop_name, value}]}]."""
        l_rows = self._q(
            "SELECT Х.Ссылка AS uuidRef, NULL AS Code, Х.Наименование AS Name, Х.ПометкаУдаления AS Deleted, Х.Владелец AS ownerRef, "
            "ИСТИНА AS OwnerIsProduct, З.Свойство AS propRef, З.Свойство.Наименование AS PropName, З.Значение AS Val, "
            "PRESENTATION(З.Значение) AS ValText, "
            "ВЫБОР КОГДА З.Значение ССЫЛКА Справочник.ЗначенияСвойствОбъектов ТОГДА З.Значение ИНАЧЕ NULL КОНЕЦ AS valRef, "
            "ВЫБОР КОГДА З.Значение ССЫЛКА Справочник.ЗначенияСвойствОбъектов ТОГДА З.Значение.Код ИНАЧЕ NULL КОНЕЦ AS ValCode "
            "FROM Справочник.ХарактеристикиНоменклатуры AS Х LEFT JOIN РегистрСведений.ЗначенияСвойствОбъектов AS З ON З.Объект = Х.Ссылка "
            "WHERE Х.Владелец = &O AND Х.ПометкаУдаления = ЛОЖЬ", {"O": self.ref("nomenclature", s_ownerUuidIn)}, 10000)
        d_out = {}
        for r in l_rows:
            d = d_out.setdefault(r["uuidRef"], {**to_node("variety", r), "props": []})
            if r.get("propRef"):
                d["props"].append({"prop_uuid": r["propRef"], "prop_name": r.get("PropName", ""), "value": value_desc(r)})
        return list(d_out.values())

    def varieties_using_value(self, s_valueUuidIn: str) -> list:
        """Varieties (also deleted ones; the caller filters) that carry the value: nodes with owner_uuid / owner_is_product."""
        l_rows = self._q(
            "SELECT Х.Ссылка AS uuidRef, NULL AS Code, Х.Наименование AS Name, Х.ПометкаУдаления AS Deleted, Х.Владелец AS ownerRef, "
            "ВЫБОР КОГДА Х.Владелец ССЫЛКА Справочник.Номенклатура ТОГДА ИСТИНА ИНАЧЕ ЛОЖЬ КОНЕЦ AS OwnerIsProduct "
            f"FROM {_REG_VALUES} AS З INNER JOIN Справочник.ХарактеристикиНоменклатуры AS Х ON З.Объект = Х.Ссылка WHERE З.Значение = &V",
            {"V": self.ref("value", s_valueUuidIn)}, 10001)
        if len(l_rows) > 10000:
            raise OneCError("Значення використовують понад 10000 варіацій: перейменування варіацій за один раз не підтримується.")
        return [to_node("variety", r) for r in l_rows]

    def variety_names(self, l_ownerUuidsIn: list) -> dict:
        """owner uuid -> [{'uuid','name'}] of the living varieties of those products."""
        d_out = {u: [] for u in l_ownerUuidsIn}
        for i in range(0, len(l_ownerUuidsIn), 200):
            for r in self._q("SELECT Ссылка AS uuidRef, Наименование AS Name, Владелец AS ownerRef FROM Справочник.ХарактеристикиНоменклатуры "
                             "WHERE Владелец В (&O) И ПометкаУдаления = ЛОЖЬ", {"O": self._array([self.ref("nomenclature", u) for u in l_ownerUuidsIn[i:i + 200]])}, 100000):
                d_out.setdefault(r["ownerRef"], []).append({"uuid": r["uuidRef"], "name": str(r.get("Name", "") or "")})
        return d_out

    def object_props(self, s_kindIn: str, l_uuidsIn: list) -> dict:
        """uuid -> [{'prop_uuid','prop_code','prop_name','value'}] for cards or varieties (one query per 200 objects)."""
        d_out = {u: [] for u in l_uuidsIn}
        for i in range(0, len(l_uuidsIn), 200):
            l_chunk = l_uuidsIn[i:i + 200]
            l_rows = self._q(
                "SELECT З.Объект AS objRef, З.Свойство AS propRef, З.Свойство.Код AS PropCode, З.Свойство.Наименование AS PropName, "
                "З.Значение AS Val, PRESENTATION(З.Значение) AS ValText, "
                "ВЫБОР КОГДА З.Значение ССЫЛКА Справочник.ЗначенияСвойствОбъектов ТОГДА З.Значение ИНАЧЕ NULL КОНЕЦ AS valRef, "
                "ВЫБОР КОГДА З.Значение ССЫЛКА Справочник.ЗначенияСвойствОбъектов ТОГДА З.Значение.Код ИНАЧЕ NULL КОНЕЦ AS ValCode "
                "FROM РегистрСведений.ЗначенияСвойствОбъектов AS З WHERE З.Объект В (&O)",
                {"O": self._array([self.ref(s_kindIn, u) for u in l_chunk])})
            for r in l_rows:
                d_out.setdefault(r["objRef"], []).append({"prop_uuid": r["propRef"], "prop_code": str(r.get("PropCode", "") or "").strip(),
                                                          "prop_name": r.get("PropName", ""), "value": value_desc(r)})
        return d_out

    def value_usage(self, s_valueUuidIn: str, l_forbiddenGroupUuidsIn: list) -> dict:
        """How many cards / varieties / other objects carry this value, and how many of them sit in the forbidden groups."""
        c_v = self.ref("value", s_valueUuidIn)

        def _n(s_extraIn: str, d_extraIn: dict = None) -> int:
            r = self._q(f"SELECT COUNT(*) AS N FROM {_REG_VALUES} AS З WHERE З.Значение = &V {s_extraIn}", {"V": c_v, **(d_extraIn or {})}, 1)
            return int(r[0]["N"]) if r else 0
        n_all = _n("")
        n_cards = _n("AND З.Объект ССЫЛКА Справочник.Номенклатура")
        n_vars = _n("AND З.Объект ССЫЛКА Справочник.ХарактеристикиНоменклатуры")
        d = {"cards": n_cards, "varieties": n_vars, "other": max(n_all - n_cards - n_vars, 0), "cards_forbidden": 0, "varieties_forbidden": 0}
        if l_forbiddenGroupUuidsIn and (n_cards or n_vars):
            c_f = self._array([self.ref("nomenclature", u) for u in l_forbiddenGroupUuidsIn])
            if n_cards:
                d["cards_forbidden"] = _n("AND З.Объект ССЫЛКА Справочник.Номенклатура AND З.Объект.Родитель В (&F)", {"F": c_f})
            if n_vars:
                d["varieties_forbidden"] = _n("AND З.Объект ССЫЛКА Справочник.ХарактеристикиНоменклатуры AND З.Объект.Владелец.Родитель В (&F)", {"F": c_f})
        return d

    # ---- writing -------------------------------------------------------
    def set_attr(self, s_kindIn: str, s_uuidIn: str, s_attrIn: str, c_valueIn) -> None:
        """attr: 'name' | 'parent' (uuid or '' for root; nomenclature only) | 'deletion_mark'. One COM write, no cascade."""
        c_obj = self.ref(s_kindIn, s_uuidIn).GetObject()
        if c_obj is None:
            raise NotFoundError(f"Об'єкт {s_kindIn} '{s_uuidIn}' не знайдено.")
        if s_attrIn == "name":
            c_obj.Наименование = c_valueIn
        elif s_attrIn == "parent":
            c_obj.Родитель = self.ref("nomenclature", c_valueIn) if c_valueIn else self.c_v8.Catalogs.Номенклатура.EmptyRef()
        elif s_attrIn == "deletion_mark":
            c_obj.ПометкаУдаления = bool(c_valueIn)
        else:
            raise ValidationError(f"Невідомий реквізит '{s_attrIn}'.")
        self.conn.com_write(c_obj, f"{s_kindIn} {s_attrIn}")

    def _new_node(self, s_kindIn: str, c_objIn) -> dict:
        c_ref = c_objIn.Ссылка
        return {"uuid": uuid_of(self.c_v8, c_ref), "code": str(self.c_v8.String(c_objIn.Код)).strip(), "name": str(c_objIn.Наименование)}

    def create_group(self, s_nameIn: str, s_parentUuidIn: str) -> dict:
        c_obj = self.c_v8.Catalogs.Номенклатура.CreateFolder()
        c_obj.Наименование = s_nameIn
        if s_parentUuidIn:
            c_obj.Родитель = self.ref("nomenclature", s_parentUuidIn)
        self.conn.com_write(c_obj, f"групу '{s_nameIn}'")
        return {**self._new_node("nomenclature", c_obj), "parent_uuid": s_parentUuidIn or "", "is_group": True, "deleted": False}

    def create_value(self, s_propUuidIn: str, s_nameIn: str) -> dict:
        c_obj = self.c_v8.Catalogs.ЗначенияСвойствОбъектов.CreateItem()
        c_obj.Владелец = self.ref("property", s_propUuidIn)
        c_obj.Наименование = s_nameIn
        self.conn.com_write(c_obj, f"значення '{s_nameIn}'")
        return {**self._new_node("value", c_obj), "owner_uuid": s_propUuidIn, "deleted": False}

    _TYPES = {"list": "СправочникСсылка.ЗначенияСвойствОбъектов", "number": "Число", "string": "Строка", "boolean": "Булево"}

    def create_property(self, s_nameIn: str, s_valueTypeIn: str, s_templatePropUuidIn: str) -> dict:
        """New property with the same НазначениеСвойства as an existing one (template). Value type: list|number|string|boolean."""
        c_obj = self.c_v8.ChartsOfCharacteristicTypes.СвойстваОбъектов.CreateItem()
        c_obj.Наименование = s_nameIn
        c_obj.НазначениеСвойства = self.ref("property", s_templatePropUuidIn).НазначениеСвойства
        c_obj.ТипЗначения = self.c_v8.NewObject("TypeDescription", self._TYPES[s_valueTypeIn])
        self.conn.com_write(c_obj, f"властивість '{s_nameIn}'")
        return {**self._new_node("property", c_obj), "deleted": False}

    def set_object_value(self, s_objKindIn: str, s_objUuidIn: str, s_propUuidIn: str, c_valueIn) -> None:
        """Sets, replaces or (None) clears one property value of a card/variety in РС ЗначенияСвойствОбъектов.
        c_valueIn: {'uuid': value item} | bool | number | str | None."""
        c_obj, c_prop = self.ref(s_objKindIn, s_objUuidIn), self.ref("property", s_propUuidIn)
        c_set = self.c_v8.InformationRegisters.ЗначенияСвойствОбъектов.CreateRecordSet()
        c_set.Filter.Объект.Set(c_obj)          # the whole set of the object: a filter on Свойство makes 1C refuse the record
        c_set.Read()
        s_prop = uuid_of(self.c_v8, c_prop)
        c_rec = None
        for i in range(c_set.Count()):
            c_row = c_set.Get(i)
            if uuid_of(self.c_v8, c_row.Свойство) == s_prop:
                c_rec = c_row
                break
        if c_valueIn is None:
            if c_rec is not None:
                c_set.Delete(c_rec)
        else:
            c_val = self.ref("value", c_valueIn["uuid"]) if isinstance(c_valueIn, dict) else c_valueIn
            if c_rec is None:
                c_rec = c_set.Add()
                c_rec.Объект, c_rec.Свойство = c_obj, c_prop
            c_rec.Значение = c_val
        try:
            c_set.Write(True)
        except Exception as e:
            from .connection import format_com_error
            raise OneCError(f"Не вдалося записати значення властивості: {format_com_error(e, self.conn.s_prog_id)}") from e

    # ---- product images (Справочник.ХранилищеДополнительнойИнформации, main one = Номенклатура.ОсновноеИзображение) ----
    def image_info(self, s_imageUuidIn: str):
        """{'uuid','name','file_name','owner_uuid','deleted'} of a storage item, None when it does not exist."""
        l_rows = self._q("SELECT Ссылка AS uuidRef, Наименование AS Name, ИмяФайла AS FileName, Объект AS ownerRef, ПометкаУдаления AS Deleted, "
                         "ПРЕДСТАВЛЕНИЕ(ВидДанных) AS Kind FROM Справочник.ХранилищеДополнительнойИнформации WHERE Ссылка = &R",
                         {"R": self.ref("image", s_imageUuidIn)}, 1)
        return None if not l_rows else {"uuid": l_rows[0]["uuidRef"], "name": str(l_rows[0].get("Name", "") or ""), "file_name": str(l_rows[0].get("FileName", "") or ""),
                                        "owner_uuid": l_rows[0].get("ownerRef", "") or "", "deleted": bool(l_rows[0].get("Deleted")),
                                        "kind": str(l_rows[0].get("Kind", "") or "")}

    def images_of(self, l_cardUuidsIn: list) -> dict:
        """card uuid -> [{'uuid','name','file_name'}] of the living storage items owned by the cards (oldest first)."""
        d_out = {u: [] for u in l_cardUuidsIn}
        for i in range(0, len(l_cardUuidsIn), 200):
            l_rows = self._q("SELECT Ссылка AS uuidRef, Наименование AS Name, ИмяФайла AS FileName, Объект AS ownerRef, ПРЕДСТАВЛЕНИЕ(ВидДанных) AS Kind "
                             "FROM Справочник.ХранилищеДополнительнойИнформации WHERE Объект В (&O) AND ПометкаУдаления = ЛОЖЬ ORDER BY Объект, Ссылка",
                             {"O": self._array([self.ref("nomenclature", u) for u in l_cardUuidsIn[i:i + 200]])})
            for r in l_rows:
                d_out.setdefault(r["ownerRef"], []).append({"uuid": r["uuidRef"], "name": str(r.get("Name", "") or ""), "file_name": str(r.get("FileName", "") or ""),
                                                  "kind": str(r.get("Kind", "") or "")})
        return d_out

    _IMAGE_KIND_ENUM = "ВидыДополнительнойИнформацииОбъектов"      # name used when the metadata lookup below fails
    IMAGE_KIND = "Изображение"

    def _image_kind_mgr(self):
        """Enum manager of ВидДанных. The 1C card form shows a picture only when the item's kind is «Изображение» (empty kind: «Невідповідність типів»)."""
        if "kind_mgr" not in self._refs:
            c_v8, s_name = self.c_v8, self._IMAGE_KIND_ENUM
            try:
                c_attr = c_v8.Метаданные.Справочники.ХранилищеДополнительнойИнформации.Реквизиты.Найти("ВидДанных")
                s_name = str(c_v8.Метаданные.НайтиПоТипу(c_attr.Тип.Типы().Получить(0)).Имя)
            except Exception as e:  # noqa: BLE001
                log_sys(f"Enum of ВидДанных not found via metadata ({e}); trying '{s_name}'", 1)
            try:
                c_mgr = getattr(c_v8.Enums, s_name)
                getattr(c_mgr, self.IMAGE_KIND)
            except Exception as e:
                raise OneCError(f"Не вдалося знайти значення «{self.IMAGE_KIND}» перелічення виду даних сховища ({s_name}): {e}") from e
            self._refs["kind_mgr"] = c_mgr
        return self._refs["kind_mgr"]

    def set_image_kind(self, s_imageUuidIn: str, b_imageIn: bool) -> None:
        """ВидДанных of a storage item: «Изображение» (True) or empty (False)."""
        c_mgr = self._image_kind_mgr()
        c_obj = self.ref("image", s_imageUuidIn).GetObject()
        c_obj.ВидДанных = getattr(c_mgr, self.IMAGE_KIND) if b_imageIn else c_mgr.EmptyRef()
        self.conn.com_write(c_obj, "зображення (вид даних)")

    def set_image_title(self, s_imageUuidIn: str, s_titleIn: str) -> None:
        """Наименование of a storage item (the «Описание изображения» column of the card's picture list)."""
        c_obj = self.ref("image", s_imageUuidIn).GetObject()
        c_obj.Наименование = s_titleIn
        self.conn.com_write(c_obj, "зображення (найменування)")

    def main_image(self, s_cardUuidIn: str):
        """The card's main image as image_info, or None when there is none."""
        l_rows = self._q("SELECT ОсновноеИзображение AS imgRef FROM Справочник.Номенклатура WHERE Ссылка = &R", {"R": self.ref("nomenclature", s_cardUuidIn)}, 1)
        s_img = l_rows[0].get("imgRef", "") if l_rows else ""
        return self.image_info(s_img) if s_img else None

    def _new_storage(self, s_pathIn: str, s_modeIn: str = ""):
        """ValueStorage with the file as Картинка (what the 1C card form assigns to ЭлементыФормы.ОсновноеИзображение.Картинка) or as ДвоичныеДанные."""
        s_mode = s_modeIn or getattr(self.conn, "catalog_image_storage", "picture")
        try:
            c_val = self.c_v8.NewObject("Picture" if s_mode == "picture" else "BinaryData", s_pathIn)
        except Exception as e:
            raise OneCError(f"Не вдалося створити {'Картинка' if s_mode == 'picture' else 'ДвоичныеДанные'} з файла: {e}") from e
        return self.c_v8.NewObject("ValueStorage", c_val)

    def image_storage_type(self, s_imageUuidIn: str):
        """('picture' | 'binary' | 'empty' | 'unknown', raw type name) of what the storage item holds in Хранилище."""
        c_val = self.ref("image", s_imageUuidIn).Хранилище.Get()
        if c_val is None:
            return "empty", ""
        try:        # by the type name, when the connector exposes the type functions
            s_raw = str(self.c_v8.String(type_of(self.c_v8, c_val)))
            s_low = s_raw.lower()
            if "картин" in s_low or "picture" in s_low:
                return "picture", s_raw
            if "двоич" in s_low or "binary" in s_low:
                return "binary", s_raw
        except Exception as e:  # noqa: BLE001
            log_sys(f"Type of the stored value is not readable by name ({e}); probing its members", 2)
        # otherwise by what the object can do: Картинка has format/size in pixels/GetBinaryData, ДвоичныеДанные only Размер
        l_pic = has_member(c_val, "GetBinaryData", "ПолучитьДвоичныеДанные", "Format", "Формат", "Width", "Ширина", "Height", "Высота")
        if l_pic:
            return "picture", "members: " + ", ".join(l_pic)
        l_bin = has_member(c_val, "Size", "Размер")
        return ("binary", "members: " + ", ".join(l_bin)) if l_bin else ("unknown", "")

    def convert_image_storage(self, s_imageUuidIn: str, s_toIn: str) -> None:
        """Rewrites the storage item's content as 'picture' or 'binary' (same bytes, other 1C type)."""
        import os
        import tempfile
        c_obj = self.ref("image", s_imageUuidIn).GetObject()
        c_val = c_obj.Хранилище.Get()
        if c_val is None:
            raise OneCError("У файла порожнє сховище, конвертувати нічого.")
        n_fd, s_tmp = tempfile.mkstemp()
        os.close(n_fd)
        try:
            c_val.Write(s_tmp)
            c_obj.Хранилище = self._new_storage(s_tmp, s_toIn)
            self.conn.com_write(c_obj, "зображення (тип збереженого значення)")
        finally:
            try:
                os.remove(s_tmp)
            except OSError:
                pass

    def create_image(self, s_cardUuidIn: str, s_fileNameIn: str, b_dataIn: bytes, s_titleIn: str = "") -> dict:
        """Stores the bytes as a new storage item owned by the card (not yet the main image). Наименование = s_titleIn (the running number
        1C shows in the picture list; the file name when empty), ИмяФайла = s_fileNameIn."""
        import os
        import tempfile
        c_img = self.c_v8.Catalogs.ХранилищеДополнительнойИнформации.CreateItem()
        c_img.Объект = self.ref("nomenclature", s_cardUuidIn)
        c_img.Наименование = s_titleIn or s_fileNameIn
        c_img.ИмяФайла = s_fileNameIn
        c_img.ВидДанных = getattr(self._image_kind_mgr(), self.IMAGE_KIND)
        n_fd, s_tmp = tempfile.mkstemp(suffix=os.path.splitext(s_fileNameIn)[1])
        try:
            with os.fdopen(n_fd, "wb") as f:
                f.write(b_dataIn)
            c_img.Хранилище = self._new_storage(s_tmp)
            self.conn.com_write(c_img, f"зображення '{s_fileNameIn}'")
        finally:
            try:
                os.remove(s_tmp)
            except OSError:
                pass
        return {"uuid": uuid_of(self.c_v8, c_img.Ссылка), "name": s_titleIn or s_fileNameIn, "file_name": s_fileNameIn, "owner_uuid": s_cardUuidIn, "deleted": False,
                "kind": self.IMAGE_KIND}

    def set_main_image(self, s_cardUuidIn: str, s_imageUuidIn: str) -> None:
        """Makes the storage item the card's main image ('' = clears it)."""
        c_obj = self.ref("nomenclature", s_cardUuidIn).GetObject()
        c_obj.ОсновноеИзображение = (self.ref("image", s_imageUuidIn) if s_imageUuidIn
                                     else self.c_v8.Catalogs.ХранилищеДополнительнойИнформации.EmptyRef())
        self.conn.com_write(c_obj, "товар (головне зображення)")

    # ---- property <-> group assignment (register is NOT in the metadata dump: probed at run time) ----
    def assignment_schema(self) -> dict:
        """Reads the register's real dimension/resource names. Raises OneCError (with the names found) when the
        configured ones (Connection.catalog_assignment_register) are not there, so nothing is written blindly."""
        d_cfg = self.conn.catalog_assignment_register
        try:
            c_md = getattr(self.c_v8.Метаданные.РегистрыСведений, d_cfg["name"])
            l_dims = [str(c_md.Измерения.Получить(i).Имя) for i in range(c_md.Измерения.Количество())]
            l_res = [str(c_md.Ресурсы.Получить(i).Имя) for i in range(c_md.Ресурсы.Количество())]
        except Exception as e:
            raise OneCError(f"Регістр відомостей '{d_cfg['name']}' не знайдено в метаданих бази: {e}") from e
        if d_cfg["property"] not in l_dims or d_cfg["object"] not in l_dims:
            raise OneCError(f"Регістр '{d_cfg['name']}' має виміри {l_dims} і ресурси {l_res}, а очікувались '{d_cfg['property']}' і "
                            f"'{d_cfg['object']}'. Задайте Connection.catalog_assignment_register (ONEC_ASSIGN_REGISTER_*) під цю базу.")
        return {"name": d_cfg["name"], "dimensions": l_dims, "resources": l_res}

    def assignment_groups(self, s_propUuidIn: str) -> list:
        d_cfg = self.conn.catalog_assignment_register
        self.assignment_schema()
        l_rows = self._q(f"SELECT Р.{d_cfg['object']} AS objRef FROM РегистрСведений.{d_cfg['name']} AS Р WHERE Р.{d_cfg['property']} = &P",
                         {"P": self.ref("property", s_propUuidIn)})
        return [r["objRef"] for r in l_rows if r.get("objRef")]

    def set_assignment(self, s_propUuidIn: str, s_groupUuidIn: str, b_onIn: bool) -> None:
        d_cfg = self.conn.catalog_assignment_register
        self.assignment_schema()
        c_set = getattr(self.c_v8.InformationRegisters, d_cfg["name"]).CreateRecordSet()
        getattr(c_set.Filter, d_cfg["property"]).Set(self.ref("property", s_propUuidIn))
        getattr(c_set.Filter, d_cfg["object"]).Set(self.ref("nomenclature", s_groupUuidIn))
        c_set.Read()
        if b_onIn:
            if c_set.Count() == 0:
                c_rec = c_set.Add()
                setattr(c_rec, d_cfg["property"], self.ref("property", s_propUuidIn))
                setattr(c_rec, d_cfg["object"], self.ref("nomenclature", s_groupUuidIn))
        else:
            c_set.Clear()
        c_set.Write(True)
        log_sys(f"Assignment {'added' if b_onIn else 'removed'}: property {s_propUuidIn} / group {s_groupUuidIn}")
