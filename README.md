# 1C Interaction Library (`oneCInteraction`)

A modular Python library for interacting with «1C:Enterprise» databases via a COM connection (`V83.COMConnector`). It enables seamless integration of 1C with websites, Telegram bots, or other external services.

## Features
- **Full COM Connection Support** via `win32com` for both file-based and client-server databases.
- **Nomenclature and Categories Management**: retrieve group trees, batch load products, prices, and stock balances across warehouses.
- **Product Characteristics**: read variant properties from information registers or parse text descriptions.
- **Product Properties (Metadata)**: read and write general metadata (properties) of Nomenclature items to/from information registers.
- **Images**: download product images directly from the 1C database to the local disk.
- **Order Management**: create customer orders, track statuses, and update document comments with customer contact details.
- **Smart Logging**: automatically creates log files in the directory of the host project importing the library.

---

## Installation

This library requires Python 3.10+ and a Windows operating system with the 1C:Enterprise 8.3 platform installed and the `pywin32` package.

Install the package:
```bash
pip install oneCInteraction.
```

---

## Architecture Overview

The library is built on the principle of composition: the main `Connection` class initializes the COM connection and hosts specialized managers:
- `Connection.nomenclature` (`NomenclatureManager`) — manages products and images.
- `Connection.groups` (`GroupsManager`) — manages group hierarchy.
- `Connection.categories` (`CategoriesManager`) — manages nomenclature categories.
- `Connection.characteristics` (`CharacteristicsManager`) — reads properties of product variants.
- `Connection.orders` (`OrdersManager`) — handles creation and updates of customer orders.
- `Connection.customers` (`CustomersManager`) — manages customers/counterparties.
- `Connection.discounts` (`DiscountsManager`) — manages discount groups and active nomenclature discounts.
- `Connection.properties` (`PropertiesManager`) — manages reading and writing general product properties.

---

## Detailed Class and Function Reference

### 1. Main Class `Connection`
The `Connection` class (located in [connection.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/connection.py)) manages the COM connection to 1C and holds general settings. It supports both **file-based databases** and **client-server databases** (1C:Enterprise server cluster).

#### Constructor:
```python
def __init__(
    self,
    s_oneCDatabasePathIn: Optional[str] = None,
    s_usernameIn: str = "",
    s_passwordIn: str = "",
    s_serverIn: Optional[str] = None,
    s_databaseNameIn: Optional[str] = None
)
```
- `s_oneCDatabasePathIn` (str, optional): Absolute path to the file-based 1C database on disk (for file databases).
- `s_usernameIn` (str): 1C username.
- `s_passwordIn` (str): 1C password.
- `s_serverIn` (str, optional): 1C server cluster address/name (for client-server databases, e.g. `"srv"` or `"srv:1541"`).
- `s_databaseNameIn` (str, optional): Infobase name on the 1C server cluster (e.g. `"sportmaydan"`).

> [!NOTE]
> Provide either `s_oneCDatabasePathIn` (for file-based databases) or both `s_serverIn` and `s_databaseNameIn` (for server-based databases). If invalid or conflicting parameters are passed, a `ValueError` is raised.

#### Factory Methods:
- `Connection.create_file(s_databasePathIn: str, s_usernameIn: str = "", s_passwordIn: str = "") -> Connection`
  Creates a Connection instance configured for a local/network file-based database.
- `Connection.create_server(s_serverIn: str, s_databaseNameIn: str, s_usernameIn: str = "", s_passwordIn: str = "") -> Connection`
  Creates a Connection instance configured for a 1C:Enterprise server cluster database.

#### Example Initializations:
```python
# File-based database
conn_file = Connection.create_file(r"C:\1C_Bases\ShopDB", "admin", "secure_password")

# Server-based database (Кластер серверів: srv, Ім'я бази: sportmaydan)
conn_server = Connection.create_server("srv", "sportmaydan", "admin", "secure_password")
```

#### Key Attributes:
- `s_warehouse_code` (str): 1C warehouse code for new orders.
- `s_organisation_code` (str): 1C organization code for new orders.
- `sl_price_types` (list): List of price type names to cache automatically (defaults to `["Розничная", "Оптовая", "Закупочная"]`).
- `s_connection_string` (str): Constructed 1C COM connection string (`File=...` or `Srvr=...;Ref=...`).
- `s_prog_id` (str): ProgID of the COM connector (defaults to `"V83.COMConnector"`).
- `c_v8`: The active 1C COM connection object (equals `None` if not connected).
- `s_last_error` (str): Detailed, human-readable error description if connection fails.

#### Methods:
- `initiate_connection() -> None`: Establishes the COM connection to 1C using `s_prog_id` (`V83.COMConnector`), logs detailed diagnostics on failure, and caches price type references.
- `close_connection() -> None`: Closes the connection and releases COM resources.
- `get_price_type_ref(s_nameIn: str)`: Returns the 1C COM reference for a price type by its name.

---

### 2. Data Structures (`structures.py`)
All data models are defined in [structures.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/structures.py).

#### `Nomenclature`
Represents a product.
- `s_name` (str): Product name.
- `s_article` (str): Product article (SKU).
- `s_description` (str): Product description.
- `l_variety` (list of `Variety`): List of available variants/characteristics of the product.
- `s_unit` (str): Unit of measurement (defaults to `"шт."`).
- `s_parent_uuid` (str): UUID of the parent group/category.
- `s_uuid` (str): Unique identifier (UUID) of the product in 1C.
- `s_code` (str): 1C product code.
- `l_images` (list): List of image UUIDs associated with the product in 1C.
- `dt_last_arrival` (datetime): Date of the last physical arrival of the product to the warehouse from 1C.
- `l_properties` (list of `Property`): List of general properties (metadata) of the product.

#### `Price`
Represents a price with its value, assignment date, and type.
- `n_value` (float): Price value.
- `dt_assigned` (datetime): Date and time when the price was set in 1C.
- `s_type` (str): Price type name in Russian (e.g. `"Розничная"`, `"Оптовая"`, `"Закупочная"`).

#### `Variety`
Represents a product variant with specific prices and stock levels.
- `c_priceRetail` (`Price`): Retail price object for the variant.
- `c_priceOpt` (`Price`): Wholesale price object for the variant.
- `c_pricePurchase` (`Price`): Purchase price object for the variant.
- `d_count` (dict): Stock balances by warehouse in the format `{"Warehouse Name": quantity}`.
- `l_characteristics` (list of `Characteristic`): List of characteristics for the variant.

#### `Characteristic`
A key-value pair for a variant property.
- `s_name` (str): Property name (e.g., `"Color"`).
- `s_value` (str): Property value (e.g., `"Red"`).

#### `Property`
A key-value pair for a product property (metadata).
- `s_name` (str): Property name (e.g., `"Material"`).
- `s_value` (str): Property value (e.g., `"Cotton"`).

#### `Group`
A product group (category).
- `s_name` (str): Group name.
- `l_subGroups` (list of `Group`): List of subgroups.
- `l_nomenclatures` (list of `Nomenclature`): List of products inside the group.
- `c_ref`: COM reference to the group in 1C.
- `s_code` (str): 1C group code.
- `s_uuid` (str): UUID of the group in 1C.

#### `Category`
Represents a nomenclature category (e.g. `ВидНоменклатуры` / `КатегорияНоменклатуры`).
- `s_name` (str): Category name.
- `l_nomenclatures` (list of `Nomenclature`): List of products inside the category.
- `c_ref`: COM reference to the category in 1C.
- `s_code` (str): 1C category code.
- `s_uuid` (str): UUID of the category in 1C.

#### `Customer`
Information about the buyer.
- `s_customerId` (str): Unique customer identifier (e.g., Telegram ID).
- `s_customerName` (str): First name.
- `s_customerSurname` (str): Last name/surname.
- `s_customerPatronymic` (str): Patronymic name.
- `s_customerPhone` (str): Phone number.
- `s_customerAddress` (str): Delivery address.
- `s_customerCode` (str): Corresponding 1C counterparty code.

#### `OrderItem`
An item in the order.
- `s_productCode` (str): Product 1C code.
- `c_variety` (`Variety`): Selected variant/characteristic object (if any).
- `n_productCount` (int): Quantity of items.

#### `Order`
A buyer's order.
- `c_orderCustomer` (`Customer`): Customer details object.
- `l_orderItemsList` (list of `OrderItem`): List of ordered items.
- `s_TTN` (str): Waybill number (TTN).
- `s_status` (str): Status of the order in 1C.
- `s_date` (str): Order creation date (automatically generated).
- `n_orderCode` (str / int): Order number in 1C.
- `s_price_type` (str): Price type name used for the order (e.g. `"Розничная"`, `"Оптовая"`, `"Закупочная"`).
- `s_comment` (str): Additional comment/notes for the order (often parsed to extract Telegram ID).

Calling `str(order_obj)` returns a nicely formatted HTML string suitable for sending to a Telegram bot.

#### `DiscountGroup`
Represents a group of nomenclature discounts.
- `s_name` (str): Discount group name or comment.
- `s_document_number` (str): Number of the document that set the discount in 1C.
- `s_discount_type_code` (str): Discount type code (e.g. `"B2B"`).
- `n_discount_percent` (float): Discount percentage.
- `l_nomenclatures` (list of dict): List of products in the discount group (each product is a dict with keys `"code"`, `"name"`, `"uuid"`, and `"char_name"`).

---

### 3. Nomenclature Manager `NomenclatureManager` (`Connection.nomenclature`)
Defined in [nomenclature.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/nomenclature.py).

- `get(s_articleIn: str = "", s_nameIn: str = "", s_codeIn: str = "") -> Nomenclature | None`
  Searches for and returns a product by its article, name, or code. Fetches retail, wholesale, and purchase prices, stock balances by warehouses, characteristics, and the parent group's UUID (`s_parent_uuid`).
- `search(s_queryIn: str, s_searchByIn: str = "all", n_limitIn: int = None) -> list`
  Searches for nomenclature items by a query string matching the name, article, code, or all of them. Returns a list of `Nomenclature` objects (without full detailed price/stock breakdown, but containing basic fields). `n_limitIn` caps the rows read from 1C; `%`, `_`, `[` in the query are matched literally.
- `get_images(c_productObjIn: Nomenclature, s_imageDirIn: str = None) -> list`
  Downloads all attached images for a product from 1C. Saves them in the specified directory `s_imageDirIn` (defaults to `data/images`). Returns a list of the saved filenames (e.g., `["[uuid]_0.jpg"]`).
- `get_by_group(c_groupRefIn) -> list`
  Batch fetches all products within a specific 1C group. Using optimized COM queries, this method minimizes DB requests and operates significantly faster than calling `get()` sequentially in a loop.
- `get_by_category(c_categoryIn) -> list`
  Batch fetches all products within a specific 1C category. `c_categoryIn` can be a COM reference object or a string representing the category name (searched within `Справочник.КатегорииОбъектов`).

---

### 4. Category Manager `GroupsManager` (`Connection.groups`)
Defined in [groups.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/groups.py).

- `get_tree(sl_ignoredCategoriesNamesIn: list) -> list`
  Builds the hierarchical category tree from 1C. Branches whose names are listed in `sl_ignoredCategoriesNamesIn` are excluded along with all their subcategories.
- `get_by_name(s_nameIn: str) -> Group | None`
  Finds a reference to a group by its exact name in 1C.
- `get_full_path(c_groupRefIn) -> str`
  Builds the full text hierarchy path to a category, traversing up to the root parent (e.g., `"Clothing > Men's > Shoes"`).

---

### 5. Categories Manager `CategoriesManager` (`Connection.categories`)
Defined in [categories.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/categories.py).

- `get(s_codeIn: str = "", s_nameIn: str = "") -> Category | None`
  Finds a single Category by its code or name in the `КатегорииОбъектов` (Object Categories) catalog.
- `create(s_nameIn: str) -> Category | None`
  Creates a new Category with the specified name in `Справочник.КатегорииОбъектов` and returns it.

---

### 6. Characteristics Manager `CharacteristicsManager` (`Connection.characteristics`)
Defined in [characteristics.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/characteristics.py).

- `parse_name(s_charNameIn: str) -> list` *(static method)*
  Parses a characteristic name string (e.g., `"Size: L"` or `"Color - Red"`) and returns a list of `Characteristic` objects.
- `get(c_charRefIn, s_charNameIn: str = "") -> list`
  Queries characteristic properties from the `ЗначенияСвойствОбъектов` register. If no properties are found, falls back to parsing the name string via `parse_name()`.
- `fetch_batch(l_charRefsIn: list) -> dict`
  Batch fetches property values for a list of characteristic references.

---

### 7. Orders Manager `OrdersManager` (`Connection.orders`)
Defined in [orders.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/orders.py).

- `push(c_orderObjIn: Order) -> str`
  Creates a new `"Заказ покупателя"` (Buyer's Order) document in 1C.
  - Automatically queries the warehouse, counteragent, and organization based on codes specified in the `Connection` object.
  - Sets the price type (defaulting to `"Розничная"` or using `s_price_type` from the order), document currency (Hryvnia, code `"980"`), and organization's primary bank account.
  - Adds products from the order, queries/compares the exact price for the specific characteristic selected (using `s_price_type` to determine retail, wholesale, or purchase price), and computes totals.
  - Attempts to post the document (`Posting`). If posting fails, it writes the document in draft/save mode (`Write`).
  - Returns the number of the created document in 1C (or an empty string on error).
- `get(s_codeIn: str) -> Order | None`
  Retrieves a buyer's order by its 1C document number and parses it into an `Order` object. The comment field is parsed to retrieve the Telegram ID, and the price type is retrieved.
- `get_by_date(target_date: date | datetime, s_counteragent_code: str = "") -> list`
  Returns a list of all posted orders (`Проведен = TRUE`) for a specific date (accepting `datetime.date` or `datetime.datetime`), optionally filtered by counteragent or counteragent group code.
- `update_info(c_orderObjIn: Order) -> bool`
  Updates the comment field of the order in 1C. Writes a formatted string to the comment field:
  `"[Full Name] [Phone] [Telegram ID] [Waybill/TTN] [Status]"`

---

### 8. Customers Manager `CustomersManager` (`Connection.customers`)
Defined in [customers.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/customers.py).

- `create(c_customerIn: Customer) -> str`
  Creates a new counterparty (Контрагент) record in 1C using details from the `Customer` structure, generates a default contract, and sets it as the main contract (`ОсновнойДоговорКонтрагента`). Returns the generated 1C counterparty code.
- `get(s_codeIn: str) -> Customer | None`
  Retrieves a counterparty by its 1C code and parses it back into a `Customer` structure.
- `ensure_default_contract(c_clientRef)`
  Verifies if the counterparty COM reference has a default contract. If not, automatically creates one and assigns it.

---

### 9. Discounts Manager `DiscountsManager` (`Connection.discounts`)
Defined in [discounts.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/discounts.py).

- `get_active_groups(s_discount_type_codeIn: str = None) -> list`
  Retrieves active discount groups and returns them as a list of `DiscountGroup` objects.
  - If `s_discount_type_codeIn` is specified, only returns groups matching that discount type code.
  - Queries active discounts from the `СкидкиНаценкиНоменклатуры` information register.
  - Only retrieves discounts where the percentage is greater than zero and the registrar document's end date (`ДатаОкончания`) is either not set or is greater than or equal to the current date.

---

### 10. Properties Manager `PropertiesManager` (`Connection.properties`)
Defined in [properties.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/properties.py).

- `write(self, c_productIn, s_propertyNameOrCodeIn: str, s_propertyValueIn: str) -> bool`
  Writes or updates a single property value for a product (Nomenclature item).
- `write_batch(self, c_productIn, l_propertiesIn, b_forceIn=False, b_createMissingIn=None, b_dryRunIn=False)`
  Writes/updates multiple properties for a product through one RecordSet. `l_propertiesIn`: `Property` objects or dicts `{"name", "value"}`.
  Properties and values are found exactly, then through `norm()` (case, NBSP/zero-width, Latin/Cyrillic look-alikes, `ё`, apostrophes, `42.0`/`42,0` -> `42`); the spelling already in 1C is written.
  Everything is resolved **before** anything is written, so one missing item aborts the whole call.
  - `b_createMissingIn=False`: a missing property/value raises `ValidationError` (Ukrainian text: property, entered value, 3-5 closest existing ones). Nothing is written.
  - `b_createMissingIn=True`: missing items are created; the result lists them in `d_fields["created"]` = `[{"kind": "property"|"value", "name", "value"}]`.
  - `b_createMissingIn=None` (default, legacy for the site gateway): creates like before and returns a plain list `[{"name", "value"}]`. Any bool returns a `WriteResult` (`d_fields["properties"]`, `d_fields["created"]`).
  - `b_dryRunIn=True`: `WriteResult` with `d_resolved["properties"]` (found), `d_fields` (to be written / created), `l_errors` (missing, with suggestions). Allowed in `read_only`; real runs raise `ReadOnlyError`.
  - The value type comes from the property's `ТипЗначения`: catalog (`ЗначенияСвойствОбъектов`) -> lookup as above; `Число`/`Строка`/`Дата`/`Булево` -> a typed value is written, the catalog is untouched, an unparsable value is a `ValidationError`.
- `resolve(s_nameIn, s_valueIn) -> dict` - read only "check before create": `{"property": {"found", "name", "suggestions"}, "value": {"found", "name", "suggestions", "value_type"}}`.
  Example: `resolve("колiр", "чорний")` -> property `Колір` found, value `Чорний` found (`catalog`).
- `list_values(s_propertyNameIn, n_limitIn=200) -> list` - allowed values: living catalog values of the property, or for non-catalog properties the values really used in `РегистрСведений.ЗначенияСвойствОбъектов`.
- `list_definitions_for(s_productArticleIn="") -> list` - `get_all_definitions()` limited to general properties and those assigned to the product's group chain.
- `get_assigned_properties(self, c_productIn) -> list`
  Returns a list of `Property` objects assigned to the specified product.
- `delete(self, c_productIn, s_propertyNameOrCodeIn: str) -> bool`
  Removes a specific property from a product in 1C register.
- `get_all_definitions(self) -> list`
  Retrieves definitions of all active properties in 1C.

---

### 11. Logging (`log.py`)
Defined in [log.py](file:///c:/Users/agcl/PycharmProjects/oneCInteractionLib/src/oneCInteraction/log.py).

All actions are logged automatically. The library resolves the root directory of the project that imported it and stores log files in the relative path `log/system/[calling_module_name].log`.
- `log_sys(message, errorFlag = 0)` — The main logging utility. If `errorFlag=1`, prepends an `[ERROR]` tag.

---

## Upgrading to 2.0

See the **2.0.0** section of `CHANGELOG.md`: getters raise `NotFoundError`/`ValidationError`/`OneCError`, legacy writers need
`read_only=False`, DTOs have clean field names (old `s_*`/`c_*`/`l_*` names and `*In` keywords still work). The 1.6 notes below
describe the same switches as opt-in.

## Upgrading to 1.6

1.6 keeps every 1.5.x call working. Two things print warnings now, because they change in 2.0:

1. **Writing on a read-only connection.** `read_only=True` is the default. Legacy writers (`orders.push`, `customers.create`,
   `orders.create_or_post_*`, ...) still write but emit `ReadOnlyWarning`. Projects that write to 1C should connect with
   `Connection(..., read_only=False)` (also `create_file(..., read_only=False)` / `create_server(..., read_only=False)`).
2. **Empty values instead of errors.** Legacy getters return `None` / `[]` / `""` / `False` on failure and emit
   `DeprecationWarning`. Try `Connection(..., legacy_errors=False)` to get the 2.0 behaviour now:
   `NotFoundError` (nothing with this code/name), `ValidationError` (bad input), `OneCError` (no connection, COM failure).

Pin `oneCInteraction>=1.6,<2` until you have migrated. Every DTO has `to_dict()` with clean names
(`price_retail`, `price_opt`, `price_purchase`, `count`, ...), see `CHANGELOG.md`.

## Safe modes and the MCP-oriented managers

### Modes: `read_only`, `dry_run`, `post`
- `Connection(..., read_only=True)` is the default. Every **new** write method (`nomenclature.create/update/add_variety/set_prices/attach_image`,
  `groups.create`, `documents.create_*/post/unpost`) raises `ReadOnlyError` before the first call to 1C. Pass `read_only=False` to allow writing.
  Legacy methods used by the site gateway (`orders.push`, `customers.create`, `create_or_post_*`) only warn (`ReadOnlyWarning`) in 1.6 and raise in 2.0 (`properties.write/write_batch` ARE guarded now: they raise `ReadOnlyError` in `read_only` mode; `delete` is not), so existing integrations keep working.
- `b_dryRunIn=True` never writes. It resolves everything it can (counterparty, contract, products, warehouse, prices, units...) and returns a `WriteResult`
  (`d_fields`, `d_resolved`, `l_errors`, `l_warnings`, `to_dict()`). Dry runs are allowed in `read_only` mode. A real run raises `ValidationError` with the same messages.
- `b_postIn=False` (default) saves documents **unposted**. With `b_postIn=True` a failed posting falls back to a plain save and a warning in `l_warnings`.
  `orders.push(..., b_postIn=True)`, `create_or_post_realization(..., b_postIn=True)` and `create_or_post_invoice(..., b_postIn=True)` got the parameter with the legacy default.
- No method deletes anything.

### Errors (`oneCInteraction.errors`)
`OneCError` (base: COM failure, no connection) -> `ReadOnlyError`, `NotFoundError`, `ValidationError` (`.l_errors`, `.d_existing`). Messages are in Ukrainian and say what was not found / failed validation.

### Connection lifecycle and threads
```python
with Connection.create_file(path, user, pwd, read_only=False) as conn:   # initiate_connection / close_connection
    print(conn.health_check())      # {'ok': True, 'reconnected': False, 'error': ''}; reconnects once on failure
```
COM objects belong to the thread that connected: **use one `Connection` per thread** (a call from another thread raises `OneCError`).
New managers also take `conn.lock` (an `RLock`) so one connection can be shared by cooperative callers.
All selections are limited (default 1000 rows, hard cap 10000), use `Query.SetParameter` and return plain JSON-safe values.

### Service methods on `Connection`
- `describe_metadata(s_kindIn, s_nameIn="")` - `"Справочники" | "Документы" | "РегистрыНакопления" | "РегистрыСведений"` with attributes (registers: dimensions/resources, documents: tabular sections).
- `get_catalog(s_nameIn)` - `warehouses`, `units`, `price_types`, `nomenclature_kinds`, `vat_rates`, `organizations` -> `[{code, name}]`.
- `health_check()`, `query_rows(text, params, n_limit)` (helper used by the managers).

### `analytics` (`AnalyticsManager`, read only)
`sales_report`, `stock_report`, `top_products`, `slow_movers`, `price_history`, `customer_summary`, `documents_list` and the guarded `run_query`
(only one `ВЫБРАТЬ`; rejects `;`, `ПОМЕСТИТЬ`, `УНИЧТОЖИТЬ`, `УДАЛИТЬ`; forces `ПЕРВЫЕ n` and stops reading after `n_limitIn` rows; values go through `d_paramsIn`).
Sales use `Продажи` turnovers joined with `ПродажиСебестоимость` by sales document and product (profit = amount - cost). Document type `ЗаказКлиента` is accepted as an alias of `ЗаказПокупателя`.

### Product cards (`nomenclature`, `groups`)
`create(Nomenclature, b_dryRunIn, b_createMissingPropertiesIn=False)` (new optional fields on `Nomenclature`: `s_full_name`, `s_group_name`, `s_kind`, `s_vat_rate`, `s_category`; unique article is enforced and the error carries the existing product),
`update(article, {name, full_name, description, article, group, unit, properties})` -> diff `{field: {was, now}}`, `add_variety(article, [{name, value}], prices, b_dryRunIn, b_createMissingValuesIn=False, b_reuseExistingIn=True)`, `set_prices` (document `УстановкаЦенНоменклатуры`, unposted),
`attach_image`, `suggest_duplicates`, `groups.create`. Units are looked up in `КлассификаторЕдиницИзмерения` by name and never created silently.

Properties/values are never created silently: `create`, `update` and `add_variety` pass `False` to `write_batch` unless `b_createMissingPropertiesIn` / `b_createMissingValuesIn` is True, and check everything *before* the card or characteristic is written (the dry run reports found items and what is missing, with suggestions).
`add_variety` sorts the pairs by normalised property name, so the order does not matter, and first looks for an existing characteristic of the product with the same (property, value) set (`characteristics.list_for_product(article)` ->
`[{code, name, uuid, properties: [{name, value}]}]`). If found and `b_reuseExistingIn=True`, it is returned (`s_uuid`, `s_code`, warning "використано наявну", no prices created); with `False` it is an error.

**To verify on a copy of the base (not guessed):** (1) owners of `ХарактеристикиНоменклатуры` - the metadata dump does not list them; `list_for_product` searches `Владелец = товар` OR `= товар.ВидНоменклатуры`
(check with `connection.describe_metadata("Справочники", "ХарактеристикиНоменклатуры")`); (2) `ТипЗначения` of each real property - `_value_kind` uses `ТипЗначения.ContainsType(TypeOf(...))` through COM and falls back to "catalog" (strictest) if unreadable;
(3) `PRESENTATION(Значение)` format of numbers/dates in the register, e.g. `run_query("SELECT TOP 20 Свойство.Наименование AS P, PRESENTATION(Значение) AS V FROM РегистрСведений.ЗначенияСвойствОбъектов")`.

### Documents (`documents`, `customers.search`)
`customers.search(query)` (name, code, ЄДРПОУ, ІПН, phone kept in the comment by `create`), `documents.create_customer_order / create_sales_order / create_realization (with or without an order) / create_receipt / create_invoice / create_return`,
`get`, `post`, `unpost`, `print(type, id, form)` (PDF bytes). Items: `{"article" | "code", "characteristic", "quantity", "price"?, "discount"?}`; a missing price comes from the contract price type (`ЦеныНоменклатуры`).
Validation: counterparty and contract exist (a customer without a contract gets one, a supplier without one is an error), product exists, quantity > 0, price >= 0, low stock = warning only.

### Tests
`pip install -e .[dev]` then `python -m pytest` - mocked COM only (`tests/_fakes.py`), no database is touched; runs on Linux and Windows (COM marshalling tests are skipped outside Windows).

## Catalog editing (`connection.catalog`)
Batch tools for editing groups, cards, properties and varieties. Every method takes `items` (up to 200 dicts) and `b_dryRunIn=True`, needs
`Connection(read_only=False)` for a real run, and returns `{operation, database, summary, incomplete, warnings, results}` with a status per row.

| Method | Row |
|---|---|
| `create_group` | `{name, parent_code?}` |
| `update_group` | `{code, name?, parent_code?, expected_name?, expected_parent_code?}` |
| `move_products` | `{code, group_code, expected_group_code?}` |
| `set_deletion_mark` | `{object_type: group\|property_value, code, value?, property_code?, expected_marked?}` |
| `create_property` | `{name, for: card\|variety, value_type: list\|number\|string\|boolean, assignment?}` |
| `update_property` | `{code, name, expected_name?}` |
| `create_property_values` | `{property_code, value}` |
| `rename_property_value` | `{code, name, property_code?, expected_name?}` |
| `set_property_values` | `{object_type: product\|variety, object_id, property_code, value_code\|value_uuid\|value\|clear, expected_value_code?}` |
| `assign_property_to_groups` | `{property_code, group_codes, assigned?}` (register not in the metadata dump: run a dry run first) |
| `fix_product_images` | `{code}`: repairs the card's pictures written by earlier versions (empty data kind, content stored as ДвоичныеДанные instead of Картинка) so the card form opens again |
| `rename_product_images` | `{code}`: gives the card's pictures the running numbers 1, 2, 3 … as «Наименование» (what 1C shows as «Описание изображения»); the files named «1.png» etc. are renumbered |
| `set_main_product_image` | `{code, image_uuid, expected_main_image?}`: makes one of the card's existing pictures the main one (formats 1C opens only) |
| `list_product_images(codes)` | read only: pictures of cards `[{uuid, name, file_name, is_main, opens_in_1c}]`, `main_image`, `forbidden` |
| `attach_product_image` | `{code, url, name?, set_as_main?, replace?, expected_main_image?}`: `set_as_main=false` only adds the file, the main image stays; downloads the picture on the server and stores it as the card's main image (see below) |
| `undo_operation(ref, b_dryRunIn)` | operation `"17"` or one row `"17.3"` |

Rules: groups listed in `Connection.catalog_forbidden_codes` (default `00000004525`, `00000004661`, with all subgroups) are never changed (cards, varieties, groups),
except that a property value's caption may be edited; nothing is deleted, only marked; each write goes to the journal (`catalog_journal_path`, JSON lines:
operation, time, object, old and new value, database) and `undo_operation` restores the old value only if nobody changed the object since.
`catalog_time_budget` (seconds) makes a long batch return the rest as `not_processed`. Read-only snapshot: `oneCInteraction.catalog_snapshot.iter_snapshot(conn)`.

### `attach_product_image`
Downloads `url` on the machine that runs the library and writes it to `Справочник.ХранилищеДополнительнойИнформации` (owner = the card) and sets
`Номенклатура.ОсновноеИзображение`. Downloading is **off until** `Connection.catalog_image_hosts` lists the allowed sites (a host and its subdomains; `*` = any public host, the other limits stay).
Limits: https only (`catalog_image_allow_http`), default port, no credentials in the URL, every resolved address must be public and the connection goes to the
checked address, redirects (max 3) are re-checked hop by hop, size `catalog_image_max_bytes` (15 MB), timeout `catalog_image_timeout` (15 s), and the bytes must be
jpeg/png/webp/gif/bmp whatever the Content-Type says. Only jpg, png and bmp are stored (what the 1C client opens): webp and gif (first frame) are converted to png (with transparency) or jpg, which needs Pillow (`pip install oneCInteraction[images]`); tiff, ico and the rest are refused. The row shows `converted_from`. A card that already has a main image is `skipped` (`has_main_image`) unless `replace: true`; the old
picture stays in the storage. The dry run downloads too and reports `file_name`, `content_type`, `size`, `sha256`. Undo restores the previous main image and marks the new one
for deletion. Cards in forbidden groups are `forbidden` and nothing is downloaded for them.

## Usage Example

### Complete Workflow (Fetching Products and Creating an Order)

```python
from oneCInteraction import Connection, Customer, Order, OrderItem

# 1. Initialize Connection (File or Server)
# File base:
# c_conn = Connection.create_file(r"C:\1C_Bases\ShopDB", "AdminBot", "secure_password")
# Server base:
c_conn = Connection.create_server("srv", "sportmaydan", "AdminBot", "secure_password")

# 2. Configure 1C Default Codes
c_conn.s_warehouse_code = "000000001"  # Warehouse code
c_conn.s_organisation_code = "000000001"  # Organization code

# 3. Establish connection to 1C
c_conn.initiate_connection()

if c_conn.c_v8:
    try:
        # 4. Fetch Category Tree
        ignored_cats = ["Archive", "System"]
        categories = c_conn.groups.get_tree(ignored_cats)
        print(f"Loaded {len(categories)} root categories.")

        # 5. Get products from the first category
        first_group = categories[0]
        products = c_conn.nomenclature.get_by_group(first_group.c_ref)
        print(f"Found products in group {first_group.s_name}: {len(products)}")

        for p in products[:3]:
            print(f"Product: {p.s_name} | SKU: {p.s_article}")
            if p.l_variety:
                v = p.l_variety[0]
                s_date = v.c_priceRetail.dt_assigned.strftime("%d.%m.%Y") if v.c_priceRetail.dt_assigned else "N/A"
                print(f"  Price: {v.c_priceRetail.n_value} UAH (set on {s_date}) | Stocks: {v.d_count}")

            # Download product images
            images = c_conn.nomenclature.get_images(p, s_imageDirIn="static/images")
            print(f"  Downloaded images: {images}")

        # 6. Create a New Order
        customer = Customer(
            s_customerIdIn="123456789",
            s_customerNameIn="John",
            s_customerSurnameIn="Doe",
            s_customerPhoneIn="+380991112233",
            s_customerAddressIn="Kyiv, Nova Poshta Warehouse #1"
        )

        items = [
            OrderItem(
                s_productCodeIn="000000104",
                c_varietyIn=products[0].l_variety[0] if products and products[0].l_variety else None,
                n_productCountIn=2
            )
        ]

        new_order = Order(
            c_orderCustomerIn=customer,
            l_orderItemsListIn=items
        )

        # Submit the order to 1C
        order_number = c_conn.orders.push(new_order)
        if order_number:
            print(f"Order created successfully in 1C! Order Number: {order_number}")

            # Update TTN and status details
            new_order.n_orderCode = order_number
            new_order.s_TTN = "20450011223344"
            new_order.s_status = "Shipped"
            c_conn.orders.update_info(new_order)

            # Output order details formatted as HTML string
            print(str(new_order))

    finally:
        # Always clean up and close the connection
        c_conn.close_connection()
else:
    print("Failed to connect to 1C database.")
```
