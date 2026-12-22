"""Data structures (DTOs) of the library.

2.0: plain dataclasses with clean field names (`name`, `article`, `price_retail`, `varieties`, ...).
The pre-2.0 Hungarian names keep working for one more release:
  * attributes: `item.s_name`, `variety.c_priceRetail`, `nomenclature.l_variety`, ...  (read and write)
  * constructor keywords: `Nomenclature(s_nameIn=..., l_varietyIn=...)`, `Price(n_value=..., s_type=...)`, ...
Positional argument order is the same as in 1.x. DTOs compare and hash by identity (as in 1.x).
"""
import warnings
from dataclasses import dataclass, field, fields
from datetime import date, datetime
from typing import Any, Optional


def _plain(c_valueIn):
    """JSON-safe copy of a DTO value: DTOs -> to_dict(), dates -> ISO strings, containers recursively.
    COM objects (anything else that is not a basic type) are dropped as None."""
    if c_valueIn is None or isinstance(c_valueIn, (bool, int, float, str)):
        return c_valueIn
    if isinstance(c_valueIn, (datetime, date)):
        return c_valueIn.isoformat()
    if hasattr(c_valueIn, "to_dict"):
        return c_valueIn.to_dict()
    if isinstance(c_valueIn, dict):
        return {str(k): _plain(v) for k, v in c_valueIn.items()}
    if isinstance(c_valueIn, (list, tuple, set)):
        return [_plain(v) for v in c_valueIn]
    return None


def _to_dict(self) -> dict:
    return {f.name: _plain(getattr(self, f.name)) for f in fields(self) if f.metadata.get("export", True)}


def _make_alias(s_newIn: str):
    return property(lambda self: getattr(self, s_newIn), lambda self, v: setattr(self, s_newIn, v))


def dto(l_legacyIn=()):
    """Class decorator: dataclass(eq=False) + `to_dict()` + legacy aliases.
    l_legacyIn: (new_name, old_attribute, old_ctor_keyword_or_None) triples."""
    def deco(cls):
        cls = dataclass(eq=False)(cls)
        d_kw = {}
        for s_new, s_oldAttr, s_oldKw in l_legacyIn:
            if s_oldAttr and not hasattr(cls, s_oldAttr):
                setattr(cls, s_oldAttr, _make_alias(s_new))
            if s_oldKw:
                d_kw[s_oldKw] = s_new
        fn_init = cls.__init__

        def __init__(self, *args, **kwargs):
            for s_old, s_new in d_kw.items():
                if s_old in kwargs:
                    if s_new in kwargs:
                        raise TypeError(f"{cls.__name__}: both '{s_new}' and legacy '{s_old}' were given")
                    kwargs[s_new] = kwargs.pop(s_old)
            fn_init(self, *args, **kwargs)
        __init__.__doc__ = fn_init.__doc__
        cls.__init__ = __init__
        cls.to_dict = _to_dict
        cls._LEGACY_KW = d_kw
        return cls
    return deco


@dto([("value", "n_value", "n_value"), ("assigned", "dt_assigned", "dt_assigned"), ("type", "s_type", "s_type")])
class Price:
    value: float
    assigned: Optional[datetime] = None
    type: str = ""          # 1C price type name, e.g. "Розничная", "Оптовая", "Закупочная"

    def __post_init__(self):
        self.value = float(self.value)

    def __repr__(self):
        s_date = self.assigned.strftime("%d.%m.%Y") if self.assigned else "None"
        return f"Price({self.value}, date={s_date}, type='{self.type}')"


@dto([("name", "s_name", "s_nameIn"), ("value", "s_value", "s_valueIn")])
class Characteristic:
    name: str
    value: str


@dto([("name", "s_name", "s_nameIn"), ("value", "s_value", "s_valueIn")])
class Property:
    name: str
    value: str

    def __repr__(self):
        return f"Property(name='{self.name}', value='{self.value}')"


@dto([("price_retail", "c_priceRetail", "c_priceRetailIn"), ("price_opt", "c_priceOpt", "c_priceOptIn"),
      ("count", "d_count", "d_countIn"), ("characteristics", "l_characteristics", "l_characteristicsIn"),
      ("price_purchase", "c_pricePurchase", "c_pricePurchaseIn"), ("char_uuid", "s_char_uuid", "s_char_uuidIn")])
class Variety:
    price_retail: Optional[Price]
    price_opt: Optional[Price]
    count: dict                      # {"Warehouse name": quantity}
    characteristics: list
    price_purchase: Optional[Price] = None
    char_uuid: str = ""

    def __post_init__(self):
        if self.price_purchase is None:
            self.price_purchase = Price(0.0, type="Закупочная")


@dto([("name", "s_name", "s_nameIn"), ("article", "s_article", "s_articleIn"), ("varieties", "l_variety", "l_varietyIn"),
      ("description", "s_description", "s_descriptionIn"), ("unit", "s_unit", "s_unitIn"),
      ("parent_uuid", "s_parent_uuid", "s_parent_uuidIn"), ("uuid", "s_uuid", "s_uuidIn"), ("code", "s_code", "s_codeIn"),
      ("images", "l_images", "l_imagesIn"), ("last_arrival", "dt_last_arrival", "dt_last_arrivalIn"),
      ("properties", "l_properties", "l_propertiesIn"), ("full_name", "s_full_name", "s_full_nameIn"),
      ("group_name", "s_group_name", "s_group_nameIn"), ("kind", "s_kind", "s_kindIn"),
      ("vat_rate", "s_vat_rate", "s_vat_rateIn"), ("category", "s_category", "s_categoryIn")])
class Nomenclature:
    name: str
    article: str
    varieties: list
    description: str = ""
    unit: str = "шт."
    parent_uuid: str = ""
    uuid: str = ""
    code: str = ""
    images: Optional[list] = None
    last_arrival: Optional[datetime] = None
    properties: Optional[list] = None
    # used by NomenclatureManager.create(): the group comes from parent_uuid first, then from group_name
    full_name: str = ""
    group_name: str = ""
    kind: str = ""
    vat_rate: str = ""
    category: str = ""

    def __post_init__(self):
        if self.images is None:
            self.images = []
        if self.properties is None:
            self.properties = []


@dto([("name", "s_name", "s_groupNameIn"), ("nomenclatures", "l_nomenclatures", "l_nomenclaturesIn"),
      ("sub_groups", "l_subGroups", "l_subGroupsIn"), ("ref", "c_ref", "c_refIn"),
      ("code", "s_code", "s_codeIn"), ("uuid", "s_uuid", "s_uuidIn")])
class Group:
    name: str
    nomenclatures: Optional[list] = None
    sub_groups: Optional[list] = None
    ref: Any = field(default=None, metadata={"export": False})   # COM reference, never exported
    code: Optional[str] = None
    uuid: Optional[str] = None

    def __post_init__(self):
        if self.sub_groups is None:
            self.sub_groups = []
        if self.nomenclatures is None:
            self.nomenclatures = []


@dto([("name", "s_name", "s_categoryNameIn"), ("nomenclatures", "l_nomenclatures", "l_nomenclaturesIn"),
      ("ref", "c_ref", "c_refIn"), ("code", "s_code", "s_codeIn"), ("uuid", "s_uuid", "s_uuidIn")])
class Category:
    name: str
    nomenclatures: Optional[list] = None
    ref: Any = field(default=None, metadata={"export": False})
    code: Optional[str] = None
    uuid: Optional[str] = None

    def __post_init__(self):
        if self.nomenclatures is None:
            self.nomenclatures = []


@dto([("id", "s_customerId", "s_customerIdIn"), ("name", "s_customerName", "s_customerNameIn"),
      ("surname", "s_customerSurname", "s_customerSurnameIn"), ("patronymic", "s_customerPatronymic", "s_customerPatronymicIn"),
      ("phone", "s_customerPhone", "s_customerPhoneIn"), ("address", "s_customerAddress", "s_customerAddressIn"),
      ("code", "s_customerCode", "s_customerCodeIn"), ("role", "s_role", "s_roleIn")])
class Customer:
    id: str
    name: str = ""
    surname: str = ""
    patronymic: str = ""
    phone: str = ""
    address: str = ""
    code: str = ""
    role: str = ""


@dto([("product_code", "s_productCode", "s_productCodeIn"), ("variety", "c_variety", "c_varietyIn"),
      ("count", "n_productCount", "n_productCountIn"), ("product_name", "s_productName", "s_productNameIn")])
class OrderItem:
    product_code: str
    variety: Optional[Variety] = None
    count: int = 1
    product_name: str = ""


@dto([("customer", "c_orderCustomer", "c_orderCustomerIn"), ("items", "l_orderItemsList", "l_orderItemsListIn"),
      ("number", "n_orderCode", "n_orderCodeIn"), ("price_type", "s_price_type", "s_price_typeIn"),
      ("comment", "s_comment", "s_commentIn"), ("date", "dt_date", "dt_dateIn"), ("uuid", "s_uuid", "s_uuidIn"),
      ("ttn", "s_TTN", None), ("status", "s_status", None)])
class Order:
    customer: Optional[Customer] = None
    items: Optional[list] = None
    number: Any = 0                  # 1C document number
    price_type: str = ""
    comment: str = ""
    date: Optional[datetime] = None
    uuid: str = ""
    ttn: str = ""
    status: str = ""
    date_text: str = ""              # "HH:MM DD.MM.YYYY"; filled from `date` when given

    def __post_init__(self):
        if self.items is None:
            self.items = []
        if not self.date_text and self.date:
            self.date_text = self.date.strftime("%H:%M %d.%m.%Y")

    @property
    def s_date(self) -> str:
        """Legacy: the creation time as text; falls back to 'now' when no date was set (1.x behaviour)."""
        return self.date_text or datetime.now().strftime("%H:%M %d.%m.%Y")

    @s_date.setter
    def s_date(self, s_valueIn: str):
        self.date_text = s_valueIn


@dto([("name", "s_name", "s_nameIn"), ("document_number", "s_document_number", "s_document_numberIn"),
      ("discount_type_code", "s_discount_type_code", "s_discount_type_codeIn"),
      ("discount_percent", "n_discount_percent", "n_discount_percentIn"),
      ("nomenclatures", "l_nomenclatures", "l_nomenclaturesIn")])
class DiscountGroup:
    name: str
    document_number: str
    discount_type_code: str
    discount_percent: float
    nomenclatures: list

    def __post_init__(self):
        self.discount_percent = float(self.discount_percent)


@dto([("action", "s_action", "s_action"), ("dry_run", "b_dry_run", "b_dry_run"), ("fields", "d_fields", "d_fields"),
      ("resolved", "d_resolved", "d_resolved"), ("errors", "l_errors", "l_errors"), ("warnings", "l_warnings", "l_warnings"),
      ("uuid", "s_uuid", "s_uuid"), ("code", "s_code", "s_code"), ("number", "s_number", "s_number"),
      ("posted", "b_posted", "b_posted")])
class WriteResult:
    """Outcome of a write method (or its dry run). JSON-friendly via to_dict()."""
    action: str
    dry_run: bool = False
    fields: dict = field(default_factory=dict)      # what is/would be written (or diff {field: {"was", "now"}})
    resolved: dict = field(default_factory=dict)    # found 1C objects: {what: presentation/uuid}
    errors: list = field(default_factory=list)      # validation errors (dry run returns them, a real run raises)
    warnings: list = field(default_factory=list)
    uuid: str = ""
    code: str = ""
    number: str = ""
    posted: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def b_ok(self) -> bool:
        return self.ok
