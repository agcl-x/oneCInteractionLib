import re
import sys
import threading
from typing import Optional
from zoneinfo import ZoneInfo
from .log import log_sys
from .errors import OneCError, ReadOnlyError, NotFoundError, ValidationError
from ._com import clamp_limit, com_date, to_simple, uuid_of
from .nomenclature import NomenclatureManager
from .groups import GroupsManager
from .orders import OrdersManager
from .characteristics import CharacteristicsManager
from .categories import CategoriesManager
from .customers import CustomersManager
from .discounts import DiscountsManager
from .properties import PropertiesManager
from .analytics import AnalyticsManager
from .documents import DocumentsManager
from .catalog_edit import CatalogEditManager
from .catalog_journal import Journal
from .catalog_notdup import NotDuplicates


def mask_connection_string(s_conn: str) -> str:
    """Masks password in connection string for safe logging."""
    if not s_conn:
        return ""
    return re.sub(r"(?i)(Pwd\s*=\s*')(?:[^']|'')*(')", r"\g<1>***\g<2>", s_conn)


def quote_conn_value(s_valueIn) -> str:
    """Quotes one value of a 1C connection string: wraps it in single quotes and doubles any quote inside,
    so a password or path containing ' or ; can neither break the string nor inject extra parameters."""
    return "'" + str(s_valueIn or "").replace("'", "''") + "'"


def build_connection_string(s_pathIn=None, s_serverIn=None, s_databaseNameIn=None, s_usernameIn="", s_passwordIn="") -> str:
    q = quote_conn_value
    if s_pathIn:
        return f"File={q(s_pathIn)};Usr={q(s_usernameIn)};Pwd={q(s_passwordIn)};"
    return f"Srvr={q(s_serverIn)};Ref={q(s_databaseNameIn)};Usr={q(s_usernameIn)};Pwd={q(s_passwordIn)};"


def format_com_error(e: Exception, s_prog_id: str = "V83.COMConnector") -> str:
    """Extracts a clear, diagnostic explanation from COM or standard Python exceptions."""
    bitness = "64-bit" if sys.maxsize > 2**32 else "32-bit"

    hr = getattr(e, 'hresult', None)
    msg = getattr(e, 'strerror', None)
    exc = getattr(e, 'excepinfo', None)

    # Some pywintypes.com_error instances pack attributes inside e.args
    if hasattr(e, 'args') and isinstance(e.args, (tuple, list)) and len(e.args) >= 3:
        if hr is None:
            hr = e.args[0]
        if msg is None:
            msg = e.args[1]
        if exc is None:
            exc = e.args[2]

    desc = ""
    source = ""
    if exc and isinstance(exc, (tuple, list)):
        if len(exc) > 1 and exc[1]:
            source = str(exc[1]).strip()
        if len(exc) > 2 and exc[2]:
            desc = str(exc[2]).strip()

    # 1. Invalid Class String (0x800401F3 / -2147221005) -> Component not registered
    if hr in (-2147221005, 0x800401F3) or (msg and "invalid class string" in str(msg).lower()):
        return (
            f"COM-клас '{s_prog_id}' не зареєстровано в системі Windows (Invalid class string). "
            f"Перевірте: 1) чи встановлено платформу 1С:Підприємство на цьому ПК; "
            f"2) чи зареєстровано бібліотеку comcntr.dll (команда: regsvr32 \"<шлях_до_1c>\\bin\\comcntr.dll\"); "
            f"3) чи збігається розрядність Python ({bitness}) та встановленої 1С (32/64-bit)."
        )

    # 2. Access Denied (0x80070005 / -2147024891)
    if hr in (-2147024891, 0x80070005) or (msg and "access is denied" in str(msg).lower()):
        res = "Відмовлено в доступі COM (E_ACCESSDENIED). Перевірте права DCOM або запустіть процес від імені адміністратора."
        if desc:
            res += f" Повідомлення: {desc}"
        return res

    # 3. Server Execution Failure (0x80080005 / -2146959355)
    if hr in (-2146959355, 0x80080005):
        res = "Збій запуску COM-сервера (CO_E_SERVER_EXEC_FAILURE)."
        if desc:
            res += f" Повідомлення: {desc}"
        return res

    # 4. If 1C Connect returned detailed exception text in excepinfo
    if desc:
        if source:
            return f"{desc} (Джерело: {source})"
        return desc

    # 5. Fallback to strerror or string representation
    if msg and msg != "Exception occurred.":
        if hr is not None:
            return f"{msg} (HRESULT: {hr})"
        return str(msg)

    return str(e)


class KyivZone(ZoneInfo):
    """Europe/Kyiv as zoneinfo with the two pytz methods the 1.x code base used on `Connection.tz_kiev`."""

    def __new__(cls):
        return super().__new__(cls, "Europe/Kyiv")

    def localize(self, dt_in, is_dst=None):
        return dt_in.replace(tzinfo=self)

    def normalize(self, dt_in):
        return dt_in


class Connection:
    """Manages the COM connection to 1C and hosts managers to interact with different modules."""
    
    tz_kiev = KyivZone()

    def __init__(
        self,
        s_oneCDatabasePathIn: Optional[str] = None,
        s_usernameIn: str = "",
        s_passwordIn: str = "",
        s_serverIn: Optional[str] = None,
        s_databaseNameIn: Optional[str] = None,
        s_progIdIn: str = "V83.COMConnector",
        read_only: bool = True,
        legacy_errors: bool = False
    ):
        """Initializes connection details, saves required codes, and instantiates managers.

        read_only=True (default): every write method, including orders.push / customers.create / ...,
        raises ReadOnlyError before any call to 1C. Pass read_only=False to write.
        legacy_errors=False (default): getters raise NotFoundError / ValidationError / OneCError.
        legacy_errors=True is a transition switch: getters return None / [] / "" / False like in 1.x
        (with a DeprecationWarning) and it is removed in 3.0."""
        has_file = bool(s_oneCDatabasePathIn)
        has_server = bool(s_serverIn or s_databaseNameIn)

        if has_file and has_server:
            raise ValueError("Cannot specify both file database path and server parameters simultaneously.")
        if not has_file and not has_server:
            raise ValueError(
                "Either s_oneCDatabasePathIn (for file base) or both s_serverIn and s_databaseNameIn "
                "(for server base) must be provided."
            )
        if has_server and (not s_serverIn or not s_databaseNameIn):
            raise ValueError("Both s_serverIn and s_databaseNameIn must be provided for a server-based connection.")

        self.s_oneCDatabasePath = s_oneCDatabasePathIn
        self.s_server = s_serverIn
        self.s_database_name = s_databaseNameIn
        self.s_username = s_usernameIn
        self.s_password = s_passwordIn
        self.s_prog_id = s_progIdIn
        # Safe mode: new write methods raise ReadOnlyError unless read_only=False is passed explicitly.
        self.read_only = read_only
        self.legacy_errors = legacy_errors
                # COM objects live in the thread that connected: one Connection per thread; lock guards re-entrant use.
        self.lock = threading.RLock()
        self._owner_thread = None

        self.c_v8 = None
        self.s_last_error = ""
        self.d_price_types = {}
        
        # Save codes to self for order creation
        self.s_warehouse_code = ""
        self.s_organisation_code = ""
        self.b_write_load_fallback = False  # see _write_in_load_mode
        self.sl_price_types = ["Розничная", "Оптовая", "Закупочная"]
        # Catalog editing (connection.catalog): groups whose cards/varieties may not be changed (codes, with all subgroups),
        # where the journal lives (None = memory only), seconds a batch may run before the rest is returned as 'not_processed'.
        self.catalog_forbidden_codes = ("00000004525", "00000004661")
        self.catalog_journal_path = None
        self.catalog_not_duplicates_path = None     # JSON file with checked pairs that are not duplicates (None = memory only)
        self.catalog_time_budget = None
        self.catalog_protected_targets = ("00000004525",)     # forbidden groups that cards may be moved INTO with allow_protected_target=true
        self.catalog_property_assignments = {}      # {'card': 'assignment name', 'variety': '...'} for create_property
        self.catalog_assignment_register = {"name": "НазначенияСвойствОбъектов", "property": "Свойство", "object": "Объект"}
        # Part 2 (merging duplicates): documents that move stock, as a mapping checked against the live metadata before use:
        # {'document': name, 'table': tabular section, 'header': {field: key}, 'row': {field: key}}; keys: comment | product, from_variety,
        # to_variety, to_product, qty, warehouse. 'stock_move' (variety -> variety of another card) is a decomposition document, see catalog_com_stockmove.
        self.catalog_documents = {
            "char_correction": {"document": "КорректировкаСерийИХарактеристикТоваров", "table": "Товары", "header": {},
                                "row": {"Номенклатура": "product", "ХарактеристикаНоменклатуры": "from_variety", "НоваяХарактеристикаНоменклатуры": "to_variety",
                                        "Количество": "qty", "Склад": "warehouse"}},
            # stock_move: КомплектацияНоменклатуры, ВидОперации = разукомплектация (source variety in the header, target in «Комплектующие»)
            "stock_move": {"kind": "decompose", "document": "КомплектацияНоменклатуры", "table": "Комплектующие", "operation": "разукомплектация",
                           "issue_method": "Со склада"}}
        # attach_product_image: only these hosts (and their subdomains) may be downloaded from; empty = downloading is off
        self.catalog_image_hosts = ()
        self.catalog_image_max_bytes = 15 * 1024 * 1024
        self.catalog_image_timeout = 15
        self.catalog_image_allow_http = False
        self.catalog_image_storage = "picture"      # what is put into Хранилище: "picture" (Картинка, as the 1C card form expects) or "binary" (ДвоичныеДанные)
        self._catalog_journal = None
        self._catalog_notdup = None

        # Managers (Composition)
        self.nomenclature = NomenclatureManager(self)
        self.groups = GroupsManager(self)
        self.orders = OrdersManager(self)
        self.characteristics = CharacteristicsManager(self)
        self.categories = CategoriesManager(self)
        self.customers = CustomersManager(self)
        self.discounts = DiscountsManager(self)
        self.properties = PropertiesManager(self)
        self.analytics = AnalyticsManager(self)
        self.documents = DocumentsManager(self)
        self.catalog = CatalogEditManager(self)

    @classmethod
    def create_file(
        cls,
        s_databasePathIn: str,
        s_usernameIn: str = "",
        s_passwordIn: str = "",
        s_progIdIn: str = "V83.COMConnector",
        read_only: bool = True,
        legacy_errors: bool = False
    ) -> "Connection":
        """Factory method to create a Connection to a file-based 1C database."""
        return cls(
            s_oneCDatabasePathIn=s_databasePathIn,
            s_usernameIn=s_usernameIn,
            s_passwordIn=s_passwordIn,
            s_progIdIn=s_progIdIn,
            read_only=read_only,
            legacy_errors=legacy_errors
        )

    @classmethod
    def create_server(
        cls,
        s_serverIn: str,
        s_databaseNameIn: str,
        s_usernameIn: str = "",
        s_passwordIn: str = "",
        s_progIdIn: str = "V83.COMConnector",
        read_only: bool = True,
        legacy_errors: bool = False
    ) -> "Connection":
        """Factory method to create a Connection to a 1C:Enterprise server cluster database."""
        return cls(
            s_usernameIn=s_usernameIn,
            s_passwordIn=s_passwordIn,
            s_serverIn=s_serverIn,
            s_databaseNameIn=s_databaseNameIn,
            s_progIdIn=s_progIdIn,
            read_only=read_only,
            legacy_errors=legacy_errors
        )

    @property
    def catalog_not_duplicates(self) -> NotDuplicates:
        if self._catalog_notdup is None or self._catalog_notdup.s_path != (self.catalog_not_duplicates_path or None):
            self._catalog_notdup = NotDuplicates(self.catalog_not_duplicates_path)
        return self._catalog_notdup

    @property
    def catalog_journal(self) -> Journal:
        """Journal of catalog edits (created on first use; a file when catalog_journal_path is set)."""
        if self._catalog_journal is None or self._catalog_journal.s_path != (self.catalog_journal_path or None):
            self._catalog_journal = Journal(self.catalog_journal_path)
        return self._catalog_journal

    def describe_target(self) -> str:
        """Which database this connection points to, without credentials: 'file:<path>' or 'server:<cluster>/<name>'.
        Written to the journal and shown by the MCP health tool, so a copy and the live base cannot be mixed up."""
        if self.s_server:
            return f"server:{self.s_server}/{self.s_database_name}"
        return f"file:{self.s_oneCDatabasePath}"

    @property
    def s_connection_string(self) -> str:
        """1C COM connection string, built on demand with every value quoted (see quote_conn_value).
        Contains the password: never log it, use mask_connection_string()."""
        if getattr(self, "_s_connection_string_override", None):
            return self._s_connection_string_override
        return build_connection_string(self.s_oneCDatabasePath, self.s_server, self.s_database_name,
                                       self.s_username, self.s_password)

    @s_connection_string.setter
    def s_connection_string(self, s_valueIn: str) -> None:
        # kept for callers that assign a hand-made string (pre-1.6 attribute)
        self._s_connection_string_override = s_valueIn

    def initiate_connection(self) -> None:
        """Establishes COM connection to 1C and caches price type references."""
        # Close existing connection if any
        if self.c_v8 is not None:
            log_sys("Closing existing connection before creating a new one...")
            self.close_connection()

        s_masked = mask_connection_string(self.s_connection_string)
        log_sys(f"Trying to initiate connection ({s_masked})...")
        try:
            import pythoncom  # pywin32 is imported lazily, so the package (and its tests) import on any OS
            import win32com.client
            try:
                pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
            except Exception:
                try:
                    pythoncom.CoInitialize()
                except Exception:
                    pass
            c_connector = win32com.client.Dispatch(self.s_prog_id)
        except Exception as e:
            s_reason = format_com_error(e, self.s_prog_id)
            log_sys(f"Failed to initialize COM connector '{self.s_prog_id}': {s_reason}", 1)
            self.s_last_error = s_reason
            self.c_v8 = None
            return

        try:
            self.c_v8 = c_connector.Connect(self.s_connection_string)
            if not self.c_v8:
                s_reason = "1C Connect() returned None (no active connection object)."
                log_sys(f"Failed to connect to 1C ({s_masked}): {s_reason}", 1)
                self.s_last_error = s_reason
                self.c_v8 = None
                return

            self.s_last_error = ""
            self._owner_thread = threading.get_ident()
            log_sys(f"Successfully connected to 1C ({s_masked}).")
        except Exception as e:
            s_reason = format_com_error(e, self.s_prog_id)
            log_sys(f"Failed to connect to 1C ({s_masked}): {s_reason}", 1)
            self.s_last_error = s_reason
            self.c_v8 = None
            return

        # Cache price types safely without aborting a valid connection on failure
        try:
            self._cache_price_types()
        except Exception as e:
            log_sys(f"Warning: Failed to cache price types after connection: {e}", 1)

    def _cache_price_types(self) -> None:
        """Caches references for retail and wholesale price types from 1C catalog."""
        if not self.c_v8:
            return
        
        log_sys("Caching price types...")
        for s_ptName in self.sl_price_types:
            self.get_price_type_ref(s_ptName)

    def get_price_type_ref(self, s_nameIn: str):
        """Returns the cached price type reference, or queries 1C if not yet cached."""
        if s_nameIn in self.d_price_types:
            return self.d_price_types[s_nameIn]
        
        if not self.c_v8:
            return None

        try:
            c_query = self.c_v8.NewObject("Query")
            c_query.Text = "SELECT Ссылка FROM Справочник.ТипыЦенНоменклатуры WHERE Наименование = &Name"
            c_query.SetParameter("Name", s_nameIn)
            c_ptExec = c_query.Execute()
            if c_ptExec is not None and not c_ptExec.IsEmpty():
                c_ptRes = c_ptExec.Select()
                c_ptRes.Next()
                self.d_price_types[s_nameIn] = c_ptRes.Ссылка
                return c_ptRes.Ссылка
            else:
                log_sys(f"Cannot find price type '{s_nameIn}' in 1C constants/catalog", 1)
                return self.c_v8.String("")
        except Exception as e:
            log_sys(f"Error fetching price type '{s_nameIn}': {e}", 1)
            return self.c_v8.String("")

    def close_connection(self) -> None:
        """Closes the COM connection and uninitializes PythonCOM."""
        log_sys("Closing 1C connection...")
        self.c_v8 = None
        #pythoncom.CoUninitialize()
        log_sys("1C connection closed successfully.")

    # ---- context manager -------------------------------------------------
    def __enter__(self) -> "Connection":
        self.initiate_connection()
        if not self.c_v8:
            raise OneCError(f"Не вдалося підключитися до 1С: {self.s_last_error}")
        return self

    def __exit__(self, c_excTypeIn, c_excIn, c_tbIn) -> bool:
        self.close_connection()
        return False

    # ---- safety helpers for managers -------------------------------------
    def require_connection(self):
        """Returns the live COM object or raises OneCError (also when used from a foreign thread)."""
        if not self.c_v8:
            raise OneCError("Немає з'єднання з 1С. Викличте initiate_connection() або використайте 'with Connection(...)'.")
        if self._owner_thread is not None and self._owner_thread != threading.get_ident():
            raise OneCError("COM-з'єднання створено в іншому потоці: створіть окремий Connection для кожного потоку.")
        return self.c_v8

    def require_c_v8(self):
        """Live COM object or OneCError. Unlike require_connection() it does not check the owner thread,
        so legacy managers keep working for callers that share one Connection between threads."""
        if not self.c_v8:
            raise OneCError("Немає з'єднання з 1С. Викличте initiate_connection() або використайте 'with Connection(...)'.")
        return self.c_v8

    def guard_legacy_write(self, s_methodIn: str) -> None:
        """Guard for the pre-1.6 write methods (orders.push, customers.create, ...). Same as guard_write()."""
        if self.read_only:
            raise ReadOnlyError(f"{s_methodIn}: з'єднання працює в режимі «тільки читання» (read_only=True). "
                                f"Створіть Connection(..., read_only=False), щоб дозволити запис.")

    def guard_write(self, b_dryRunIn: bool = False) -> None:
        """Raises ReadOnlyError for a real write in read_only mode. Dry runs write nothing and are always allowed."""
        if self.read_only and not b_dryRunIn:
            raise ReadOnlyError("З'єднання працює в режимі «тільки читання» (read_only=True). Запис вимкнено.")

    @staticmethod
    def _selection_value(c_selIn, n_indexIn: int, s_nameIn: str):
        """Column value by INDEX: a column named like a method of the selection ('Количество', 'Следующий', 'Получить') would come back as
        '<bound method ...>' when read by attribute. Falls back to the attribute only when Get is unavailable."""
        try:
            return c_selIn.Get(n_indexIn)
        except Exception:  # noqa: BLE001
            return getattr(c_selIn, s_nameIn)

    def query_rows(self, s_textIn: str, d_paramsIn: dict = None, n_limitIn: int = None) -> list:
        """Runs a 1C query and returns a list of dicts with JSON-safe values (column name -> value).
        At most n_limitIn rows are read (default 1000). Parameters go through Query.SetParameter."""
        n_limit = clamp_limit(n_limitIn)
        c_v8 = self.require_connection()
        with self.lock:
            try:
                c_query = c_v8.NewObject("Query")
                c_query.Text = s_textIn
                for s_key, c_val in (d_paramsIn or {}).items():
                    c_query.SetParameter(s_key, com_date(c_val) if hasattr(c_val, "tzinfo") else c_val)
                c_result = c_query.Execute()
                if c_result is None or c_result.IsEmpty():
                    return []
                c_cols = c_result.Columns
                l_names = [str(c_cols.Get(i).Name) for i in range(c_cols.Count())]
                c_sel = c_result.Select()
                l_rows = []
                while c_sel.Next() and len(l_rows) < n_limit:
                    # columns aliased '...Ref' come back as the UUID string of the reference (not its presentation)
                    l_vals = [self._selection_value(c_sel, i, s) for i, s in enumerate(l_names)]
                    l_rows.append({s: (uuid_of(c_v8, c) if s.endswith("Ref") else to_simple(c_v8, c)) for s, c in zip(l_names, l_vals)})
                return l_rows
            except OneCError:
                raise
            except Exception as e:
                raise OneCError(f"Помилка запиту до 1С: {format_com_error(e, self.s_prog_id)}") from e

    def find_ref(self, s_catalogIn: str, s_nameIn: str = "", s_codeIn: str = "", s_whatIn: str = ""):
        """Finds a catalog item by code or exact name; raises NotFoundError (Ukrainian text) when missing."""
        c_cat = getattr(self.require_connection().Catalogs, s_catalogIn)
        c_ref = c_cat.FindByCode(s_codeIn) if s_codeIn else c_cat.FindByDescription(s_nameIn, True)
        if c_ref.IsEmpty():
            raise NotFoundError(f"{s_whatIn or s_catalogIn} '{s_codeIn or s_nameIn}' не знайдено в довіднику {s_catalogIn}.")
        return c_ref

    def find_by_uuid(self, s_catalogIn: str, s_uuidIn: str, s_whatIn: str = ""):
        c_v8 = self.require_connection()
        try:
            c_ref = getattr(c_v8.Catalogs, s_catalogIn).GetRef(c_v8.NewObject("UUID", s_uuidIn))
        except Exception:
            c_ref = None
        if c_ref is None or c_ref.IsEmpty():
            raise NotFoundError(f"{s_whatIn or s_catalogIn} з UUID '{s_uuidIn}' не знайдено.")
        return c_ref

    def first_ref(self, s_textIn: str, d_paramsIn: dict = None):
        """Runs a query returning a reference in column `Ref`; returns the first COM reference or None."""
        c_v8 = self.require_connection()
        with self.lock:
            c_query = c_v8.NewObject("Query")
            c_query.Text = s_textIn
            for s_key, c_val in (d_paramsIn or {}).items():
                c_query.SetParameter(s_key, c_val)
            c_res = c_query.Execute()
            if c_res is None or c_res.IsEmpty():
                return None
            c_sel = c_res.Select()
            c_sel.Next()
            return c_sel.Ref

    def find_enum(self, s_enumIn: str, s_textIn: str, s_whatIn: str = ""):
        """Enum value by its metadata name (e.g. НДС20) or by presentation (e.g. '20%')."""
        c_v8 = self.require_connection()
        try:
            return getattr(getattr(c_v8.Enums, s_enumIn), s_textIn)
        except Exception:
            pass
        c_query = c_v8.NewObject("Query")
        c_query.Text = f"SELECT Ссылка AS Val FROM Перечисление.{s_enumIn}"
        c_res = c_query.Execute()
        if c_res is not None and not c_res.IsEmpty():
            c_sel = c_res.Select()
            while c_sel.Next():
                if str(c_v8.String(c_sel.Val)) == s_textIn:
                    return c_sel.Val
        raise NotFoundError(f"{s_whatIn or s_enumIn} '{s_textIn}' не знайдено в переліку {s_enumIn}.")

    def com_write(self, c_objIn, s_whatIn: str, c_modeIn=None) -> None:
        """Writes a 1C object; converts COM failures into OneCError."""
        self._take_user_messages()                    # messages of earlier operations are not the reason of this failure
        try:
            c_objIn.Write() if c_modeIn is None else c_objIn.Write(c_modeIn)
        except Exception as e:
            # the reason of the FIRST attempt is the one that matters: read it before any retry can replace the message queue
            s_why = format_com_error(e, self.s_prog_id)
            l_msgs = self._take_user_messages() or self._filling_messages(c_objIn)
            if l_msgs:
                s_why += " | Повідомлення 1С: " + "; ".join(m for m in l_msgs if m not in s_why)
            if self.b_write_load_fallback and self._load_mode_allowed(c_objIn, c_modeIn) and self._write_in_load_mode(c_objIn, c_modeIn):
                return
            raise OneCError(f"Не вдалося записати {s_whatIn}: {s_why}") from e

    def _load_mode_allowed(self, c_objIn, c_modeIn) -> bool:
        """The data-exchange load mode only fits a plain write: posting (and undoing it) is forbidden in that mode, and the retry would
        hide the real error. Allowed: no mode, or exactly DocumentWriteMode.Write."""
        if c_modeIn is None:
            return True
        try:
            return bool(c_modeIn == self.c_v8.DocumentWriteMode.Write)
        except Exception:
            return False

    def _take_user_messages(self) -> list:
        """Messages that 1C code put in the user message queue (Сообщить in posting handlers: the real reason of a refused posting);
        reading clears the queue. Never raises."""
        try:
            c_v8 = self.c_v8
            c_fn = getattr(c_v8, "ПолучитьСообщенияПользователю", None) or getattr(c_v8, "GetUserMessages")
            l_out = []
            for c_m in c_fn(True):
                s_text = str(c_m.Текст).strip()
                if s_text and s_text not in l_out:
                    l_out.append(s_text)
            return l_out
        except Exception:
            return []

    def _filling_messages(self, c_objIn) -> list:
        """Messages of the standard filling check of an object (what is not filled); empty when it passes or is not available."""
        try:
            if hasattr(c_objIn, "ПроверитьЗаполнение") and not c_objIn.ПроверитьЗаполнение():
                return self._take_user_messages()
        except Exception:
            pass
        return []

    def _write_in_load_mode(self, c_objIn, c_modeIn=None) -> bool:
        """Retry for objects whose before-write subscriptions fail over COM (e.g. 'передачі з клієнта на сервер мутабельного значення'):
        writes with ОбменДанными.Загрузка = True, i.e. WITHOUT the configuration's before/on-write handlers. Enabled only by
        Connection.b_write_load_fallback (MCP: ONEC_WRITE_LOAD_FALLBACK=1). Returns True when the write succeeded."""
        try:
            c_objIn.ОбменДанными.Загрузка = True
            if getattr(c_objIn, "IsNew", None) and c_objIn.IsNew() and hasattr(c_objIn, "SetNewCode") and not getattr(c_objIn, "Код", ""):
                c_objIn.SetNewCode()
            c_objIn.Write() if c_modeIn is None else c_objIn.Write(c_modeIn)
            log_sys("Object written in data-exchange load mode (handlers skipped)", 1)
            return True
        except Exception as e:
            log_sys(f"Load-mode write fallback failed too: {format_com_error(e, self.s_prog_id)}", 1)
            try:
                c_objIn.ОбменДанными.Загрузка = False          # the object must not stay in load mode for the caller's next write
            except Exception:
                pass
            return False

    def health_check(self, b_reconnectIn: bool = True) -> dict:
        """Runs 'SELECT 1'; on failure tries to reconnect once. Returns {'ok', 'reconnected', 'error'}."""
        def _ping() -> str:
            try:
                self.query_rows("SELECT 1 AS One", n_limitIn=1)
                return ""
            except OneCError as e:
                return str(e)

        s_err = _ping()
        if not s_err:
            return {"ok": True, "reconnected": False, "error": ""}
        if not b_reconnectIn:
            return {"ok": False, "reconnected": False, "error": s_err}
        log_sys(f"health_check failed ({s_err}). Reconnecting...", 1)
        self.initiate_connection()
        s_err = _ping() if self.c_v8 else (self.s_last_error or s_err)
        return {"ok": not s_err, "reconnected": not s_err, "error": s_err}

    _KINDS = ("Справочники", "Документы", "РегистрыНакопления", "РегистрыСведений")

    def describe_metadata(self, s_kindIn: str, s_nameIn: str = "") -> list:
        """Lists metadata objects of a kind with their attributes (registers: dimensions/resources too,
        documents: tabular sections too). s_nameIn narrows to one object. Read only."""
        if s_kindIn not in self._KINDS:
            raise ValidationError(f"Невідомий вид метаданих '{s_kindIn}'. Допустимі: {', '.join(self._KINDS)}.")
        c_v8 = self.require_connection()

        def _names(c_coll) -> list:
            return [{"name": str(c_coll.Получить(i).Имя), "synonym": str(c_coll.Получить(i).Синоним)}
                    for i in range(c_coll.Количество())]

        l_out = []
        with self.lock:
            try:
                c_kind = getattr(c_v8.Метаданные, s_kindIn)
                for i in range(c_kind.Количество()):
                    c_obj = c_kind.Получить(i)
                    if s_nameIn and str(c_obj.Имя) != s_nameIn:
                        continue
                    d_obj = {"name": str(c_obj.Имя), "synonym": str(c_obj.Синоним), "attributes": _names(c_obj.Реквизиты)}
                    if s_kindIn in ("РегистрыНакопления", "РегистрыСведений"):
                        d_obj["dimensions"] = _names(c_obj.Измерения)
                        d_obj["resources"] = _names(c_obj.Ресурсы)
                    if s_kindIn == "Документы":
                        d_obj["tabular_sections"] = [
                            {**d, "attributes": _names(c_obj.ТабличныеЧасти.Получить(j).Реквизиты)}
                            for j, d in enumerate(_names(c_obj.ТабличныеЧасти))]
                    l_out.append(d_obj)
            except Exception as e:
                raise OneCError(f"Не вдалося прочитати метадані: {format_com_error(e, self.s_prog_id)}") from e
        if s_nameIn and not l_out:
            raise NotFoundError(f"Об'єкт метаданих '{s_nameIn}' ({s_kindIn}) не знайдено.")
        return l_out

    # normalised name (lower case, no spaces/underscores) -> (1C table, is_enum)
    _CATALOGS = {
        "warehouses": ("Справочник.Склады", False), "склады": ("Справочник.Склады", False), "склади": ("Справочник.Склады", False),
        # units come from the classifier: ЕдиницыИзмерения is per-product in УТ 10.3, the classifier is what create() accepts by name
        "units": ("Справочник.КлассификаторЕдиницИзмерения", False), "единицыизмерения": ("Справочник.КлассификаторЕдиницИзмерения", False), "одиниці": ("Справочник.КлассификаторЕдиницИзмерения", False),
        "pricetypes": ("Справочник.ТипыЦенНоменклатуры", False), "типыценноменклатуры": ("Справочник.ТипыЦенНоменклатуры", False), "видицін": ("Справочник.ТипыЦенНоменклатуры", False),
        "nomenclaturekinds": ("Справочник.ВидыНоменклатуры", False), "видыноменклатуры": ("Справочник.ВидыНоменклатуры", False), "видиноменклатури": ("Справочник.ВидыНоменклатуры", False),
        "vatrates": ("Перечисление.СтавкиНДС", True), "ставкиндс": ("Перечисление.СтавкиНДС", True), "ставкипдв": ("Перечисление.СтавкиНДС", True),
        "organizations": ("Справочник.Организации", False), "организации": ("Справочник.Организации", False), "організації": ("Справочник.Организации", False),
    }

    def get_catalog(self, s_nameIn: str, n_limitIn: int = 1000) -> list:
        """Simple reference lists for hints: warehouses, units, price_types, nomenclature_kinds, vat_rates, organizations.
        Returns [{'code', 'name'}] (VAT rates: code is empty). Read only."""
        t_cat = self._CATALOGS.get(re.sub(r"[\s_\-]", "", s_nameIn or "").lower())
        if not t_cat:
            raise ValidationError(f"Невідомий довідник '{s_nameIn}'. Допустимі: warehouses, units, price_types, nomenclature_kinds, vat_rates, organizations.")
        s_table, b_enum = t_cat
        n_limit = clamp_limit(n_limitIn)
        if b_enum:
            l_rows = self.query_rows(f"SELECT TOP {n_limit} Ссылка AS Val FROM {s_table}", n_limitIn=n_limit)
            return [{"code": "", "name": r["Val"]} for r in l_rows]
        l_rows = self.query_rows(
            f"SELECT TOP {n_limit} Код AS Code, Наименование AS Name FROM {s_table} "
            f"WHERE ПометкаУдаления = ЛОЖЬ ORDER BY Наименование", n_limitIn=n_limit)
        return [{"code": r["Code"], "name": r["Name"]} for r in l_rows]
