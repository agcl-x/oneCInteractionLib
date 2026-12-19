from dataclasses import dataclass, field, asdict
from datetime import date, datetime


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


class _DTO:
    """to_dict() with clean field names (no s_/c_/l_ prefixes). _FIELDS maps clean name -> attribute.
    COM references (c_ref) are never exported."""
    _FIELDS = ()

    def to_dict(self) -> dict:
        return {s_key: _plain(getattr(self, s_attr, None)) for s_key, s_attr in self._FIELDS}


class Nomenclature(_DTO):
    _FIELDS = (('name', 's_name'), ('article', 's_article'), ('code', 's_code'), ('uuid', 's_uuid'), ('description', 's_description'), ('full_name', 's_full_name'), ('unit', 's_unit'), ('parent_uuid', 's_parent_uuid'), ('group_name', 's_group_name'), ('kind', 's_kind'), ('vat_rate', 's_vat_rate'), ('category', 's_category'), ('varieties', 'l_variety'), ('images', 'l_images'), ('last_arrival', 'dt_last_arrival'), ('properties', 'l_properties'))

    def __init__(
        self,
        s_nameIn: str,
        s_articleIn: str,
        l_varietyIn: list,
        s_descriptionIn: str = "",
        s_unitIn: str = "шт.",
        s_parent_uuidIn: str = "",
        s_uuidIn: str = "",
        s_codeIn: str = "",
        l_imagesIn: list = None,
        dt_last_arrivalIn: datetime = None,
        l_propertiesIn: list = None,
        s_full_nameIn: str = "",
        s_group_nameIn: str = "",
        s_kindIn: str = "",
        s_vat_rateIn: str = "",
        s_categoryIn: str = ""
    ):
        # s_full_name/s_group_name/s_kind/s_vat_rate/s_category are used by NomenclatureManager.create();
        # the group is taken from s_parent_uuid first, then from s_group_name.
        self.s_full_name = s_full_nameIn
        self.s_group_name = s_group_nameIn
        self.s_kind = s_kindIn
        self.s_vat_rate = s_vat_rateIn
        self.s_category = s_categoryIn
        self.s_name = s_nameIn
        self.s_article = s_articleIn
        self.s_description = s_descriptionIn
        self.l_variety = l_varietyIn
        self.s_unit = s_unitIn
        self.s_parent_uuid = s_parent_uuidIn
        self.s_uuid = s_uuidIn
        self.s_code = s_codeIn
        self.l_images = l_imagesIn if l_imagesIn is not None else []
        self.dt_last_arrival = dt_last_arrivalIn
        self.l_properties = l_propertiesIn if l_propertiesIn is not None else []

class Price(_DTO):
    _FIELDS = (('value', 'n_value'), ('assigned', 'dt_assigned'), ('type', 's_type'))

    def __init__(self, n_value: float, dt_assigned: datetime = None, s_type: str = ""):
        self.n_value = float(n_value)
        self.dt_assigned = dt_assigned  # datetime object
        self.s_type = s_type            # Russian name, e.g. "Розничная", "Оптовая", "Закупочная"

    def __repr__(self):
        s_date = self.dt_assigned.strftime("%d.%m.%Y") if self.dt_assigned else "None"
        return f"Price({self.n_value}, date={s_date}, type='{self.s_type}')"

class Variety(_DTO):
    _FIELDS = (('char_uuid', 's_char_uuid'), ('characteristics', 'l_characteristics'), ('price_retail', 'c_priceRetail'), ('price_opt', 'c_priceOpt'), ('price_purchase', 'c_pricePurchase'), ('count', 'd_count'))

    def __init__(
        self,
        c_priceRetailIn: Price,
        c_priceOptIn: Price,
        d_countIn: dict,
        l_characteristicsIn: list,
        c_pricePurchaseIn: Price = None,
        s_char_uuidIn: str = ""
    ):
        self.c_priceRetail = c_priceRetailIn
        self.c_priceOpt = c_priceOptIn
        self.c_pricePurchase = c_pricePurchaseIn if c_pricePurchaseIn is not None else Price(0.0, s_type="Закупочная")
        self.d_count = d_countIn
        self.l_characteristics = l_characteristicsIn
        self.s_char_uuid = s_char_uuidIn

class Characteristic(_DTO):
    _FIELDS = (('name', 's_name'), ('value', 's_value'))

    def __init__(self, s_nameIn: str, s_valueIn: str):
        self.s_name = s_nameIn
        self.s_value = s_valueIn

class Property(_DTO):
    _FIELDS = (('name', 's_name'), ('value', 's_value'))

    def __init__(self, s_nameIn: str, s_valueIn: str):
        self.s_name = s_nameIn
        self.s_value = s_valueIn

    def __repr__(self):
        return f"Property(name='{self.s_name}', value='{self.s_value}')"

class Group(_DTO):
    _FIELDS = (('name', 's_name'), ('code', 's_code'), ('uuid', 's_uuid'), ('sub_groups', 'l_subGroups'), ('nomenclatures', 'l_nomenclatures'))

    def __init__(
        self,
        s_groupNameIn: str,
        l_nomenclaturesIn: list = None,
        l_subGroupsIn: list = None,
        c_refIn = None,
        s_codeIn: str = None,
        s_uuidIn: str = None
    ):
        self.s_name = s_groupNameIn
        self.l_subGroups = l_subGroupsIn if l_subGroupsIn is not None else []
        self.l_nomenclatures = l_nomenclaturesIn if l_nomenclaturesIn is not None else []
        self.c_ref = c_refIn
        self.s_code = s_codeIn
        self.s_uuid = s_uuidIn

class Category(_DTO):
    _FIELDS = (('name', 's_name'), ('code', 's_code'), ('uuid', 's_uuid'), ('nomenclatures', 'l_nomenclatures'))

    def __init__(
        self,
        s_categoryNameIn: str,
        l_nomenclaturesIn: list = None,
        c_refIn = None,
        s_codeIn: str = None,
        s_uuidIn: str = None
    ):
        self.s_name = s_categoryNameIn
        self.l_nomenclatures = l_nomenclaturesIn if l_nomenclaturesIn is not None else []
        self.c_ref = c_refIn
        self.s_code = s_codeIn
        self.s_uuid = s_uuidIn

class Customer(_DTO):
    _FIELDS = (('id', 's_customerId'), ('name', 's_customerName'), ('surname', 's_customerSurname'), ('patronymic', 's_customerPatronymic'), ('phone', 's_customerPhone'), ('address', 's_customerAddress'), ('code', 's_customerCode'), ('role', 's_role'))

    def __init__(
        self,
        s_customerIdIn: str,
        s_customerNameIn: str = "",
        s_customerSurnameIn: str = "",
        s_customerPatronymicIn: str = "",
        s_customerPhoneIn: str = "",
        s_customerAddressIn: str = "",
        s_customerCodeIn: str = "",
        s_roleIn: str = ""
    ):
        self.s_customerId = s_customerIdIn
        self.s_customerName = s_customerNameIn
        self.s_customerSurname = s_customerSurnameIn
        self.s_customerPatronymic = s_customerPatronymicIn
        self.s_customerPhone = s_customerPhoneIn
        self.s_customerAddress = s_customerAddressIn
        self.s_customerCode = s_customerCodeIn
        self.s_role = s_roleIn

class OrderItem(_DTO):
    _FIELDS = (('product_code', 's_productCode'), ('product_name', 's_productName'), ('count', 'n_productCount'), ('variety', 'c_variety'))

    def __init__(
        self,
        s_productCodeIn: str,
        c_varietyIn: Variety = None,
        n_productCountIn: int = 1,
        s_productNameIn: str = ""
    ):
        self.s_productCode = s_productCodeIn
        self.c_variety = c_varietyIn
        self.n_productCount = n_productCountIn
        self.s_productName = s_productNameIn


class Order(_DTO):
    _FIELDS = (('number', 'n_orderCode'), ('uuid', 's_uuid'), ('date', 'dt_date'), ('date_text', 's_date'), ('customer', 'c_orderCustomer'), ('items', 'l_orderItemsList'), ('price_type', 's_price_type'), ('comment', 's_comment'), ('ttn', 's_TTN'), ('status', 's_status'))

    def __init__(
        self,
        c_orderCustomerIn: Customer = None,
        l_orderItemsListIn: list = None,
        n_orderCodeIn: int = 0,
        s_price_typeIn: str = "",
        s_commentIn: str = "",
        dt_dateIn: datetime = None,
        s_uuidIn: str = ""
    ):
        self.c_orderCustomer = c_orderCustomerIn
        self.l_orderItemsList = l_orderItemsListIn if l_orderItemsListIn is not None else []
        self.s_TTN = ""
        self.s_status = ""
        self.dt_date = dt_dateIn
        self.s_date = dt_dateIn.strftime("%H:%M %d.%m.%Y") if dt_dateIn else datetime.now().strftime("%H:%M %d.%m.%Y")
        self.n_orderCode = n_orderCodeIn
        self.s_price_type = s_price_typeIn
        self.s_comment = s_commentIn
        self.s_uuid = s_uuidIn


class DiscountGroup(_DTO):
    _FIELDS = (('name', 's_name'), ('document_number', 's_document_number'), ('discount_type_code', 's_discount_type_code'), ('discount_percent', 'n_discount_percent'), ('nomenclatures', 'l_nomenclatures'))

    def __init__(
        self,
        s_nameIn: str,
        s_document_numberIn: str,
        s_discount_type_codeIn: str,
        n_discount_percentIn: float,
        l_nomenclaturesIn: list
    ):
        self.s_name = s_nameIn
        self.s_document_number = s_document_numberIn
        self.s_discount_type_code = s_discount_type_codeIn
        self.n_discount_percent = float(n_discount_percentIn)
        self.l_nomenclatures = l_nomenclaturesIn


@dataclass
class WriteResult:
    """Outcome of a write method (or its dry run). JSON-friendly via to_dict()."""
    s_action: str
    b_dry_run: bool = False
    d_fields: dict = field(default_factory=dict)      # what is/would be written (or diff {field: {"was", "now"}})
    d_resolved: dict = field(default_factory=dict)    # found 1C objects: {what: presentation/uuid}
    l_errors: list = field(default_factory=list)      # validation errors (dry run returns them, a real run raises)
    l_warnings: list = field(default_factory=list)
    s_uuid: str = ""
    s_code: str = ""
    s_number: str = ""
    b_posted: bool = False

    @property
    def b_ok(self) -> bool:
        return not self.l_errors

    def to_dict(self) -> dict:
        return asdict(self)
