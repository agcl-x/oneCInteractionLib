import os
import tempfile
from typing import Optional
from datetime import datetime, date, timezone
from .log import log_sys
from .errors import OneCError, NotFoundError, ValidationError
from ._compat import legacy_result
from . import structures

class OrdersManager:
    def __init__(self, c_connectionIn):
        self.c_connection = c_connectionIn

    @property
    def c_v8(self):
        return self.c_connection.c_v8

    @legacy_result(lambda: "")
    def push(self, c_orderObjIn, b_postIn: bool = True) -> str:
        """Pushes a new customer order to 1C database, returning the created order number or empty string.
        b_postIn=False saves the document without posting (default True keeps the legacy behaviour)."""
        self.c_connection.guard_legacy_write("orders.push")
        self.c_connection.require_c_v8()
            
        if not self.c_connection.s_warehouse_code or not self.c_connection.s_organisation_code:
            raise ValidationError("Failed to push order: No warehouse code and/or organisation code")

        try:
            c_newOrder = self.c_v8.Documents.ЗаказПокупателя.CreateDocument()
            log_sys("Client order was created. Start adding metadata")
            
            # Warehouse
            try:
                log_sys("Trying to get warehouse...")
                c_warehouseRef = self.c_v8.Catalogs.Склады.FindByCode(self.c_connection.s_warehouse_code)
                if c_warehouseRef.IsEmpty():
                    log_sys(f"Can't find main warehouse by code: {self.c_connection.s_warehouse_code}. Returning \"\"", 1)
                c_newOrder.СкладГруппа = c_warehouseRef
            except Exception as e:
                raise OneCError(f"Failed main warehouse finding: {e}") from e

            # Date
            log_sys("Trying to add date to order...")
            try:
                if getattr(c_orderObjIn, "dt_date", None) is not None:
                    order_date = c_orderObjIn.dt_date
                    if order_date.tzinfo is not None:
                        local_dt = order_date.astimezone(self.c_connection.tz_kiev)
                    else:
                        local_dt = self.c_connection.tz_kiev.localize(order_date)
                    log_sys(f"Date from order object resolved to Kyiv time: {local_dt}")
                else:
                    local_dt = datetime.now(self.c_connection.tz_kiev)
                    log_sys(f"Current Kyiv date/time resolved: {local_dt}")

                # Note: VT_DATE in COM is treated by pywin32 as UTC. If a naive datetime is passed,
                # pywin32 converts it from local time to UTC by subtracting the timezone offset (-3h in summer).
                # Since 1C expects the raw wall-clock time without timezone adjustments, we explicitly set
                # tzinfo=timezone.utc so pywin32 passes the local wall-clock numbers directly to 1C.
                c_newOrder.Дата = local_dt.replace(tzinfo=timezone.utc)
                log_sys(f"Date successfully added: {local_dt.strftime('%d.%m.%Y %H:%M:%S')}")
            except Exception as e:
                log_sys(f"Failed to set date ({e}), trying fallback", 1)
                try:
                    c_newOrder.Дата = datetime.now(self.c_connection.tz_kiev).replace(tzinfo=timezone.utc)
                except Exception:
                    pass

            # Client / Counteragent
            c_clientRef = None
            c_customer = getattr(c_orderObjIn, "c_orderCustomer", None)
            
            if c_customer:
                log_sys("Customer structure found in order. Trying to resolve counteragent in 1C...")
                try:
                    # 1. Try by code if present
                    if c_customer.s_customerCode:
                        log_sys(f"Searching customer by code: {c_customer.s_customerCode}")
                        c_ref = self.c_v8.Catalogs.Контрагенты.FindByCode(c_customer.s_customerCode)
                        if not c_ref.IsEmpty():
                            c_clientRef = c_ref
                            log_sys("Customer found by code.")
                    
                    # 2. If not found or code is empty, create a new counterparty
                    if not c_clientRef:
                        log_sys("Customer not found in 1C. Attempting to create a new counterparty...")
                        s_newCode = self.c_connection.customers.create(c_customer)
                        if s_newCode:
                            c_ref = self.c_v8.Catalogs.Контрагенты.FindByCode(s_newCode)
                            if not c_ref.IsEmpty():
                                c_clientRef = c_ref
                                log_sys("New customer created and resolved.")
                except Exception as e:
                    log_sys(f"Failed to resolve customer: {e}.", 1)
            
            if not c_clientRef or c_clientRef.IsEmpty():
                raise OneCError("Customer reference is empty or not resolved in 1C")

            try:
                c_newOrder.Контрагент = c_clientRef
                s_role = getattr(c_orderObjIn.c_orderCustomer, "s_role", "")
                self.c_connection.customers.ensure_default_contract(c_clientRef, s_role)
                c_newOrder.ДоговорКонтрагента = c_clientRef.ОсновнойДоговорКонтрагента
                log_sys("Contragent and ContragentContract successfully added to order")
            except Exception as e:
                raise OneCError(f"Failed adding contragent/contract reference to order: {e}") from e

            # Organisation
            log_sys("Trying to add organisation to order...")
            c_newOrder.Организация = self.c_v8.Catalogs.Организации.FindByCode(self.c_connection.s_organisation_code)
            if c_newOrder.Организация.IsEmpty():
                raise OneCError("Failed adding organisation")
            log_sys("Organisation successfully added to order")

            # Bank Account
            log_sys("Trying to get organisation bank account...")
            c_orgAcc = c_newOrder.Организация.ОсновнойБанковскийСчет
            if not c_orgAcc.IsEmpty():
                log_sys("Bank account successfully got. Trying to add to order...")
                try:
                    c_newOrder.СтруктурнаяЕдиница = c_orgAcc
                    log_sys(f"Bank account successfully added to order: {c_orgAcc.Description}")
                except Exception as e:
                    log_sys(f"Failed adding bank account to order: {e}", 1)
            else:
                log_sys("Failed getting bank account", 1)

            # Currency
            log_sys("Trying to get currency...")
            c_currencyRef = self.c_v8.Catalogs.Валюты.FindByCode("980")
            if c_currencyRef.IsEmpty():
                log_sys("Failed getting currency", 1)
            c_newOrder.ВалютаДокумента = c_currencyRef
            log_sys("Currency successfully added to order")

            # Price Type
            log_sys("Trying to get price type...")
            s_price_type_name = getattr(c_orderObjIn, "s_price_type", "")
            if not s_price_type_name:
                s_role = getattr(c_orderObjIn.c_orderCustomer, "s_role", "")
                if s_role in ["wholesaler", "manager"]:
                    s_price_type_name = "Оптовая"
                else:
                    s_price_type_name = "Розничная"
            c_priceTypeRef = self.c_connection.get_price_type_ref(s_price_type_name)
            c_newOrder.ТипЦен = c_priceTypeRef
            log_sys(f"Price type ({s_price_type_name}) successfully added to order")

            # Exchange rate settings
            c_newOrder.КурсВзаиморасчетов = 1.0
            c_newOrder.КратностьВзаиморасчетов = 1
            log_sys("КурсВзаиморасчетов, КратностьВзаиморасчетов successfully added to order")

            # Order Items List
            log_sys("Parsing orderItemList")
            for c_item in c_orderObjIn.l_orderItemsList:
                log_sys(f"Trying to get nomenclature by code ({c_item.s_productCode})")
                c_nomRef = self.c_v8.Catalogs.Номенклатура.FindByCode(c_item.s_productCode)

                if c_nomRef.IsEmpty():
                    log_sys("Nomenclature not found, skipping...")
                    continue

                log_sys("Nomenclature successfully fetched")
                
                # Extract characteristic and resolve reference
                s_char_uuid = getattr(c_item.c_variety, "s_char_uuid", "") if getattr(c_item, "c_variety", None) is not None else ""
                c_charRef = None

                full_parts = []
                val_parts = []
                if getattr(c_item, "c_variety", None) is not None:
                    for char in c_item.c_variety.l_characteristics:
                        if char.s_value:
                            val_parts.append(char.s_value)
                            if char.s_name:
                                full_parts.append(f"{char.s_name}: {char.s_value}")
                            else:
                                full_parts.append(char.s_value)

                s_itemProp = ", ".join(full_parts) if full_parts else ", ".join(val_parts)
                s_itemProp_vals = ", ".join(val_parts)

                # 1. First priority: Resolve characteristic by UUID
                if s_char_uuid:
                    try:
                        log_sys(f"Resolving characteristic by UUID: {s_char_uuid}")
                        c_uid = self.c_v8.NewObject("УникальныйИдентификатор", s_char_uuid)
                        c_ref = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.GetRef(c_uid)
                        if c_ref is not None and not c_ref.IsEmpty() and c_ref.GetObject() is not None:
                            c_charRef = c_ref
                            log_sys(f"Characteristic successfully resolved by UUID: {s_char_uuid}")
                        else:
                            log_sys(f"Characteristic with UUID '{s_char_uuid}' not found or empty object in 1C.", 1)
                    except Exception as e:
                        log_sys(f"UUID characteristic lookup failed ({s_char_uuid}): {e}. Falling back to text search.", 1)

                # 2. Second priority: Fallback to text search
                if c_charRef is None or c_charRef.IsEmpty():
                    log_sys(f"Trying to get nomenclature characteristic by text ({s_itemProp})")
                    c_charRef = self.resolve_characteristic(c_nomRef, s_itemProp)
                    if c_charRef.IsEmpty() and s_itemProp_vals and s_itemProp_vals != s_itemProp:
                        log_sys(f"Trying fallback characteristic search by values only ({s_itemProp_vals})")
                        c_charRef = self.resolve_characteristic(c_nomRef, s_itemProp_vals)
                
                # Fetch price
                log_sys("Trying to get nomenclature price...")
                try:
                    # Determine price type to use from order object
                    s_price_type_name = getattr(c_orderObjIn, "s_price_type", "")
                    if not s_price_type_name:
                        s_price_type_name = "Розничная"

                    def get_variety_price(variety):
                        # Try to match by s_type of the Price object only if it has a non-zero value
                        for price_attr in ["c_priceRetail", "c_priceOpt", "c_pricePurchase"]:
                            price_obj = getattr(variety, price_attr, None)
                            if price_obj and price_obj.s_type == s_price_type_name and price_obj.n_value > 0.0:
                                return price_obj.n_value
                        # Fallback mappings based on standard names
                        if s_price_type_name == "Оптовая":
                            n_val = variety.c_priceOpt.n_value
                        elif s_price_type_name == "Закупочная":
                            n_val = variety.c_pricePurchase.n_value
                        else:
                            n_val = variety.c_priceRetail.n_value
                        # Last-resort: if named type is 0, return first non-zero price
                        if n_val == 0.0:
                            for price_attr in ["c_priceRetail", "c_priceOpt", "c_pricePurchase"]:
                                price_obj = getattr(variety, price_attr, None)
                                if price_obj and price_obj.n_value > 0.0:
                                    return price_obj.n_value
                        return n_val

                    # 1. Price from variety passed in c_item
                    n_passedPrice = 0.0
                    has_variety = getattr(c_item, "c_variety", None) is not None
                    if has_variety:
                        n_passedPrice = get_variety_price(c_item.c_variety)

                    # 2. Get the actual price from 1C
                    n_1cPrice = 0.0
                    try:
                        c_tempNom = self.c_connection.nomenclature.get(s_codeIn=c_item.s_productCode)
                        if c_tempNom and c_tempNom.l_variety:
                            c_foundVariety = None
                            # Sets of tokens/values for flexible order-independent matching
                            s_itemProp_vals_set = {v.strip().lower() for v in s_itemProp_vals.split(", ") if v.strip()} if s_itemProp_vals else set()
                            s_itemProp_full_set = {v.strip().lower() for v in s_itemProp.split(", ") if v.strip()} if s_itemProp else set()

                            for c_variety in c_tempNom.l_variety:
                                # 2.1 Match by char UUID if available
                                if s_char_uuid and getattr(c_variety, "s_char_uuid", "") == s_char_uuid:
                                    c_foundVariety = c_variety
                                    break

                                if not s_itemProp:
                                    c_foundVariety = c_variety
                                    break
                                
                                v_vals = [c.s_value for c in c_variety.l_characteristics if c.s_value]
                                v_full = [f"{c.s_name}: {c.s_value}" for c in c_variety.l_characteristics if c.s_value]
                                v_vals_set = {v.strip().lower() for v in v_vals if v.strip()}
                                v_full_set = {v.strip().lower() for v in v_full if v.strip()}

                                if (s_itemProp in v_vals
                                    or s_itemProp == ", ".join(v_vals)
                                    or s_itemProp == ", ".join(v_full)
                                    or (s_itemProp_vals and (s_itemProp_vals == ", ".join(v_vals) or s_itemProp_vals in v_vals))
                                    or (s_itemProp_vals_set and s_itemProp_vals_set == v_vals_set)
                                    or (s_itemProp_full_set and s_itemProp_full_set == v_full_set)
                                    or (s_itemProp_vals_set and v_vals_set and s_itemProp_vals_set.issubset(v_vals_set))
                                    or (s_itemProp_vals_set and v_vals_set and v_vals_set.issubset(s_itemProp_vals_set))):
                                    c_foundVariety = c_variety
                                    break

                                for c_char in c_variety.l_characteristics:
                                    c_full_val = f"{c_char.s_name}: {c_char.s_value}".strip().lower()
                                    c_val_only = c_char.s_value.strip().lower()
                                    if (c_val_only == s_itemProp.strip().lower() 
                                        or c_full_val == s_itemProp.strip().lower()
                                        or (s_itemProp_vals and c_val_only == s_itemProp_vals.strip().lower())):
                                        c_foundVariety = c_variety
                                        break
                                if c_foundVariety:
                                    break
                            
                            if c_foundVariety:
                                n_1cPrice = get_variety_price(c_foundVariety)
                            else:
                                log_sys(
                                    f"Variety not matched for {c_item.s_productCode} "
                                    f"(uuid='{s_char_uuid}', prop='{s_itemProp}'). "
                                    f"n_1cPrice stays 0 -> will use B2B fallback.",
                                    1
                                )
                    except Exception as e:
                        log_sys(f"Failed to fetch actual 1C price for comparison: {e}", 1)

                    # 3. Compare and set final actual price
                    if has_variety:
                        if n_1cPrice > 0.0:
                            log_sys(f"Comparing variety price ({n_passedPrice}) with 1C price ({n_1cPrice}) for {c_item.s_productCode}")
                            if abs(n_passedPrice - n_1cPrice) > 0.01:
                                log_sys(f"Price mismatch detected for {c_item.s_productCode}: variety price is {n_passedPrice}, but 1C price is {n_1cPrice}. Using 1C price.", 1)
                            n_actualPrice = n_1cPrice
                        else:
                            log_sys(f"Could not fetch 1C price for {c_item.s_productCode} or price is 0. Using variety price ({n_passedPrice}).")
                            n_actualPrice = n_passedPrice
                    else:
                        n_actualPrice = n_1cPrice if n_1cPrice > 0.0 else n_passedPrice

                    # Final fallback: if n_actualPrice is still 0.0 but n_passedPrice > 0.0
                    if n_actualPrice == 0.0 and n_passedPrice > 0.0:
                        n_actualPrice = n_passedPrice
                except Exception as e:
                    log_sys(f"Cannot get nomenclature price: {e}. Setting price to passedPrice or 0", 1)
                    n_actualPrice = n_passedPrice if 'n_passedPrice' in locals() and n_passedPrice > 0.0 else 0.0

                log_sys("Creating new orderItem table row. Trying to add new nomenclature...")
                try:
                    c_row = c_newOrder.Товары.Add()
                    c_row.ЕдиницаИзмерения = c_nomRef.ЕдиницаХраненияОстатков
                    c_row.Номенклатура = c_nomRef
                    c_row.ХарактеристикаНоменклатуры = c_charRef
                    c_row.Количество = int(c_item.n_productCount)
                    c_row.Коэффициент = 1
                    c_row.Цена = float(n_actualPrice)
                    c_row.Сумма = float(c_row.Количество * c_row.Цена)

                    # Apply 20% discount for dropshippers
                    s_role = getattr(c_orderObjIn.c_orderCustomer, "s_role", "")
                    if s_role == "dropshipper":
                        try:
                            c_row.ПроцентСкидкиНаценки = 20.0
                        except Exception:
                            try:
                                c_row.ПроцентРучнойСкидки = 20.0
                            except Exception:
                                pass
                        c_row.Сумма = float(c_row.Количество * c_row.Цена * 0.8)

                    log_sys("Nomenclature was successfully added")
                except Exception as e:
                    log_sys(f"Failed adding nomenclature: {e}", 1)
                
            # Set comment from Order structure (controlled by B2B)
            s_base_comment = getattr(c_orderObjIn, "s_comment", "") or ""
            s_extra_parts = []
            s_ttn = getattr(c_orderObjIn, "s_TTN", "")
            s_status = getattr(c_orderObjIn, "s_status", "")
            if s_ttn:
                s_extra_parts.append(f"ТТН: {s_ttn}")
            if s_status:
                s_extra_parts.append(f"Статус: {s_status}")
            s_full_comment = s_base_comment
            if s_extra_parts:
                s_full_comment = (s_base_comment + (" | " if s_base_comment else "") + " | ".join(s_extra_parts)).strip(" |")
            c_newOrder.Комментарий = s_full_comment
            log_sys(f"Order comment: {s_full_comment}")

            try:
                log_sys("Everything done. Trying to post order..." if b_postIn else "Everything done. Saving order without posting...")
                c_newOrder.Write(self.c_v8.DocumentWriteMode.Posting if b_postIn else self.c_v8.DocumentWriteMode.Write)
                log_sys(f"Order was successfully posted. Code: {c_newOrder.Номер}")
                c_orderObjIn.n_orderCode = c_newOrder.Номер
                try:
                    c_orderObjIn.s_uuid = str(self.c_v8.String(c_newOrder.Ref.UUID())).lower()
                except Exception as ue:
                    log_sys(f"Could not extract order UUID: {ue}", 1)
                return c_newOrder.Номер
            except Exception as e:
                try:
                    log_sys(f"Failed posting order ({e}). Trying to save it...")
                    c_newOrder.Write(self.c_v8.DocumentWriteMode.Write)
                    log_sys(f"Order was successfully saved. Returning code: {c_newOrder.Номер}")
                    c_orderObjIn.n_orderCode = c_newOrder.Номер
                    try:
                        c_orderObjIn.s_uuid = str(self.c_v8.String(c_newOrder.Ref.UUID())).lower()
                    except Exception as ue:
                        log_sys(f"Could not extract order UUID: {ue}", 1)
                    return c_newOrder.Номер
                except Exception as e2:
                    raise OneCError(f"Failed saving order: {e2}") from e2

        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Unexpected error in posting order: {e}") from e

    def _parse_order_ref(self, c_orderRef):
        """Helper to parse a 1C ЗаказПокупателя reference or object into structures.Order."""
        if not c_orderRef or c_orderRef.IsEmpty():
            return None

        try:
            c_orderObj1c = c_orderRef.GetObject()
            if not c_orderObj1c:
                return None

            s_code = str(c_orderObj1c.Номер)
            s_uuid = ""
            try:
                s_uuid = str(self.c_v8.String(c_orderRef.UUID())).lower()
            except Exception as ue:
                log_sys(f"Failed to get UUID for order {s_code}: {ue}", 1)

            dt_order_date = None
            try:
                raw_dt = c_orderObj1c.Дата
                if raw_dt:
                    dt_order_date = datetime(raw_dt.year, raw_dt.month, raw_dt.day, raw_dt.hour, raw_dt.minute, raw_dt.second)
            except Exception as e:
                log_sys(f"Failed to parse order date: {e}", 1)

            s_comment = ""
            try:
                s_comment = self.c_v8.String(c_orderObj1c.Комментарий)
            except Exception as e:
                log_sys(f"Failed to get comment from 1C order document: {e}", 1)

            s_telegramId = s_comment
            c_customer = structures.Customer(s_customerIdIn=s_telegramId)
            log_sys(f"Customer ID extracted from comments: {s_telegramId}")

            s_price_type = ""
            try:
                if not c_orderObj1c.ТипЦен.IsEmpty():
                    s_price_type = c_orderObj1c.ТипЦен.Наименование
            except Exception as e:
                log_sys(f"Failed to get price type from 1C order document: {e}", 1)

            l_orderItemsList = []
            for c_row in c_orderObj1c.Товары:
                s_article = c_row.Номенклатура.Код
                s_name = ""
                try:
                    s_name = self.c_v8.String(c_row.Номенклатура.Наименование)
                except Exception as e:
                    log_sys(f"Failed to get product name for {s_article}: {e}", 1)
                c_variety = None
                c_charRef = c_row.ХарактеристикаНоменклатуры
                l_chars = []
                if not c_charRef.IsEmpty():
                    s_charName = c_charRef.Наименование
                    l_chars = self.c_connection.characteristics.get(c_charRef, s_charName)
                
                # Always create Variety to preserve row price
                s_c_uuid = ""
                if not c_charRef.IsEmpty():
                    try:
                        s_c_uuid = self.c_v8.String(c_charRef.UUID())
                    except Exception:
                        pass
                c_variety = structures.Variety(
                    c_priceRetailIn=structures.Price(c_row.Цена, s_type="Розничная"),
                    c_priceOptIn=structures.Price(0.0, s_type="Оптовая"),
                    d_countIn={},
                    l_characteristicsIn=l_chars,
                    s_char_uuidIn=s_c_uuid
                )

                c_item = structures.OrderItem(
                    s_productCodeIn=s_article,
                    c_varietyIn=c_variety,
                    n_productCountIn=c_row.Количество,
                    s_productNameIn=s_name
                )
                l_orderItemsList.append(c_item)

            c_resultOrder = structures.Order(
                c_orderCustomerIn=c_customer,
                l_orderItemsListIn=l_orderItemsList,
                n_orderCodeIn=s_code,
                s_price_typeIn=s_price_type,
                s_commentIn=s_comment,
                dt_dateIn=dt_order_date,
                s_uuidIn=s_uuid
            )

            # Store extra flags for status checking
            c_resultOrder.b_is_deleted = bool(c_orderObj1c.ПометкаУдаления)
            c_resultOrder.b_is_posted = bool(c_orderObj1c.Проведен)

            return c_resultOrder
        except Exception as e:
            log_sys(f"Error parsing 1C order ref: {e}", 1)
            return None

    @legacy_result(lambda: None)
    def get_by_uuid(self, s_uuidIn: str):
        """Retrieves and parses a customer order by its 1C UUID."""
        self.c_connection.require_c_v8()

        clean_uuid = str(s_uuidIn).strip()
        if not clean_uuid:
            raise ValidationError("Failed to get order by UUID: empty UUID")

        try:
            log_sys(f"Searching for order with UUID: {clean_uuid}...")
            v8_uuid = self.c_v8.NewObject("UUID", clean_uuid)
            c_orderRef = self.c_v8.Documents.ЗаказПокупателя.GetRef(v8_uuid)

            if c_orderRef.IsEmpty():
                raise NotFoundError(f"Order with UUID {clean_uuid} not found in 1C.")

            c_resultOrder = self._parse_order_ref(c_orderRef)
            if c_resultOrder:
                log_sys(f"Order with UUID {clean_uuid} successfully fetched (number: {c_resultOrder.n_orderCode}).")
            return c_resultOrder
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error occurred while retrieving order by UUID {clean_uuid}: {e}") from e

    @legacy_result(lambda: None)
    def get(self, s_codeIn: str):
        """Retrieves and parses the most recent customer order by its 1C document number."""
        self.c_connection.require_c_v8()

        if len(s_codeIn) < 2:
            raise ValidationError(f"Failed to get order: Wrong code format ({s_codeIn})")

        try:
            log_sys(f"Searching for order with number: {s_codeIn}...")
            # Use query to get the most recent order if duplicate numbers exist across periods
            query = self.c_v8.NewObject("Query")
            query.Text = """
                SELECT TOP 1 Ссылка AS Ref
                FROM Документ.ЗаказПокупателя
                WHERE Номер = &OrderNumber
                ORDER BY Дата DESC
            """
            query.SetParameter("OrderNumber", s_codeIn)
            result = query.Execute()

            if result.IsEmpty():
                # Fallback to FindByNumber
                c_orderRef = self.c_v8.Documents.ЗаказПокупателя.FindByNumber(
                    s_codeIn, 
                    datetime.now(self.c_connection.tz_kiev).replace(tzinfo=timezone.utc)
                )
            else:
                sel = result.Select()
                sel.Next()
                c_orderRef = sel.Ref

            if not c_orderRef or c_orderRef.IsEmpty():
                raise NotFoundError(f"Order with number {s_codeIn} not found in 1C.")

            c_resultOrder = self._parse_order_ref(c_orderRef)
            if c_resultOrder:
                log_sys(f"Order {s_codeIn} successfully fetched and parsed (UUID: {c_resultOrder.s_uuid}).")
            return c_resultOrder

        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error occurred while retrieving order {s_codeIn}: {e}") from e

    @legacy_result(lambda: [])
    def get_by_date(self, target_date, s_counteragent_code: str = "") -> list:
        """Retrieves all orders for a specific date (date or datetime object), optionally filtered by counteragent or counteragent group code."""
        self.c_connection.require_c_v8()

        try:
            log_sys(f"Fetching orders for date {target_date}...")
            
            if isinstance(target_date, datetime):
                dt_obj = target_date
            elif isinstance(target_date, date):
                dt_obj = datetime.combine(target_date, datetime.min.time())
            elif hasattr(target_date, "year") and hasattr(target_date, "month") and hasattr(target_date, "day"):
                dt_obj = datetime(target_date.year, target_date.month, target_date.day)
            else:
                raise ValidationError(f"Invalid date format passed to get_by_date: {target_date}")

            if dt_obj.tzinfo is not None:
                dt_obj = dt_obj.astimezone(self.c_connection.tz_kiev)
            else:
                dt_obj = self.c_connection.tz_kiev.localize(dt_obj)

            c_startDate = dt_obj.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=timezone.utc)
            c_endDate = dt_obj.replace(hour=23, minute=59, second=59, microsecond=0, tzinfo=timezone.utc)

            c_query = self.c_v8.NewObject("Query")
            
            s_query_text = """
                SELECT Номер AS Number
                FROM Документ.ЗаказПокупателя
                WHERE Дата >= &StartDate AND Дата <= &EndDate
                  AND ПометкаУдаления = FALSE
                  AND Проведен = TRUE
            """

            if s_counteragent_code:
                c_clientRef = self.c_v8.Catalogs.Контрагенты.FindByCode(s_counteragent_code)
                if c_clientRef is None or c_clientRef.IsEmpty():
                    raise NotFoundError(f"Counteragent with code '{s_counteragent_code}' not found in 1C")
                s_query_text += "\n  AND Контрагент В ИЕРАРХИИ(&ClientRef)"
                c_query.SetParameter("ClientRef", c_clientRef)

            s_query_text += "\nORDER BY Дата DESC"
            c_query.Text = s_query_text
            c_query.SetParameter("StartDate", c_startDate)
            c_query.SetParameter("EndDate", c_endDate)

            c_result = c_query.Execute()
            l_ordersList = []

            if not c_result.IsEmpty():
                c_selection = c_result.Select()
                log_sys("Found some orders for the date. Starting to parse...")

                while c_selection.Next():
                    c_orderObj = self.get(c_selection.Number)
                    if c_orderObj:
                        l_ordersList.append(c_orderObj)

            log_sys(f"Successfully retrieved {len(l_ordersList)} orders for date {target_date}.")
            return l_ordersList

        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error in get_by_date: {e}") from e

    @legacy_result(lambda: False)
    def update_info(self, c_orderObjIn) -> bool:
        """Updates the comment details of an order in 1C with PIB, phone, customer ID, TTN and status."""
        self.c_connection.guard_legacy_write("orders.update_info")
        self.c_connection.require_c_v8()

        try:
            c_orderRef = self.c_v8.Documents.ЗаказПокупателя.FindByNumber(c_orderObjIn.n_orderCode)

            if c_orderRef.IsEmpty():
                raise NotFoundError(f"Order with number {c_orderObjIn.n_orderCode} not found for update.")

            c_orderObj1c = c_orderRef.GetObject()
            c_customer = c_orderObjIn.c_orderCustomer

            s_pib = f"{c_customer.s_customerSurname} {c_customer.s_customerName} {c_customer.s_customerPatronymic}".strip()
            s_phone = c_customer.s_customerPhone
            s_customerId = c_customer.s_customerId
            s_ttn = c_orderObjIn.s_TTN
            s_status = c_orderObjIn.s_status

            s_newComment = f"{s_pib} {s_phone} {s_customerId} {s_ttn} {s_status}"
            c_orderObj1c.Комментарий = s_newComment
            c_orderObj1c.Write(self.c_v8.DocumentWriteMode.Write)

            log_sys(f"Order {c_orderObjIn.n_orderCode} info successfully updated in 1C.")
            return True

        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error occurred while updating order {c_orderObjIn.n_orderCode}: {e}") from e

    def resolve_characteristic(self, c_nomRef, s_itemProp: str):
        """
        Resolves the 1C characteristic reference (ХарактеристикаНоменклатуры) for a given
        nomenclature and characteristic string.
        Tries multiple robust resolution strategies:
        1. 1C Query by Owner (Владелец) - exact, case-insensitive, stripped, or substring match
        2. FindByDescription with correct 1C signature (Name, Exact, Parent=EmptyRef, Owner=c_nomRef)
        3. Property values registry (РегистрСведений.ЗначенияСвойствОбъектов)
        """
        if not s_itemProp or c_nomRef is None or c_nomRef.IsEmpty():
            return self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()

        s_cleanProp = s_itemProp.strip()

        # Strategy 1: Direct 1C Query for characteristics owned by this nomenclature
        try:
            c_query = self.c_v8.NewObject("Query")
            c_query.Text = """
                SELECT
                    Chars.Ссылка AS Ref,
                    Chars.Наименование AS Name
                FROM
                    Справочник.ХарактеристикиНоменклатуры AS Chars
                WHERE
                    Chars.Владелец = &NomRef
            """
            c_query.SetParameter("NomRef", c_nomRef)
            c_res = c_query.Execute()
            if c_res is not None and not c_res.IsEmpty():
                c_sel = c_res.Select()
                candidates = []
                while c_sel.Next():
                    char_name = self.c_v8.String(c_sel.Name).strip()
                    candidates.append((c_sel.Ref, char_name))

                # 1.1 Exact match
                for ref, name in candidates:
                    if name == s_cleanProp:
                        log_sys(f"Characteristic found via exact query match: '{name}'")
                        return ref

                # 1.2 Case-insensitive match
                for ref, name in candidates:
                    if name.lower() == s_cleanProp.lower():
                        log_sys(f"Characteristic found via case-insensitive query match: '{name}'")
                        return ref

                # 1.3 Set-based matching (independent of token ordering, e.g. "Білий / блакитний, 38" vs "38, Білий / блакитний")
                prop_tokens = {t.strip().lower() for t in s_cleanProp.replace(";", ",").split(",") if t.strip()}
                for ref, name in candidates:
                    name_tokens = {t.strip().lower() for t in name.replace(";", ",").split(",") if t.strip()}
                    if prop_tokens and name_tokens and (prop_tokens == name_tokens or prop_tokens.issubset(name_tokens) or name_tokens.issubset(prop_tokens)):
                        log_sys(f"Characteristic found via set-token query match: '{name}' matches '{s_cleanProp}'")
                        return ref

                # 1.4 Substring / prefix match (e.g. 'Multicam' in 'Колір: Multicam' or vice-versa)
                for ref, name in candidates:
                    if name and (name.lower() in s_cleanProp.lower() or s_cleanProp.lower() in name.lower()):
                        log_sys(f"Characteristic found via substring query match: '{name}' matches '{s_cleanProp}'")
                        return ref
        except Exception as e:
            log_sys(f"Query search for characteristic failed: {e}", 1)

        # Strategy 2: FindByDescription with correct 4-parameter signature (Parent=EmptyRef, Owner=c_nomRef)
        try:
            empty_parent = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()
            # 2.1 Exact match
            c_ref = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.FindByDescription(
                s_cleanProp, True, empty_parent, c_nomRef
            )
            if not c_ref.IsEmpty():
                log_sys(f"Characteristic found via FindByDescription (exact): '{s_cleanProp}'")
                return c_ref

            # 2.2 Fuzzy/prefix match
            c_ref = self.c_v8.Catalogs.ХарактеристикиНоменклатуры.FindByDescription(
                s_cleanProp, False, empty_parent, c_nomRef
            )
            if not c_ref.IsEmpty():
                log_sys(f"Characteristic found via FindByDescription (fuzzy): '{s_cleanProp}'")
                return c_ref
        except Exception as e:
            log_sys(f"FindByDescription search for characteristic failed: {e}", 1)

        # Strategy 3: Property values registry fallback
        try:
            c_query = self.c_v8.NewObject("Query")
            c_query.Text = """
                SELECT DISTINCT Props.Объект AS Ref
                FROM РегистрСведений.ЗначенияСвойствОбъектов AS Props
                WHERE Props.Значение.Наименование = &Value
                  AND Props.Объект В (
                      SELECT Ссылка FROM Справочник.ХарактеристикиНоменклатуры
                      WHERE Владелец = &NomRef
                  )
            """
            c_query.SetParameter("Value", s_cleanProp)
            c_query.SetParameter("NomRef", c_nomRef)
            c_res = c_query.Execute()
            if c_res is not None and not c_res.IsEmpty():
                c_sel = c_res.Select()
                if c_sel.Next():
                    log_sys(f"Characteristic found via property registry: '{s_cleanProp}'")
                    return c_sel.Ref
        except Exception as e:
            log_sys(f"Property registry search for characteristic failed: {e}", 1)

        s_nomName = getattr(c_nomRef, 'Наименование', '')
        log_sys(f"Characteristic '{s_cleanProp}' NOT found in 1C for nomenclature '{s_nomName}'", 1)
        return self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()

    def find_order_ref(self, order_identifier: str):
        """Helper to find a 1C ЗаказПокупателя reference by UUID or document number."""
        if not self.c_v8:
            return None
        clean_id = str(order_identifier).strip()
        if not clean_id:
            return None

        # 1. Try by UUID if it looks like a UUID
        if '-' in clean_id and len(clean_id) in (32, 36):
            try:
                v8_uuid = self.c_v8.NewObject("UUID", clean_id)
                c_ref = self.c_v8.Documents.ЗаказПокупателя.GetRef(v8_uuid)
                if not c_ref.IsEmpty():
                    return c_ref
            except Exception as e:
                log_sys(f"find_order_ref: Failed resolving by UUID '{clean_id}': {e}", 1)

        # 2. Try by document number (query latest first)
        try:
            query = self.c_v8.NewObject("Query")
            query.Text = """
                SELECT TOP 1 Ссылка AS Ref
                FROM Документ.ЗаказПокупателя
                WHERE Номер = &OrderNumber
                ORDER BY Дата DESC
            """
            query.SetParameter("OrderNumber", clean_id)
            result = query.Execute()
            if not result.IsEmpty():
                sel = result.Select()
                sel.Next()
                return sel.Ref
        except Exception as q_err:
            log_sys(f"find_order_ref: Query by number failed: {q_err}", 1)

        # 3. Fallback to FindByNumber directly
        try:
            now_dt = datetime.now(self.c_connection.tz_kiev).replace(tzinfo=timezone.utc)
            c_ref = self.c_v8.Documents.ЗаказПокупателя.FindByNumber(clean_id, now_dt)
            if not c_ref.IsEmpty():
                return c_ref
        except Exception as fb_err:
            log_sys(f"find_order_ref: FindByNumber failed: {fb_err}", 1)

        return None

    def _save_tabdoc_to_pdf_bytes(self, c_tabDoc) -> Optional[bytes]:
        """Converts a 1C TabularDocument (ТабличныйДокумент) to PDF bytes and unlinks temp file."""
        if not c_tabDoc or not self.c_v8:
            return None

        temp_file = tempfile.NamedTemporaryFile(suffix='.pdf', delete=False)
        temp_path = temp_file.name
        temp_file.close()

        try:
            pdf_type = self.c_v8.ТипФайлаТабличногоДокумента.PDF
            c_tabDoc.Записать(temp_path, pdf_type)
            if os.path.exists(temp_path) and os.path.getsize(temp_path) > 0:
                with open(temp_path, 'rb') as f:
                    pdf_bytes = f.read()
                return pdf_bytes
            return None
        except Exception as e:
            log_sys(f"Error saving 1C TabularDocument to PDF: {e}", 1)
            return None
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass

    def print_document(self, c_docObj, candidate_template_names: list) -> Optional[bytes]:
        """Helper to execute Печать() on a 1C document object with candidate template names."""
        if not c_docObj or not self.c_v8:
            return None

        # Build list of templates: candidates first, then document metadata templates
        templates_to_try = list(candidate_template_names)
        try:
            md = c_docObj.Метаданные()
            for i in range(md.Макеты.Количество()):
                t_name = str(md.Макеты.Получить(i).Имя)
                if t_name not in templates_to_try:
                    for cand in candidate_template_names:
                        if cand.lower() in t_name.lower():
                            templates_to_try.append(t_name)
                            break
        except Exception as md_err:
            log_sys(f"Failed reading document templates metadata: {md_err}")

        for tmpl in templates_to_try:
            try:
                # 1. Try Печать(tmpl, 1)
                tab_doc = c_docObj.Печать(tmpl, 1)
                pdf_bytes = self._save_tabdoc_to_pdf_bytes(tab_doc)
                if pdf_bytes:
                    log_sys(f"Successfully generated PDF using template '{tmpl}' (two arguments)")
                    return pdf_bytes
            except Exception:
                try:
                    # 2. Try Печать(tmpl)
                    tab_doc = c_docObj.Печать(tmpl)
                    pdf_bytes = self._save_tabdoc_to_pdf_bytes(tab_doc)
                    if pdf_bytes:
                        log_sys(f"Successfully generated PDF using template '{tmpl}' (single argument)")
                        return pdf_bytes
                except Exception:
                    pass

        # 3. Try Печать() with no arguments as a final fallback
        try:
            tab_doc = c_docObj.Печать()
            pdf_bytes = self._save_tabdoc_to_pdf_bytes(tab_doc)
            if pdf_bytes:
                log_sys("Successfully generated PDF using default Печать()")
                return pdf_bytes
        except Exception:
            pass

        return None

    @legacy_result(lambda: None)
    def print_order_invoice_pdf(self, order_identifier: str) -> Optional[bytes]:
        """
        Generates and returns PDF bytes for the invoice (Рахунок на оплату) of a customer order.
        """
        c_orderRef = self.find_order_ref(order_identifier)
        if not c_orderRef or c_orderRef.IsEmpty():
            raise NotFoundError(f"print_order_invoice_pdf: Order '{order_identifier}' not found in 1C.")

        try:
            c_orderObj = c_orderRef.GetObject()
            candidates = ["СчетЗаказ", "Счет", "СчетНаОплату", "ЗаказПокупателя"]
            pdf_bytes = self.print_document(c_orderObj, candidates)
            if pdf_bytes:
                return pdf_bytes
            raise OneCError(f"print_order_invoice_pdf: Could not generate invoice PDF for order '{order_identifier}'")
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"print_order_invoice_pdf: Exception during invoice generation for '{order_identifier}': {e}") from e

    @legacy_result(lambda: None)
    def print_delivery_note_pdf(self, order_identifier: str) -> Optional[bytes]:
        """
        Generates and returns PDF bytes for the delivery note (Видаткова накладна)
        from the linked 1C document РеализацияТоваровУслуг.
        """
        c_orderRef = self.find_order_ref(order_identifier)
        if not c_orderRef or c_orderRef.IsEmpty():
            raise NotFoundError(f"print_delivery_note_pdf: Order '{order_identifier}' not found in 1C.")

        c_realizeRef = None
        # 1. Query for linked РеализацияТоваровУслуг
        try:
            query = self.c_v8.NewObject("Query")
            query.Text = """
                SELECT TOP 1 Ссылка AS Ref
                FROM Документ.РеализацияТоваровУслуг
                WHERE (Сделка = &OrderRef OR ДокументОснование = &OrderRef)
                  AND ПометкаУдаления = ЛОЖЬ
                ORDER BY Дата DESC
            """
            query.SetParameter("OrderRef", c_orderRef)
            res = query.Execute()
            if not res.IsEmpty():
                sel = res.Select()
                sel.Next()
                c_realizeRef = sel.Ref
        except Exception as q_err:
            log_sys(f"print_delivery_note_pdf: Query for realization failed: {q_err}", 1)

        # 2. Fallback to КритерииОтбора.СвязанныеДокументы
        if not c_realizeRef or c_realizeRef.IsEmpty():
            try:
                sub_docs = self.c_v8.КритерииОтбора.СвязанныеДокументы.Найти(c_orderRef)
                for i in range(sub_docs.Count()):
                    doc = sub_docs.Get(i)
                    if "РеализацияТоваровУслуг" in str(doc.Metadata().Name) and not doc.ПометкаУдаления:
                        c_realizeRef = doc
                        break
            except Exception:
                pass

        if not c_realizeRef or c_realizeRef.IsEmpty():
            raise NotFoundError(f"print_delivery_note_pdf: No linked РеализацияТоваровУслуг found for order '{order_identifier}'.")

        try:
            c_realizeObj = c_realizeRef.GetObject()
            candidates = ["Накладная", "РасходнаяНакладная", "РеализацияТоваровУслуг"]
            pdf_bytes = self.print_document(c_realizeObj, candidates)
            if pdf_bytes:
                return pdf_bytes
            raise OneCError(f"print_delivery_note_pdf: Could not generate delivery note PDF for order '{order_identifier}'")
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"print_delivery_note_pdf: Exception during delivery note generation for '{order_identifier}': {e}") from e

    def create_or_post_realization(self, order_identifier: str, post_existing_draft: bool = True, b_postIn: bool = True) -> dict:
        """
        Finds or creates a РеализацияТоваровУслуг based on ЗаказПокупателя.
        Attempts to post it (DocumentWriteMode.Posting).
        If posting fails (e.g. stock/party deficiency), falls back to saving as draft (DocumentWriteMode.Write).
        post_existing_draft=False: an already existing unposted realization is returned as is (not posted),
        so a draft a 1C user is still editing is not posted behind their back.
        b_postIn=False never posts (neither an existing draft nor the new document); default True keeps the legacy behaviour.
        Returns dict with status and details.
        """
        self.c_connection.guard_legacy_write("orders.create_or_post_realization")
        if not self.c_v8:
            return {"success": False, "error": "No connection to 1C"}

        c_orderRef = self.find_order_ref(order_identifier)
        if not c_orderRef or c_orderRef.IsEmpty():
            log_sys(f"create_or_post_realization: Order '{order_identifier}' not found in 1C.", 1)
            return {"success": False, "error": f"Order '{order_identifier}' not found in 1C"}

        c_realizeRef = None
        # 1. Check if realization already exists
        try:
            query = self.c_v8.NewObject("Query")
            query.Text = """
                SELECT TOP 1 Ссылка AS Ref
                FROM Документ.РеализацияТоваровУслуг
                WHERE (Сделка = &OrderRef OR ДокументОснование = &OrderRef)
                  AND ПометкаУдаления = ЛОЖЬ
                ORDER BY Дата DESC
            """
            query.SetParameter("OrderRef", c_orderRef)
            res = query.Execute()
            if not res.IsEmpty():
                sel = res.Select()
                sel.Next()
                c_realizeRef = sel.Ref
        except Exception as q_err:
            log_sys(f"create_or_post_realization: Query existing realization failed: {q_err}", 1)

        if not c_realizeRef or c_realizeRef.IsEmpty():
            try:
                sub_docs = self.c_v8.КритерииОтбора.СвязанныеДокументы.Найти(c_orderRef)
                for i in range(sub_docs.Count()):
                    doc = sub_docs.Get(i)
                    if "РеализацияТоваровУслуг" in str(doc.Metadata().Name) and not doc.ПометкаУдаления:
                        c_realizeRef = doc
                        break
            except Exception:
                pass

        if c_realizeRef and not c_realizeRef.IsEmpty():
            # Realization already exists
            try:
                c_realizeObj = c_realizeRef.GetObject()
                realize_num = str(c_realizeObj.Номер)
                realize_uuid = ""
                try:
                    realize_uuid = str(self.c_v8.String(c_realizeRef.UUID())).lower()
                except Exception:
                    pass

                if c_realizeObj.Проведен:
                    log_sys(f"create_or_post_realization: Realization #{realize_num} already exists and is posted.")
                    return {
                        "success": True,
                        "realization_number": realize_num,
                        "realization_uuid": realize_uuid,
                        "is_posted": True,
                        "already_existed": True,
                        "warning": None
                    }

                if not post_existing_draft or not b_postIn:
                    warn = f"У 1С є непроведена реалізація №{realize_num}: проведіть її в 1С"
                    log_sys(f"create_or_post_realization: existing draft #{realize_num} left unposted by request")
                    return {
                        "success": True,
                        "realization_number": realize_num,
                        "realization_uuid": realize_uuid,
                        "is_posted": False,
                        "already_existed": True,
                        "warning": warn
                    }

                # If exists but not posted, try posting
                try:
                    c_realizeObj.Write(self.c_v8.DocumentWriteMode.Posting)
                    log_sys(f"create_or_post_realization: Successfully posted existing realization #{realize_num}")
                    return {
                        "success": True,
                        "realization_number": realize_num,
                        "realization_uuid": realize_uuid,
                        "is_posted": True,
                        "already_existed": True,
                        "warning": None
                    }
                except Exception as post_err:
                    warn = f"Реалізацію #{realize_num} збережено, але не проведено: {post_err}"
                    log_sys(f"create_or_post_realization: {warn}", 1)
                    return {
                        "success": True,
                        "realization_number": realize_num,
                        "realization_uuid": realize_uuid,
                        "is_posted": False,
                        "already_existed": True,
                        "warning": warn
                    }
            except Exception as e:
                log_sys(f"create_or_post_realization: Error handling existing realization: {e}", 1)
                return {"success": False, "error": str(e)}

        # 2. Create new РеализацияТоваровУслуг based on ЗаказПокупателя
        try:
            log_sys(f"create_or_post_realization: Creating new РеализацияТоваровУслуг for order '{order_identifier}'...")
            c_realizeObj = self.c_v8.Documents.РеализацияТоваровУслуг.CreateDocument()
            c_realizeObj.Заполнить(c_orderRef)
            
            # Set current date/time in Kyiv
            now_dt = datetime.now(self.c_connection.tz_kiev).replace(tzinfo=timezone.utc)
            c_realizeObj.Дата = now_dt

            try:
                c_realizeObj.Сделка = c_orderRef
            except Exception:
                pass
            try:
                c_realizeObj.ДокументОснование = c_orderRef
            except Exception:
                pass

            is_posted = False
            warning = None

            # Attempt posting first (skipped with b_postIn=False: plain save)
            try:
                c_realizeObj.Write(self.c_v8.DocumentWriteMode.Posting if b_postIn else self.c_v8.DocumentWriteMode.Write)
                is_posted = bool(b_postIn)
                log_sys(f"create_or_post_realization: Successfully created and posted realization #{c_realizeObj.Номер}")
            except Exception as post_err:
                # Fallback to saving as draft
                warning = f"Реалізацію створено як чорновик (не проведено через залишки/партії): {post_err}"
                log_sys(f"create_or_post_realization: Posting failed ({post_err}). Writing as unposted draft...", 1)
                try:
                    c_realizeObj.Write(self.c_v8.DocumentWriteMode.Write)
                except Exception as write_err:
                    log_sys(f"create_or_post_realization: Write failed: {write_err}", 1)
                    return {"success": False, "error": f"Помилка запису документа в 1С: {write_err}"}

            realize_num = str(c_realizeObj.Номер)
            realize_uuid = ""
            try:
                realize_uuid = str(self.c_v8.String(c_realizeObj.Ссылка.UUID())).lower()
            except Exception:
                pass

            return {
                "success": True,
                "realization_number": realize_num,
                "realization_uuid": realize_uuid,
                "is_posted": is_posted,
                "already_existed": False,
                "warning": warning
            }

        except Exception as e:
            log_sys(f"create_or_post_realization: Unexpected error: {e}", 1)
            return {"success": False, "error": str(e)}

    def create_or_post_invoice(self, order_identifier: str, b_postIn: bool = True) -> dict:
        """
        Finds or creates a СчетНаОплатуПокупателю based on ЗаказПокупателя.
        Attempts to post it (DocumentWriteMode.Posting).
        If posting fails, falls back to saving (DocumentWriteMode.Write).
        Returns dict with status and details.
        """
        self.c_connection.guard_legacy_write("orders.create_or_post_invoice")
        if not self.c_v8:
            return {"success": False, "error": "No connection to 1C"}

        c_orderRef = self.find_order_ref(order_identifier)
        if not c_orderRef or c_orderRef.IsEmpty():
            log_sys(f"create_or_post_invoice: Order '{order_identifier}' not found in 1C.", 1)
            return {"success": False, "error": f"Order '{order_identifier}' not found in 1C"}

        c_invoiceRef = None
        # 1. Check if invoice already exists
        try:
            query = self.c_v8.NewObject("Query")
            query.Text = """
                SELECT TOP 1 Ссылка AS Ref
                FROM Документ.СчетНаОплатуПокупателю
                WHERE (Сделка = &OrderRef OR ДокументОснование = &OrderRef)
                  AND ПометкаУдаления = ЛОЖЬ
                ORDER BY Дата DESC
            """
            query.SetParameter("OrderRef", c_orderRef)
            res = query.Execute()
            if not res.IsEmpty():
                sel = res.Select()
                sel.Next()
                c_invoiceRef = sel.Ref
        except Exception as q_err:
            log_sys(f"create_or_post_invoice: Query existing invoice failed: {q_err}", 1)

        if not c_invoiceRef or c_invoiceRef.IsEmpty():
            try:
                sub_docs = self.c_v8.КритерииОтбора.СвязанныеДокументы.Найти(c_orderRef)
                for i in range(sub_docs.Count()):
                    doc = sub_docs.Get(i)
                    if "СчетНаОплатуПокупателю" in str(doc.Metadata().Name) and not doc.ПометкаУдаления:
                        c_invoiceRef = doc
                        break
            except Exception:
                pass

        if c_invoiceRef and not c_invoiceRef.IsEmpty():
            # Invoice already exists
            try:
                c_invObj = c_invoiceRef.GetObject()
                inv_num = str(c_invObj.Номер)
                inv_uuid = ""
                try:
                    inv_uuid = str(self.c_v8.String(c_invoiceRef.UUID())).lower()
                except Exception:
                    pass

                log_sys(f"create_or_post_invoice: Invoice #{inv_num} already exists for order '{order_identifier}'")
                return {
                    "success": True,
                    "invoice_number": inv_num,
                    "invoice_uuid": inv_uuid,
                    "is_posted": bool(getattr(c_invObj, "Проведен", False)),
                    "already_existed": True
                }
            except Exception as e:
                log_sys(f"create_or_post_invoice: Error handling existing invoice: {e}", 1)
                return {"success": False, "error": str(e)}

        # 2. Create new СчетНаОплатуПокупателю based on ЗаказПокупателя
        try:
            log_sys(f"create_or_post_invoice: Creating new СчетНаОплатуПокупателю for order '{order_identifier}'...")
            c_invObj = self.c_v8.Documents.СчетНаОплатуПокупателю.CreateDocument()
            c_invObj.Заполнить(c_orderRef)

            try:
                c_invObj.Дата = c_orderRef.Дата
            except Exception:
                pass

            try:
                c_invObj.Сделка = c_orderRef
            except Exception:
                pass
            try:
                c_invObj.ДокументОснование = c_orderRef
            except Exception:
                pass

            is_posted = False
            warning = None

            # Attempt posting first (skipped with b_postIn=False: plain save)
            try:
                c_invObj.Write(self.c_v8.DocumentWriteMode.Posting if b_postIn else self.c_v8.DocumentWriteMode.Write)
                is_posted = bool(b_postIn)
                log_sys(f"create_or_post_invoice: Successfully created and posted invoice #{c_invObj.Номер}")
            except Exception as post_err:
                warning = f"Рахунок збережено як чорновик (без проведення): {post_err}"
                log_sys(f"create_or_post_invoice: Posting invoice failed ({post_err}). Writing as unposted...", 1)
                try:
                    c_invObj.Write(self.c_v8.DocumentWriteMode.Write)
                except Exception as write_err:
                    log_sys(f"create_or_post_invoice: Write failed: {write_err}", 1)
                    return {"success": False, "error": f"Помилка запису рахунку в 1С: {write_err}"}

            inv_num = str(c_invObj.Номер)
            inv_uuid = ""
            try:
                inv_uuid = str(self.c_v8.String(c_invObj.Ссылка.UUID())).lower()
            except Exception:
                pass

            return {
                "success": True,
                "invoice_number": inv_num,
                "invoice_uuid": inv_uuid,
                "is_posted": is_posted,
                "already_existed": False,
                "warning": warning
            }
        except Exception as e:
            log_sys(f"create_or_post_invoice: Unexpected error: {e}", 1)
            return {"success": False, "error": str(e)}

    @legacy_result(lambda: None)
    def print_order_pdf(self, order_identifier: str) -> Optional[bytes]:
        """
        Generates and returns PDF bytes for the Customer Order form (Бланк замовлення покупця)
        from the 1C ЗаказПокупателя document.
        """
        c_orderRef = self.find_order_ref(order_identifier)
        if not c_orderRef or c_orderRef.IsEmpty():
            raise NotFoundError(f"print_order_pdf: Order '{order_identifier}' not found in 1C.")

        try:
            c_orderObj = c_orderRef.GetObject()
            candidates = ["ЗаказПокупателя", "Заказ", "СчетЗаказ", "Счет"]
            pdf_bytes = self.print_document(c_orderObj, candidates)
            if pdf_bytes:
                return pdf_bytes
            raise OneCError(f"print_order_pdf: Could not generate order PDF for order '{order_identifier}'")
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"print_order_pdf: Exception during order PDF generation for '{order_identifier}': {e}") from e

    # pre-2.0 private names, still used by consumer projects
    _find_order_ref = find_order_ref
    _resolve_characteristic = resolve_characteristic
    _print_document_object = print_document
