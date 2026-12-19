# Changelog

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
