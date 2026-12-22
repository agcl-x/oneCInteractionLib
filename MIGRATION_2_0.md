# Migration to oneCInteraction 2.0

Migration notes for projects that use the library. Everything below that is marked *alias* keeps working unchanged.

## Breaking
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

## DTOs are dataclasses with clean names
`Nomenclature.name/article/varieties/code/uuid/images/last_arrival/properties/...`, `Variety.price_retail/price_opt/price_purchase/count/characteristics/char_uuid`,
`Price.value/assigned/type`, `Characteristic|Property.name/value`, `Group.name/sub_groups/nomenclatures/ref/code/uuid`, `Category.*`,
`Customer.id/name/surname/patronymic/phone/address/code/role`, `OrderItem.product_code/product_name/count/variety`,
`Order.number/customer/items/price_type/comment/date/uuid/ttn/status`, `DiscountGroup.name/document_number/discount_type_code/discount_percent/nomenclatures`,
`WriteResult.action/dry_run/fields/resolved/errors/warnings/uuid/code/number/posted/ok`.
- *Alias:* every old attribute (`s_name`, `c_priceRetail`, `l_variety`, `n_orderCode`, `c_ref`, `l_subGroups`, ...) reads and writes the new field.
- *Alias:* every old constructor keyword (`s_nameIn`, `l_varietyIn`, `c_priceRetailIn`, `d_countIn`, `n_value=`, `dt_assigned=`, `s_type=`, ...) and the old positional order.
- DTOs compare and hash by identity (as before). `to_dict()` uses the new names.

## Public replacements for private methods (*alias*: the old `_names` stay)
`nomenclature.fetch_batch_details/fetch_batch_last_arrivals/fetch_batch_image_metadata/fetch_batch_properties`,
`orders.find_order_ref/resolve_characteristic/print_document`.

## Other
- `Connection.tz_kiev` is a `zoneinfo` zone (`Europe/Kyiv`) that still offers `localize()` / `normalize()`.
- `oneCInteraction.log.log_sys` is a wrapper: it forwards to `logging.getLogger("oneCInteraction.<module>")` (NullHandler attached) and still
  writes `logs/system/<module>.log`, now rotated at 5 MB. `ONEC_LOG_FILES=0` turns the files off.
- `sanitize_select`: string literals are parsed before comments (`"http://x"` is no longer cut), `ПЕРВЫЕ n` is forced on every
  `ОБЪЕДИНИТЬ` part, unterminated literals are rejected.
- Not in 2.0 (planned): physical split of `orders.py` / `nomenclature.py` and a configuration profile object.

