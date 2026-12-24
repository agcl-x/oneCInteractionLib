# Changelog

## Unreleased (empty calculation method test)
- `post_document` for price documents judges an empty `СпособРасчетаЦены` by the presentation in a query (`ПРЕДСТАВЛЕНИЕССЫЛКИ`), not by `str()` of the COM enumeration value (which is not empty for an empty value, so nothing was filled).

## Unreleased (price calculation method)
- `set_prices` / `add_variety`: `СпособРасчетаЦены` of the price type is always copied into the rows (an error if it cannot be set).
- `post_document` for «Установка цін номенклатури» fills an empty `СпособРасчетаЦены` of rows from the price type before posting (prices are not recalculated); dry_run reports the number of such rows (`price_rows_without_method`).

## Unreleased (no load-mode retry for posting)
- `com_write`: the load-mode fallback (`ONEC_WRITE_LOAD_FALLBACK`) is used only for a plain write; posting/undo-posting is never retried in load mode (1C forbids it there and the retry hid the real error). The error of the FIRST attempt (with 1C's messages) is always the one reported; a failed fallback resets `ОбменДанными.Загрузка`.

## Unreleased (posting reasons)
- A refused write/posting now carries 1C's own messages (the user message queue, else the filling check) in the error: «… | Повідомлення 1С: …».
- Price documents copy `СпособРасчетаЦены` and `ПроцентСкидкиНаценки` of the price type into each row (as the 1C form does; posted documents have them) and fill `Информация`.
- `post_document(..., s_dateIn)`: a number repeated in different years is picked by date (`РРРР`, `РРРР-ММ`, `РРРР-ММ-ДД`); an ambiguous number lists the candidates with dates and UUIDs.

## Unreleased (set_prices batch)
- `nomenclature.set_prices_batch(items, dry_run)`: items `{code, variety_uuid?, prices: {price type: price}}` (≤200); one POSTED «Установка цін номенклатури» per row (not posted with a warning if 1C refuses); rows are independent. Not run on a real base.

## Unreleased (transfer, post any document)
- `documents.create_transfer(from_warehouse, to_warehouse, items, dry_run, comment)`: unposted «Перемещение товаров»; rows `{code|article, characteristic?, quantity}`; the balance on the sender warehouse is checked (not enough = error, rows of one product together); same warehouse = error.
- `documents.post_document(document_type, number_or_uuid, dry_run)`: posts an existing document of ANY configuration type (by number or UUID); a deletion-marked one is refused, a posted one is left as it is. Not run on a real base.

## Unreleased (add_variety)
- Fix: `add_variety` writes the variety's properties with the assignment «Характеристики номенклатури» (e.g. Колір 000000008, Розмір 000000004), no longer the card's twins of the same name (000000040, 000000002). Property lookup takes the characteristic assignment when the target is a characteristic (`properties._plan`, `write_batch`); a property that has no characteristic twin is reported as not found.
- Fix: variety names are the values only, «Синій, L», not «Колір: Синій, Розмір: L».
- Fix: the price document of `add_variety` is posted (if posting fails it is saved unposted with a warning).

## Unreleased (stock without characteristic)
- `move_stock_to_variety` moves stock «without characteristic»: `source_without_variety: true` takes the source card's stock that has no variety, and an item without `target_variety_uuid` but with `target_code` moves it to the target card's empty characteristic (the document row gets an empty characteristic). Not run on a real base.

## Unreleased (not duplicates)
- `mark_not_duplicates` (items `{code_a, code_b, reason?, remove?}`) and `list_not_duplicates`: pairs of cards checked and found NOT to be duplicates (e.g. the same model of different brands). `merge_products` and `replace_product_in_documents` stop on them (`marked_not_duplicates`) unless `ignore_not_duplicate_mark=true`. The list is a JSON file (`Connection.catalog_not_duplicates_path`) or memory.

## Unreleased (image names)
- Pictures get the running number as «Наименование» (1, 2, 3 …, the next free one among the card's files) instead of the file name; the file name stays in `ИмяФайла`. New tool `rename_product_images` numbers the files written earlier («1.png», «--2257»); journal and undo.

## Unreleased (move_stock_to_variety)
- `move_stock_to_variety` is rewritten: items `{source_code, source_variety_uuid?, target_variety_uuid, warehouse_uuid?, qty?, comment?}`; each source variety goes to its own
  target variety, one posted document per pair «variety + warehouse»: `КомплектацияНоменклатуры`, ВидОперации «разукомплектация» (header = source, «Комплектующие» = one
  target row, ДоляСтоимости 1). Organisation, accounting flags and the responsible person are copied from the latest posted document of that operation.
  Stops: negative or too small balance, reserve (ТоварыВРезервеНаСкладах), open orders, different stock units, forbidden group. After the write the balances of source and
  target on every warehouse are compared. Undo cancels the documents. Default comment «Обʼєднання дублів: код source → код target».
- New gateway mixin `catalog_com_stockmove` (stock_unit, blocking, create_decomposition). Not run on a real base (writes, enum lookup by presentation).

## Unreleased (fix)
- Fix: `add_variety` / `characteristics.list_for_product` no longer read `Код` of `ХарактеристикиНоменклатуры` (the catalog has none; the UUID stands in for the code). A test scans the sources for it.
- `replace_product_in_documents` also moves the source's barcodes to the target (varieties matched like in the documents or by `variety_map`; unmatched ones stay and are listed in `barcodes_not_moved`); undo moves them back.

## 2.1.0 (not released yet)

### Added: `documents.create_customer_order`
«Заказ покупателя» without an `Order` object: `create_customer_order(customer, warehouse, items, dry_run, post, date, comment, price_type)`. Items
`[{article|code, characteristic?, quantity, price?, discount?}]`, unposted by default, full dry run (resolved products, prices, low stock as a warning).
New `price_type` (name, e.g. "Розничная") on `create_customer_order`, `create_invoice` and `create_realization` (without an order) overrides the contract's
price type; an unknown name is a validation error.

### Added: `replace_product_in_documents`
Replaces a duplicate card by the main one inside existing documents (`items: [{source_code, target_code, variety_map?}]`): posted documents are posted again
with the same date and number, unposted ones stay unposted; quantity, price, sum, VAT, warehouse, unit and date are not touched. The variety is matched by equal
property values (or `variety_map`): `variety_not_found` / `variety_ambiguous`; the row's unit is matched by classifier unit and coefficient: `unit_differs`.
One pair = one database transaction; after the write the stock of both cards per warehouse, a new negative balance, the source being empty, remaining rows of the
source and the debts total are checked, any failure rolls the pair back (`stock_check_failed`, `negative_stock`, `settlements_changed`, `period_closed`).
Price-setting documents are only listed. The journal keeps the old rows; `undo_operation` writes them back and posts again. NOT verified on a real base (writes, posting, transactions via COM).

### Changed: `move_products` into the protected group
`allow_protected_target: true` (per item) lets a card be moved INTO `00000004525` («- Товари -») or its subgroups (`Connection.catalog_protected_targets`);
without the flag the target stays `forbidden`. Group `00000004661` stays closed, and cards that already lie in a protected group are never moved. Journal and undo as usual.

### Added: `refresh_variety_names`
Brings a variety's name in line with its current values without touching the values (`items: [{variety_uuid, expected_name?}]`). Only a stale part of the name
(split by `, `) is replaced, and only when exactly one part is unknown and exactly one value is missing. Skipped with a reason: `unchanged`, `manual_name`
(hand-written text, several mismatches), `duplicate_name`, `forbidden_group`, `no_values`. Journal and undo like the other tools.

### Changed: variety names follow property values
`rename_property_value` now also renames the varieties that carry the value: only the value's own text is replaced inside the name (whole token, e.g.
`Чорний, 140см` -> `Чорний, 140 см`). Not renamed, but listed in the row (`varieties.skipped`): varieties of forbidden groups, deleted or shared ones, hand-written
names without the old text, ambiguous names and names that would collide with another variety of the same product (never merged). The dry run lists was -> becomes
and the skipped counts; `undo_operation` restores the value and the names. `set_property_values` for a variety replaces the old value's text in its name the same
way (`name_note` explains when the name is left alone: hand-written name, or a value added/removed instead of replaced).
Varieties have no `Код` in 1C: queries no longer ask for it (the UUID stands in for the code in answers); a card's property value is written through the object's whole record set.

### Added: merging duplicates (`connection.catalog`, part 2)
`find_references` (read only: documents, registers, prices, barcodes, attachments, stock, open orders), `merge_varieties` (two equal varieties of one product),
`merge_products` (moves varieties, barcodes, prices, attachments; refuses on different prices, open orders, stock, variety name clash),
`move_stock_to_variety` (a posted document; the document is NOT chosen yet: `Connection.catalog_documents['stock_move']` is empty, a real run is refused),
and `set_deletion_mark` now accepts `product` / `variety` (only with zero stock, never in forbidden groups). Every merge checks that the product's stock
is the same before and after, otherwise the row is rolled back. Stock moves are done by posted documents (`catalog_documents['char_correction']`,
fields checked against the live metadata); undo cancels them. Documents already written keep pointing at the old card/variety.
Tested only on the in-memory gateway: the documents, register moves and order registers are unverified on a real base.

### Added: catalog editing (`connection.catalog`)
Batch tools for migrating a catalog, all with `dry_run=True` by default (rows show was/will be), up to 200 rows per call, a status per row
(`changed` / `would_change` / `skipped` / `conflict` / `forbidden` / `error`), an optional `expected_*` old value per row (`conflict` when the base differs),
forbidden groups (`Connection.catalog_forbidden_codes`, with subgroups), codes/UUIDs instead of names, a journal with undo, and no deletion (only the deletion mark):
`create_group`, `update_group`, `move_products`, `set_deletion_mark`, `create_property`, `update_property`, `create_property_values`,
`rename_property_value`, `set_property_values`, `assign_property_to_groups`, `undo_operation`, `journal_view`.
`oneCInteraction.catalog_snapshot.iter_snapshot` reads the catalog "before" (cards, groups, properties, varieties, stock, prices, barcodes) page by page.
New `Connection` attributes: `catalog_forbidden_codes`, `catalog_journal_path` (JSON lines; memory only when None), `catalog_time_budget`,
`catalog_property_assignments`, `catalog_assignment_register`; new `Connection.describe_target()` (database without credentials).
Nothing existing changes. `assign_property_to_groups` is unverified against a real base: the register `НазначенияСвойствОбъектов` is not in the metadata dump.

### Fixed: pictures are stored as Картинка (the card form assigned the stored value to ЭлементыФормы.ОсновноеИзображение.Картинка and failed on ДвоичныеДанные)
New files go into Хранилище as `Картинка` (`Connection.catalog_image_storage = "picture"`, `"binary"` restores the old behaviour). `fix_product_images` also rewrites files that hold ДвоичныеДанные; `list_product_images(codes, b_checkStorageIn=True)` shows `storage_type`; `set_main_product_image` refuses such files.

### Fixed: pictures are now stored with ВидДанных = «Изображение»; new `catalog.fix_product_images`
Pictures written by earlier versions had an empty data kind, and the 1C card form failed with «Невідповідність типів» (`ЭлементыФормы.ОсновноеИзображение`). New files get the kind; `fix_product_images` repairs the old ones (journal and undo); `set_main_product_image` refuses files without the kind.

### Added: `set_as_main=false` in `attach_product_image`, `catalog.list_product_images`, `catalog.set_main_product_image`
Add a secondary picture without touching the main one, list a card's pictures, choose the main one among existing pictures (journal and undo like the rest).

### Added: `catalog.attach_product_image` (stores only jpg/png/bmp: webp/gif are converted with Pillow, the rest refused)
Attaches a picture by URL as the card's main image (batch, dry run, forbidden groups, journal and undo like the other catalog tools). The URL is fetched
safely (`oneCInteraction.image_fetch`): allow-list of sites (`Connection.catalog_image_hosts`, empty = off), https, public addresses only, size and type limits.
New `Connection` attributes: `catalog_image_hosts`, `catalog_image_max_bytes`, `catalog_image_timeout`, `catalog_image_allow_http`.

## 2.0.0 (not released yet)

Migration notes for projects that use the library. Everything below that is marked *alias* keeps working unchanged.

### Breaking
- **Errors.** `Connection(legacy_errors=False)` is the default: `nomenclature.get/search/get_by_group/get_by_category/get_images`,
  `orders.get/get_by_uuid/get_by_date/push/update_info/print_*`, `customers.get/create`, `groups.get_tree/get_by_name/get_full_path`,
  `categories.get/create`, `discounts.get_active_groups` raise `NotFoundError` (nothing found by code/article/name),
  `ValidationError` (bad input) or `OneCError` (no connection, COM failure) instead of returning `None` / `[]` / `""` / `False`.
  Empty search results are still `[]`. `Connection(legacy_errors=True)` is a temporary switch that restores the 1.x values
  (with a DeprecationWarning); it goes away in 3.0.
  `orders.create_or_post_realization/create_or_post_invoice` still return their `{"success": ..., "error": ...}` dict.
- **Writing needs `read_only=False`.** `orders.push`, `orders.update_info`, `orders.create_or_post_*`, `customers.create`,
  `customers.ensure_default_contract`, `categories.create` raise `ReadOnlyError` on a `read_only` connection (the default).
  Create the connection with `Connection(..., read_only=False)`.
- **Python >= 3.10**, `pytz` is no longer a dependency (`tzdata` is installed on Windows).

### DTOs are dataclasses with clean names
`Nomenclature.name/article/varieties/code/uuid/images/last_arrival/properties/...`, `Variety.price_retail/price_opt/price_purchase/count/characteristics/char_uuid`,
`Price.value/assigned/type`, `Characteristic|Property.name/value`, `Group.name/sub_groups/nomenclatures/ref/code/uuid`, `Category.*`,
`Customer.id/name/surname/patronymic/phone/address/code/role`, `OrderItem.product_code/product_name/count/variety`,
`Order.number/customer/items/price_type/comment/date/uuid/ttn/status`, `DiscountGroup.name/document_number/discount_type_code/discount_percent/nomenclatures`,
`WriteResult.action/dry_run/fields/resolved/errors/warnings/uuid/code/number/posted/ok`.
- *Alias:* every old attribute (`s_name`, `c_priceRetail`, `l_variety`, `n_orderCode`, `c_ref`, `l_subGroups`, ...) reads and writes the new field.
- *Alias:* every old constructor keyword (`s_nameIn`, `l_varietyIn`, `c_priceRetailIn`, `d_countIn`, `n_value=`, `dt_assigned=`, `s_type=`, ...) and the old positional order.
- DTOs compare and hash by identity (as before). `to_dict()` uses the new names.

### Public replacements for private methods (*alias*: the old `_names` stay)
`nomenclature.fetch_batch_details/fetch_batch_last_arrivals/fetch_batch_image_metadata/fetch_batch_properties`,
`orders.find_order_ref/resolve_characteristic/print_document`.

### Documents
- `documents.create_supplier_order(supplier, warehouse, items, dry_run, post, comment, incoming_number)` — «Заказ поставщику», unposted by default; products are looked up by article/code, never created.
- `comment` parameter (`s_commentIn`) on `create_receipt`, `create_invoice`, `create_realization` (without an order) and the new order.
- Warehouses are found by 1C code, exact name, or name ignoring case/spaces/look-alike letters; a miss lists the closest names.
- Without `Connection.s_organisation_code` the only organisation of the base is used; with several, the error lists them.

### Writing
- `Connection.b_write_load_fallback` (default False): when a catalog/document write fails over COM (e.g. before-write subscription "передачі з клієнта на сервер мутабельного значення"), retry once with `ОбменДанными.Загрузка = True`, i.e. without the configuration's write handlers. Opt-in.
- `nomenclature.create`: the unit is found with or without the trailing dot («шт» / «шт.»).

### Other
- `Connection.tz_kiev` is a `zoneinfo` zone (`Europe/Kyiv`) that still offers `localize()` / `normalize()`.
- `oneCInteraction.log.log_sys` is a wrapper: it forwards to `logging.getLogger("oneCInteraction.<module>")` (NullHandler attached) and still
  writes `logs/system/<module>.log`, now rotated at 5 MB. `ONEC_LOG_FILES=0` turns the files off.
- `sanitize_select`: string literals are parsed before comments (`"http://x"` is no longer cut), `ПЕРВЫЕ n` is forced on every
  `ОБЪЕДИНИТЬ` part, unterminated literals are rejected.
- Not in 2.0 (planned): physical split of `orders.py` / `nomenclature.py` and a configuration profile object.

## 1.6.0

Nothing that worked in 1.5.x stops working. Behaviour that changes in 2.0 now emits a warning first.

### Added
- New managers: `analytics` (read-only reports and a guarded `run_query`), `documents` (sales orders, realizations,
  receipts, invoices, returns with dry runs), product writes on `nomenclature` / `groups`, strict property writes.
- `oneCInteraction.errors`: `OneCError`, `ReadOnlyError`, `NotFoundError`, `ValidationError`.
- `Connection(read_only=True)` (default), `lock`, `query_rows`, `health_check`, `describe_metadata`, `get_catalog`,
  context manager support.
- `to_dict()` on every DTO (`Nomenclature`, `Variety`, `Price`, `Characteristic`, `Property`, `Group`, `Category`,
  `Customer`, `OrderItem`, `Order`, `DiscountGroup`) with clean field names: `price_retail`, `price_opt`,
  `price_purchase`, `count`, `characteristics`, `customer`, `items`... Prices are no longer lost when serialising.
- `Connection(legacy_errors=True)` (default). With `legacy_errors=False` the legacy getters
  (`nomenclature.get/search/get_by_group/get_by_category/get_images`, `orders.get/get_by_uuid/get_by_date/push/update_info/print_*`,
  `customers.get/create`, `groups.get_tree/get_by_name/get_full_path`, `categories.get/create`,
  `discounts.get_active_groups`) raise `NotFoundError` / `ValidationError` / `OneCError` instead of returning
  `None` / `[]` / `""` / `False`. "Nothing matched" for list methods is still `[]`, not an error.
- `nomenclature.search(..., n_limitIn=None)`: caps the rows read from 1C before prices/stock/images are loaded.

### Changed
- Legacy write methods (`orders.push`, `orders.update_info`, `orders.create_or_post_realization`,
  `orders.create_or_post_invoice`, `customers.create`, `customers.ensure_default_contract`, `categories.create`)
  emit `ReadOnlyWarning` when the connection is `read_only` (the default). They still write in 1.6.
  **Pass `read_only=False` to `Connection` in every project that writes to 1C.**
- Legacy getters that fall back to an empty value now log the reason and emit `DeprecationWarning`.
- `nomenclature.search` treats `%`, `_`, `[`, `]`, `^` in the query literally (`СПЕЦСИМВОЛ`).
- Connection string values are quoted safely: a `'` in a password or path is doubled instead of breaking the string.
  `s_connection_string` is now built on demand (assignment still works).
- `log_sys` no longer calls `inspect.stack()` and caches the logs folder: much cheaper in loops.
- `pywin32` is imported lazily in `initiate_connection()`, so the package and its unit tests import on Linux.
- `requires-python` is now `>=3.10` (the code already used 3.10 syntax; 1.5.x failed on import on 3.8/3.9).

### Infrastructure
- `tests.yml` runs ruff (errors only) and pytest on Ubuntu (3.10, 3.13) and Windows (3.12) for every push and PR.
  `publish.yml` builds and publishes only after the tests pass.
- One-off scripts moved to `scripts/`; logs and local dumps are ignored by git.

### Planned for 2.0 (breaking)
- `legacy_errors=False` and legacy write methods raising `ReadOnlyError` become the defaults.
- DTOs become dataclasses with clean attribute names; the `s_*`/`c_*`/`l_*` names and `*In` constructor
  keywords stay as aliases for one release.
- Standard `logging` instead of `log_sys` (`oneCInteraction.log.log_sys` stays as a wrapper), `zoneinfo` instead of
  `pytz` (`Connection.tz_kiev` stays), `orders.py` / `nomenclature.py` split with re-exports from the old modules.
