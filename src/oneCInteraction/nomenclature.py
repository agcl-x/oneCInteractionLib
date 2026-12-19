import os
import glob
import hashlib
from datetime import datetime, timezone
from .log import log_sys
from .errors import OneCError, NotFoundError, ValidationError
from ._compat import legacy_result
from ._com import clamp_limit, escape_like
from . import structures
from .nomenclature_write import NomenclatureWriteMixin

def _parse_1c_date(dt_val) -> datetime | None:
    if not dt_val:
        return None
    try:
        if hasattr(dt_val, 'year') and dt_val.year <= 1:
            return None
        return datetime(dt_val.year, dt_val.month, dt_val.day, dt_val.hour, dt_val.minute, dt_val.second)
    except Exception:
        return None

def _parse_image_num(name: str) -> int | None:
    """
    Parses image name as an integer strictly in the range 1..50.
    Ignores common image extensions (e.g. '.jpg', '.webp') and whitespace.
    Returns integer if valid, else None.
    """
    if not name or not isinstance(name, str):
        return None
    cleaned = name.strip()
    base, _ = os.path.splitext(cleaned)
    base = base.strip()
    if base.isdigit():
        val = int(base)
        if 1 <= val <= 50:
            return val
    return None

def sort_product_images(l_images: list) -> list:
    """
    Sorts product images according to business rules:
    1. Primary image in 1C (is_main=True) ALWAYS appears first.
    2. If all images in the product have numeric names in range 1..50,
       remaining images are sorted numerically by their number (1, 2, ..., 50).
    3. If any image has letters or a name outside 1..50,
       remaining images are sorted chronologically by addition time (1C code / creation order).
    """
    if not l_images:
        return []

    main_img = None
    remaining = []
    for img in l_images:
        if isinstance(img, dict) and img.get('is_main') and main_img is None:
            main_img = img
        else:
            remaining.append(img)

    all_numeric = True
    for img in l_images:
        name_val = img.get('name', '') if isinstance(img, dict) else ''
        if _parse_image_num(name_val) is None:
            all_numeric = False
            break

    if all_numeric:
        remaining.sort(
            key=lambda x: (
                _parse_image_num(x.get('name', '') if isinstance(x, dict) else '') or 999999,
                str(x.get('code', '')) if isinstance(x, dict) else '',
                str(x.get('uuid', '')) if isinstance(x, dict) else str(x)
            )
        )
    else:
        remaining.sort(
            key=lambda x: (
                str(x.get('code', '')) if isinstance(x, dict) else '',
                x.get('order_idx', 999999) if isinstance(x, dict) else 999999,
                str(x.get('uuid', '')) if isinstance(x, dict) else str(x)
            )
        )

    return ([main_img] if main_img else []) + remaining

class NomenclatureManager(NomenclatureWriteMixin):
    def __init__(self, c_connectionIn):
        self.c_connection = c_connectionIn

    @property
    def c_v8(self):
        return self.c_connection.c_v8

    @legacy_result(lambda: None)
    def get(self, s_articleIn: str = "", s_nameIn: str = "", s_codeIn: str = "") -> structures.Nomenclature | None:
        """Retrieves details of a single Nomenclature item by its article, name, or code."""
        self.c_connection.require_c_v8()

        if len(s_articleIn) == 0 and len(s_nameIn) == 0 and len(s_codeIn) == 0:
            raise ValidationError("Failed to get Nomenclature: No search criteria provided")

        try:
            log_sys(f"Trying to get Nomenclature (article: '{s_articleIn}', name: '{s_nameIn}', code: '{s_codeIn}')...")
            c_query = self.c_v8.NewObject("Query")
            
            where_clauses = []
            if s_codeIn:
                where_clauses.append("Код = &Code")
                c_query.SetParameter("Code", s_codeIn)
            if s_articleIn:
                where_clauses.append("Артикул = &Article")
                c_query.SetParameter("Article", s_articleIn)
            if s_nameIn:
                where_clauses.append("Наименование = &Name")
                c_query.SetParameter("Name", s_nameIn)

            c_query.Text = f"""
                SELECT TOP 1 
                    Ссылка AS Ref, 
                    Наименование AS Name, 
                    Код AS Code,
                    Артикул AS Article, 
                    ISNULL(ДополнительноеОписаниеНоменклатуры, "") AS FullDescription,
                    ISNULL(НаименованиеПолное, "") AS FullName,
                    ISNULL(ЕдиницаХраненияОстатков.Наименование, "шт.") AS Unit,
                    Родитель.Ссылка AS ParentRef
                FROM Справочник.Номенклатура
                WHERE ({" OR ".join(where_clauses)}) AND ЭтоГруппа = ЛОЖЬ AND ПометкаУдаления = ЛОЖЬ
            """

            c_result = c_query.Execute()
            if c_result is None or c_result.IsEmpty():
                raise NotFoundError(f"Nomenclature (article: '{s_articleIn}', name: '{s_nameIn}', code: '{s_codeIn}') not found")

            c_selection = c_result.Select()
            c_selection.Next()
            
            s_description = self.c_v8.String(c_selection.FullDescription)
            if not s_description:
                s_description = self.c_v8.String(c_selection.FullName)

            s_parent_uuid = self.c_v8.String(c_selection.ParentRef.UUID()) if not c_selection.ParentRef.IsEmpty() else ""

            log_sys(f"Nomenclature found: Name='{c_selection.Name}', Article='{c_selection.Article}'")
            return self._fetch_details(
                c_selection.Ref, 
                c_selection.Name, 
                c_selection.Article, 
                s_description,
                getattr(c_selection, "Unit", "шт."),
                self.c_v8.String(c_selection.Ref.UUID()), 
                self.c_v8.String(c_selection.Code),
                s_parent_uuidIn=s_parent_uuid
            )
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error in NomenclatureManager.get: {e}") from e

    @legacy_result(lambda: [])
    def search(self, s_queryIn: str, s_searchByIn: str = "all", n_limitIn: int = None) -> list:
        """Searches for Nomenclature items by a query string matching name, article, code, or all.
        n_limitIn caps the number of products read from 1C (ПЕРВЫЕ n) before prices, stock, characteristics
        and images are loaded; None keeps the pre-1.6 behaviour (no cap). %, _ and [ ] in the query are literal."""
        self.c_connection.require_c_v8()

        if not s_queryIn or not s_queryIn.strip():
            raise ValidationError("Failed to search Nomenclature: Empty search query")

        try:
            s_query_stripped = s_queryIn.strip()
            log_sys(f"Searching nomenclature by query: '{s_query_stripped}', search_by: '{s_searchByIn}'")
            
            c_query = self.c_v8.NewObject("Query")
            
            s_search_by = s_searchByIn.lower().strip()
            if s_search_by == "name":
                s_where = 'Наименование ПОДОБНО &SearchPattern СПЕЦСИМВОЛ "~"'
            elif s_search_by == "article":
                s_where = 'Артикул ПОДОБНО &SearchPattern СПЕЦСИМВОЛ "~"'
            elif s_search_by == "code":
                s_where = 'Код ПОДОБНО &SearchPattern СПЕЦСИМВОЛ "~"'
            else:
                s_where = '(Наименование ПОДОБНО &SearchPattern СПЕЦСИМВОЛ "~" OR Артикул ПОДОБНО &SearchPattern СПЕЦСИМВОЛ "~" OR Код ПОДОБНО &SearchPattern СПЕЦСИМВОЛ "~")'

            s_top = f"TOP {clamp_limit(n_limitIn)} " if n_limitIn is not None else ""
            c_query.Text = f"""
                SELECT {s_top}Ссылка AS Ref,
                       Наименование AS Name,
                       Код AS Code,
                       Артикул AS Article,
                       ЭтоГруппа AS IsFolder,
                       ISNULL(ДополнительноеОписаниеНоменклатуры, "") AS FullDescription,
                       ISNULL(НаименованиеПолное, "") AS FullName,
                       ISNULL(ЕдиницаХраненияОстатков.Наименование, "шт.") AS Unit
                FROM Справочник.Номенклатура
                WHERE ({s_where})
                  AND ЭтоГруппа = ЛОЖЬ 
                  AND ПометкаУдаления = ЛОЖЬ
            """
            c_query.SetParameter("SearchPattern", f"%{escape_like(s_query_stripped)}%")

            c_result = c_query.Execute()
            if c_result is None or c_result.IsEmpty():
                log_sys(f"No nomenclature items found for query '{s_query_stripped}' (search_by: '{s_searchByIn}')")
                return []

            l_itemsBasicInfo = []
            l_productRefs = []
            
            c_selection = c_result.Select()
            while c_selection.Next():
                if c_selection.IsFolder:
                    continue
                
                c_productRef = c_selection.Ref
                s_productUuid = self.c_v8.String(c_productRef.UUID())
                
                s_description = self.c_v8.String(c_selection.FullDescription)
                if not s_description:
                    s_description = self.c_v8.String(c_selection.FullName)
                
                l_itemsBasicInfo.append({
                    "ref": c_productRef,
                    "uuid": s_productUuid,
                    "name": c_selection.Name,
                    "code": self.c_v8.String(c_selection.Code),
                    "article": c_selection.Article,
                    "description": s_description,
                    "unit": getattr(c_selection, "Unit", "шт.")
                })
                l_productRefs.append(c_productRef)

            if not l_itemsBasicInfo:
                return []

            d_batchDetails = self.fetch_batch_details(l_productRefs)
            d_batchArrivals = self.fetch_batch_last_arrivals(l_productRefs)
            d_batchProperties = self.fetch_batch_properties(l_productRefs)
            
            l_allCharRefs = []
            for s_productUuid in d_batchDetails:
                for s_charName in d_batchDetails[s_productUuid]:
                    c_charRef = d_batchDetails[s_productUuid][s_charName]["ref"]
                    if c_charRef and not c_charRef.IsEmpty():
                        l_allCharRefs.append(c_charRef)
            
            d_batchChars = self.c_connection.characteristics.fetch_batch(l_allCharRefs)
            d_batchImages = self.fetch_batch_image_metadata(l_productRefs)

            l_nomenclatures = []
            for d_item in l_itemsBasicInfo:
                s_productUuid = d_item["uuid"]
                d_productDetails = d_batchDetails.get(s_productUuid, {})
                
                l_varieties = []
                for s_charName in sorted(d_productDetails.keys()):
                    d_data = d_productDetails[s_charName]
                    s_charUuid = self.c_v8.String(d_data["ref"].UUID()) if d_data["ref"] and not d_data["ref"].IsEmpty() else "NULL"
                    
                    l_characteristics = d_batchChars.get(s_charUuid, [])
                    if not l_characteristics:
                        l_characteristics = self.c_connection.characteristics.parse_name(s_charName)

                    l_varieties.append(structures.Variety(
                        c_priceRetailIn=structures.Price(
                            n_value=d_data["retail"],
                            dt_assigned=d_data.get("retail_date"),
                            s_type="Розничная"
                        ),
                        c_priceOptIn=structures.Price(
                            n_value=d_data["wholesale"],
                            dt_assigned=d_data.get("wholesale_date"),
                            s_type="Оптовая"
                        ),
                        d_countIn=d_data["stocks"],
                        l_characteristicsIn=l_characteristics,
                        c_pricePurchaseIn=structures.Price(
                            n_value=d_data.get("purchase", 0.0),
                            dt_assigned=d_data.get("purchase_date"),
                            s_type="Закупочная"
                        ),
                        s_char_uuidIn=s_charUuid if s_charUuid != "NULL" else ""
                    ))

                if l_varieties:
                    l_nomenclatures.append(structures.Nomenclature(
                        s_nameIn=d_item["name"],
                        s_articleIn=d_item["article"],
                        l_varietyIn=l_varieties,
                        s_descriptionIn=d_item["description"],
                        s_unitIn=d_item["unit"],
                        s_uuidIn=s_productUuid,
                        s_codeIn=self.c_v8.String(d_item["code"]),
                        l_imagesIn=d_batchImages.get(s_productUuid, []),
                        dt_last_arrivalIn=d_batchArrivals.get(s_productUuid),
                        l_propertiesIn=d_batchProperties.get(s_productUuid, [])
                    ))

            log_sys(f"Successfully processed {len(l_nomenclatures)} items in search mode.")
            return l_nomenclatures
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error in NomenclatureManager.search (batch): {e}") from e

    def fetch_batch_properties(self, l_productRefsIn: list) -> dict:
        """Batch fetches properties and values for a list of product references."""
        if not self.c_v8 or not l_productRefsIn:
            return {}

        log_sys(f"Batch fetching properties for {len(l_productRefsIn)} products...")
        
        c_productRefsV8 = self.c_v8.NewObject("ValueList")
        for c_ref in l_productRefsIn:
            if c_ref and not c_ref.IsEmpty():
                c_productRefsV8.Add(c_ref)

        d_productProps = {} # {product_uuid: [Property]}

        if c_productRefsV8.Count() > 0:
            try:
                c_propQuery = self.c_v8.NewObject("Query")
                c_propQuery.Text = """
                    SELECT
                        Properties.Объект AS ProductRef,
                        Properties.Свойство.Наименование AS PropName,
                        Properties.Значение.Наименование AS ValName
                    FROM
                        РегистрСведений.ЗначенияСвойствОбъектов AS Properties
                    WHERE
                        Properties.Объект В (&ProductRefs)
                """
                c_propQuery.SetParameter("ProductRefs", c_productRefsV8)
                c_propRes = c_propQuery.Execute()
                if c_propRes is not None and not c_propRes.IsEmpty():
                    c_sel = c_propRes.Select()
                    while c_sel.Next():
                        s_uuid = self.c_v8.String(c_sel.ProductRef.UUID())
                        if s_uuid not in d_productProps:
                            d_productProps[s_uuid] = []
                        d_productProps[s_uuid].append(structures.Property(c_sel.PropName, c_sel.ValName))
            except Exception as e:
                log_sys(f"Error batch fetching properties: {e}", 1)

        return d_productProps

    def fetch_batch_details(self, l_productRefsIn: list) -> dict:
        """Batch fetches prices and stock quantities for a list of product references."""
        if not self.c_v8 or not l_productRefsIn:
            return {}

        log_sys(f"Batch fetching prices and stocks for {len(l_productRefsIn)} items...")
        
        c_productRefsV8 = self.c_v8.NewObject("ValueList")
        for c_ref in l_productRefsIn:
            c_productRefsV8.Add(c_ref)

        c_charQuery = self.c_v8.NewObject("Query")
        c_charQuery.Text = """
            SELECT 
                MainTable.Ссылка AS ProductRef,
                MainTable.Код AS ProductCode,
                Chars.Ссылка AS CharRef,
                ISNULL(Chars.Наименование, "Без характеристики") AS CharName, 
                ISNULL(Stocks.Склад.Наименование, "Невідомий склад") AS WarehouseName, 
                ВЫБОР 
                    КОГДА ISNULL(RetailPrices.Цена, 0) > 0 ТОГДА RetailPrices.Цена 
                    ИНАЧЕ ISNULL(GeneralRetailPrices.Цена, 0) 
                КОНЕЦ AS RetailPrice,
                ВЫБОР 
                    КОГДА ISNULL(RetailPrices.Цена, 0) > 0 ТОГДА RetailPrices.Период 
                    ИНАЧЕ ISNULL(GeneralRetailPrices.Период, ДАТАВРЕМЯ(1, 1, 1)) 
                КОНЕЦ AS RetailPriceDate,
                ВЫБОР 
                    КОГДА ISNULL(WholesalePrices.Цена, 0) > 0 ТОГДА WholesalePrices.Цена 
                    ИНАЧЕ ISNULL(GeneralWholesalePrices.Цена, 0) 
                КОНЕЦ AS WholesalePrice,
                ВЫБОР 
                    КОГДА ISNULL(WholesalePrices.Цена, 0) > 0 ТОГДА WholesalePrices.Период 
                    ИНАЧЕ ISNULL(GeneralWholesalePrices.Период, ДАТАВРЕМЯ(1, 1, 1)) 
                КОНЕЦ AS WholesalePriceDate,
                ВЫБОР 
                    КОГДА ISNULL(PurchasePrices.Цена, 0) > 0 ТОГДА PurchasePrices.Цена 
                    ИНАЧЕ ISNULL(GeneralPurchasePrices.Цена, 0) 
                КОНЕЦ AS PurchasePrice,
                ВЫБОР 
                    КОГДА ISNULL(PurchasePrices.Цена, 0) > 0 ТОГДА PurchasePrices.Период 
                    ИНАЧЕ ISNULL(GeneralPurchasePrices.Период, ДАТАВРЕМЯ(1, 1, 1)) 
                КОНЕЦ AS PurchasePriceDate,
                ISNULL(Stocks.КоличествоОстаток, 0) AS Quantity
            FROM Справочник.Номенклатура AS MainTable
            LEFT JOIN Справочник.ХарактеристикиНоменклатуры AS Chars
                ON Chars.Владелец = MainTable.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура В (&ProductRefs) AND ТипЦен = &RetailPriceType) AS RetailPrices
                ON RetailPrices.Номенклатура = MainTable.Ссылка AND RetailPrices.ХарактеристикаНоменклатуры = Chars.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура В (&ProductRefs) AND ТипЦен = &WholesalePriceType) AS WholesalePrices
                ON WholesalePrices.Номенклатура = MainTable.Ссылка AND WholesalePrices.ХарактеристикаНоменклатуры = Chars.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура В (&ProductRefs) AND ТипЦен = &PurchasePriceType) AS PurchasePrices
                ON PurchasePrices.Номенклатура = MainTable.Ссылка AND PurchasePrices.ХарактеристикаНоменклатуры = Chars.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура В (&ProductRefs) AND ТипЦен = &RetailPriceType AND ХарактеристикаНоменклатуры = ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка)) AS GeneralRetailPrices
                ON GeneralRetailPrices.Номенклатура = MainTable.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура В (&ProductRefs) AND ТипЦен = &WholesalePriceType AND ХарактеристикаНоменклатуры = ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка)) AS GeneralWholesalePrices
                ON GeneralWholesalePrices.Номенклатура = MainTable.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура В (&ProductRefs) AND ТипЦен = &PurchasePriceType AND ХарактеристикаНоменклатуры = ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка)) AS GeneralPurchasePrices
                ON GeneralPurchasePrices.Номенклатура = MainTable.Ссылка
            LEFT JOIN РегистрНакопления.ТоварыНаСкладах.Остатки(, Номенклатура В (&ProductRefs)) AS Stocks
                ON Stocks.Номенклатура = MainTable.Ссылка AND Stocks.ХарактеристикаНоменклатуры = ISNULL(Chars.Ссылка, ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка))
            WHERE
                MainTable.Ссылка В (&ProductRefs)
                AND (
                    (Chars.Ссылка ЕСТЬ НЕ NULL)
                    OR (NOT MainTable.Ссылка В (SELECT Владелец FROM Справочник.ХарактеристикиНоменклатуры WHERE Владелец В (&ProductRefs)))
                )
        """

        c_retailPtRef = self.c_connection.get_price_type_ref("Розничная")
        c_wholesalePtRef = self.c_connection.get_price_type_ref("Оптовая")
        c_purchasePtRef = self.c_connection.get_price_type_ref("Закупочная")
        c_currDate = datetime.now(self.c_connection.tz_kiev).replace(tzinfo=timezone.utc)

        c_charQuery.SetParameter("ProductRefs", c_productRefsV8)
        c_charQuery.SetParameter("RetailPriceType", c_retailPtRef)
        c_charQuery.SetParameter("WholesalePriceType", c_wholesalePtRef)
        c_charQuery.SetParameter("PurchasePriceType", c_purchasePtRef)
        c_charQuery.SetParameter("CurrentDate", c_currDate)

        d_batchData = {} # {product_uuid: {char_name: data}}

        try:
            c_charResult = c_charQuery.Execute()
            if c_charResult is not None and not c_charResult.IsEmpty():
                c_charSel = c_charResult.Select()
                while c_charSel.Next():
                    s_productUuid = self.c_v8.String(c_charSel.ProductRef.UUID())
                    c_charRef = c_charSel.CharRef
                    s_charName = c_charSel.CharName if c_charSel.CharName != "Без характеристики" else "NULL"
                    s_warehouseName = c_charSel.WarehouseName
                    n_qty = c_charSel.Quantity
                    n_retailP = float(c_charSel.RetailPrice)
                    n_wholesaleP = float(c_charSel.WholesalePrice)
                    n_purchaseP = float(c_charSel.PurchasePrice)
                    dt_retailD = _parse_1c_date(c_charSel.RetailPriceDate)
                    dt_wholesaleD = _parse_1c_date(c_charSel.WholesalePriceDate)
                    dt_purchaseD = _parse_1c_date(c_charSel.PurchasePriceDate)

                    if s_productUuid not in d_batchData:
                        d_batchData[s_productUuid] = {}
                    
                    if s_charName not in d_batchData[s_productUuid]:
                        d_batchData[s_productUuid][s_charName] = {
                            "ref": c_charRef,
                            "retail": n_retailP,
                            "retail_date": dt_retailD,
                            "wholesale": n_wholesaleP,
                            "wholesale_date": dt_wholesaleD,
                            "purchase": n_purchaseP,
                            "purchase_date": dt_purchaseD,
                            "stocks": {}
                        }
                    
                    if s_warehouseName != "Невідомий склад" or n_qty != 0:
                        d_batchData[s_productUuid][s_charName]["stocks"][s_warehouseName] = n_qty

        except Exception as e:
            log_sys(f"Error in batch query execution: {e}", 1)

        return d_batchData

    def fetch_batch_last_arrivals(self, l_productRefsIn: list) -> dict:
        """Batch fetches the last physical arrival date for a list of product references."""
        if not self.c_v8 or not l_productRefsIn:
            return {}

        log_sys(f"Batch fetching last arrival dates for {len(l_productRefsIn)} items...")
        
        c_productRefsV8 = self.c_v8.NewObject("ValueList")
        for c_ref in l_productRefsIn:
            c_productRefsV8.Add(c_ref)

        c_query = self.c_v8.NewObject("Query")
        c_query.Text = """
            SELECT
                ТоварыНаСкладах.Номенклатура AS ProductRef,
                MAX(ТоварыНаСкладах.Период) AS LastArrivalDate
            FROM
                РегистрНакопления.ТоварыНаСкладах AS ТоварыНаСкладах
            WHERE
                ТоварыНаСкладах.Номенклатура В (&ProductRefs)
                AND ТоварыНаСкладах.ВидДвижения = ЗНАЧЕНИЕ(ВидДвиженияНакопления.Приход)
                AND ТоварыНаСкладах.Регистратор ССЫЛКА Документ.ПоступлениеТоваровУслуг
            GROUP BY
                ТоварыНаСкладах.Номенклатура
        """
        c_query.SetParameter("ProductRefs", c_productRefsV8)

        d_arrivals = {}
        try:
            c_result = c_query.Execute()
            if c_result is not None and not c_result.IsEmpty():
                c_sel = c_result.Select()
                while c_sel.Next():
                    s_productUuid = self.c_v8.String(c_sel.ProductRef.UUID())
                    dt_last_arrival = _parse_1c_date(c_sel.LastArrivalDate)
                    if dt_last_arrival:
                        d_arrivals[s_productUuid] = dt_last_arrival
        except Exception as e:
            log_sys(f"Error in batch last arrivals query execution: {e}", 1)

        return d_arrivals

    def fetch_batch_image_metadata(self, l_productRefsIn: list) -> dict:
        """Batch fetches image references (UUIDs) and data version for change detection."""
        if not self.c_v8 or not l_productRefsIn:
            return {}
            
        log_sys(f"Batch fetching image metadata for {len(l_productRefsIn)} items...")
        c_refsV8 = self.c_v8.NewObject("ValueList")
        for c_ref in l_productRefsIn:
            c_refsV8.Add(c_ref)
            
        c_query = self.c_v8.NewObject("Query")
        c_query.Text = """
            SELECT 
                ХранилищеФайлов.Объект AS ProductRef, 
                ХранилищеФайлов.Ссылка AS ImageRef, 
                ХранилищеФайлов.Наименование AS ImageName,
                ХранилищеФайлов.ХешФайла AS FileHash, 
                ХранилищеФайлов.ВерсияДанных AS DataVersion, 
                ХранилищеФайлов.ИмяФайла AS FileName,
                Номенклатура.ОсновноеИзображение AS MainImageRef
            FROM Справочник.ХранилищеДополнительнойИнформации AS ХранилищеФайлов
                ЛЕВОЕ СОЕДИНЕНИЕ Справочник.Номенклатура AS Номенклатура
                ПО ХранилищеФайлов.Объект = Номенклатура.Ссылка
            WHERE ХранилищеФайлов.Объект В (&ProductRefs) AND ХранилищеФайлов.ПометкаУдаления = ЛОЖЬ
            ORDER BY ХранилищеФайлов.Объект, ХранилищеФайлов.Ссылка
        """
        c_query.SetParameter("ProductRefs", c_refsV8)
        
        d_batchImages = {}
        try:
            c_res = c_query.Execute()
            if not c_res.IsEmpty():
                c_sel = c_res.Select()
                d_order_counters = {}
                while c_sel.Next():
                    s_productUuid = self.c_v8.String(c_sel.ProductRef.UUID())
                    d_order_counters[s_productUuid] = d_order_counters.get(s_productUuid, 0) + 1
                    order_counter = d_order_counters[s_productUuid]
                    s_imageUuid = self.c_v8.String(c_sel.ImageRef.UUID())
                    
                    s_mainImageUuid = ""
                    try:
                        if c_sel.MainImageRef and not c_sel.MainImageRef.IsEmpty():
                            s_mainImageUuid = self.c_v8.String(c_sel.MainImageRef.UUID())
                    except Exception:
                        pass

                    is_main = bool(s_mainImageUuid and s_imageUuid == s_mainImageUuid)

                    s_imageName = ""
                    try:
                        s_imageName = self.c_v8.String(c_sel.ImageName)
                    except Exception:
                        pass

                    s_imageCode = ""
                    try:
                        s_imageCode = self.c_v8.String(getattr(c_sel, 'ImageCode', ''))
                    except Exception:
                        pass

                    s_version = ""
                    try:
                        # Спершу пробуємо ХешФайла
                        s_version = self.c_v8.String(c_sel.FileHash)
                    except Exception:
                        pass
                        
                    # Якщо ХешФайла пустий, використовуємо ВерсияДанных як фолбек
                    if not s_version:
                        try:
                            s_version = self.c_v8.XMLСтрока(c_sel.DataVersion)
                        except Exception:
                            try:
                                s_version = self.c_v8.String(c_sel.DataVersion)
                            except Exception:
                                pass
                                
                    try:
                        s_fname = self.c_v8.String(c_sel.FileName)
                        if s_fname:
                            s_version += f"_{s_fname}"
                    except Exception:
                        pass

                    if s_productUuid not in d_batchImages:
                        d_batchImages[s_productUuid] = []
                    d_batchImages[s_productUuid].append({
                        "uuid": s_imageUuid,
                        "version": s_version,
                        "name": s_imageName,
                        "code": s_imageCode,
                        "is_main": is_main,
                        "order_idx": order_counter
                    })

            for prod_uuid in d_batchImages:
                d_batchImages[prod_uuid] = sort_product_images(d_batchImages[prod_uuid])
        except Exception as e:
            log_sys(f"Error in batch image metadata: {e}", 1)
            
        return d_batchImages




    def _fetch_details(
        self,
        c_productRefIn,
        s_nameIn: str,
        s_articleIn: str,
        s_descriptionIn: str,
        s_unitIn: str = "шт.",
        s_uuidIn: str = "",
        s_codeIn: str = "",
        s_parent_uuidIn: str = ""
    ):
        """Fetches details (prices, stock, characteristics) for a single Nomenclature."""
        c_retailPtRef = self.c_connection.get_price_type_ref("Розничная")
        c_wholesalePtRef = self.c_connection.get_price_type_ref("Оптовая")
        c_purchasePtRef = self.c_connection.get_price_type_ref("Закупочная")
        c_currDate = datetime.now(self.c_connection.tz_kiev).replace(tzinfo=timezone.utc)

        c_charQuery = self.c_v8.NewObject("Query")
        c_charQuery.Text = """
            SELECT 
                Chars.Ссылка AS CharRef,
                ISNULL(Chars.Наименование, "Без характеристики") AS CharName, 
                ISNULL(Stocks.Склад.Наименование, "Невідомий склад") AS WarehouseName, 
                ВЫБОР 
                    КОГДА ISNULL(RetailPrices.Цена, 0) > 0 ТОГДА RetailPrices.Цена 
                    ИНАЧЕ ISNULL(GeneralRetailPrices.Цена, 0) 
                КОНЕЦ AS RetailPrice,
                ВЫБОР 
                    КОГДА ISNULL(RetailPrices.Цена, 0) > 0 ТОГДА RetailPrices.Период 
                    ИНАЧЕ ISNULL(GeneralRetailPrices.Период, ДАТАВРЕМЯ(1, 1, 1)) 
                КОНЕЦ AS RetailPriceDate,
                ВЫБОР 
                    КОГДА ISNULL(WholesalePrices.Цена, 0) > 0 ТОГДА WholesalePrices.Цена 
                    ИНАЧЕ ISNULL(GeneralWholesalePrices.Цена, 0) 
                КОНЕЦ AS WholesalePrice,
                ВЫБОР 
                    КОГДА ISNULL(WholesalePrices.Цена, 0) > 0 ТОГДА WholesalePrices.Период 
                    ИНАЧЕ ISNULL(GeneralWholesalePrices.Период, ДАТАВРЕМЯ(1, 1, 1)) 
                КОНЕЦ AS WholesalePriceDate,
                ВЫБОР 
                    КОГДА ISNULL(PurchasePrices.Цена, 0) > 0 ТОГДА PurchasePrices.Цена 
                    ИНАЧЕ ISNULL(GeneralPurchasePrices.Цена, 0) 
                КОНЕЦ AS PurchasePrice,
                ВЫБОР 
                    КОГДА ISNULL(PurchasePrices.Цена, 0) > 0 ТОГДА PurchasePrices.Период 
                    ИНАЧЕ ISNULL(GeneralPurchasePrices.Период, ДАТАВРЕМЯ(1, 1, 1)) 
                КОНЕЦ AS PurchasePriceDate,
                ISNULL(Stocks.КоличествоОстаток, 0) AS Quantity
            FROM (SELECT &ProductRef AS Номенклатура) AS MainTable
            LEFT JOIN Справочник.ХарактеристикиНоменклатуры AS Chars
                ON Chars.Владелец = MainTable.Номенклатура
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура = &ProductRef AND ТипЦен = &RetailPriceType) AS RetailPrices
                ON RetailPrices.ХарактеристикаНоменклатуры = Chars.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура = &ProductRef AND ТипЦен = &WholesalePriceType) AS WholesalePrices
                ON WholesalePrices.ХарактеристикаНоменклатуры = Chars.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура = &ProductRef AND ТипЦен = &PurchasePriceType) AS PurchasePrices
                ON PurchasePrices.ХарактеристикаНоменклатуры = Chars.Ссылка
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура = &ProductRef AND ТипЦен = &RetailPriceType AND ХарактеристикаНоменклатуры = ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка)) AS GeneralRetailPrices
                ON ИСТИНА
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура = &ProductRef AND ТипЦен = &WholesalePriceType AND ХарактеристикаНоменклатуры = ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка)) AS GeneralWholesalePrices
                ON ИСТИНА
            LEFT JOIN РегистрСведений.ЦеныНоменклатуры.СрезПоследних(&CurrentDate, Номенклатура = &ProductRef AND ТипЦен = &PurchasePriceType AND ХарактеристикаНоменклатуры = ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка)) AS GeneralPurchasePrices
                ON ИСТИНА
            LEFT JOIN РегистрНакопления.ТоварыНаСкладах.Остатки(, Номенклатура = &ProductRef) AS Stocks
                ON Stocks.ХарактеристикаНоменклатуры = ISNULL(Chars.Ссылка, ЗНАЧЕНИЕ(Справочник.ХарактеристикиНоменклатуры.ПустаяСсылка))
            WHERE
                (Chars.Ссылка ЕСТЬ НЕ NULL)
                OR (NOT &ProductRef В (SELECT Владелец FROM Справочник.ХарактеристикиНоменклатуры WHERE Владелец = &ProductRef))
        """

        c_charQuery.SetParameter("ProductRef", c_productRefIn)
        c_charQuery.SetParameter("RetailPriceType", c_retailPtRef)
        c_charQuery.SetParameter("WholesalePriceType", c_wholesalePtRef)
        c_charQuery.SetParameter("PurchasePriceType", c_purchasePtRef)
        c_charQuery.SetParameter("CurrentDate", c_currDate)

        try:
            c_charResult = c_charQuery.Execute()
        except Exception as e:
            log_sys(f"Query execution error for article {s_articleIn}: {e}", 1)
            c_charResult = None

        d_tempData = {}

        if c_charResult is not None and not c_charResult.IsEmpty():
            c_charSel = c_charResult.Select()
            while c_charSel.Next():
                try:
                    c_charRef = c_charSel.CharRef
                    s_charName = c_charSel.CharName if c_charSel.CharName != "Без характеристики" else "NULL"
                    s_warehouseName = c_charSel.WarehouseName
                    n_qty = c_charSel.Quantity
                    n_retailPrice = float(c_charSel.RetailPrice)
                    n_wholesalePrice = float(c_charSel.WholesalePrice)
                    n_purchasePrice = float(c_charSel.PurchasePrice)
                    dt_retailD = _parse_1c_date(c_charSel.RetailPriceDate)
                    dt_wholesaleD = _parse_1c_date(c_charSel.WholesalePriceDate)
                    dt_purchaseD = _parse_1c_date(c_charSel.PurchasePriceDate)

                    if s_charName not in d_tempData:
                        d_tempData[s_charName] = {
                            "ref": c_charRef,
                            "retail": n_retailPrice,
                            "retail_date": dt_retailD,
                            "wholesale": n_wholesalePrice,
                            "wholesale_date": dt_wholesaleD,
                            "purchase": n_purchasePrice,
                            "purchase_date": dt_purchaseD,
                            "stocks": {}
                        }

                    if s_warehouseName != "Невідомий склад" or n_qty != 0:
                        d_tempData[s_charName]["stocks"][s_warehouseName] = n_qty
                        
                except Exception as e:
                    log_sys(f"Error parsing characteristic row for {s_articleIn}: {e}", 1)

        if not d_tempData:
             log_sys(f"No price or stock data found for article {s_articleIn}", 1)

        l_varieties = []
        for s_charName in sorted(d_tempData.keys()):
            d_data = d_tempData[s_charName]
            if d_data["retail"] == 0:
                log_sys(f"Warning: Price is 0 for article {s_articleIn} (variant: {s_charName})", 1)
                
            l_varieties.append(self.c_connection.characteristics.get_variety(
                c_charRefIn=d_data["ref"],
                s_charNameIn=s_charName,
                c_priceRetailIn=structures.Price(
                    n_value=d_data["retail"],
                    dt_assigned=d_data.get("retail_date"),
                    s_type="Розничная"
                ),
                c_priceOptIn=structures.Price(
                    n_value=d_data["wholesale"],
                    dt_assigned=d_data.get("wholesale_date"),
                    s_type="Оптовая"
                ),
                d_stocksIn=d_data["stocks"],
                c_pricePurchaseIn=structures.Price(
                    n_value=d_data.get("purchase", 0.0),
                    dt_assigned=d_data.get("purchase_date"),
                    s_type="Закупочная"
                )
            ))

        # Fetch last arrival date
        dt_last_arrival = None
        try:
            c_arrivalQuery = self.c_v8.NewObject("Query")
            c_arrivalQuery.Text = """
                SELECT
                    MAX(ТоварыНаСкладах.Период) AS LastArrivalDate
                FROM
                    РегистрНакопления.ТоварыНаСкладах AS ТоварыНаСкладах
                WHERE
                    ТоварыНаСкладах.Номенклатура = &ProductRef
                    AND ТоварыНаСкладах.ВидДвижения = ЗНАЧЕНИЕ(ВидДвиженияНакопления.Приход)
                    AND ТоварыНаСкладах.Регистратор ССЫЛКА Документ.ПоступлениеТоваровУслуг
            """
            c_arrivalQuery.SetParameter("ProductRef", c_productRefIn)
            c_arrivalResult = c_arrivalQuery.Execute()
            if c_arrivalResult is not None and not c_arrivalResult.IsEmpty():
                c_arrivalSel = c_arrivalResult.Select()
                if c_arrivalSel.Next():
                    dt_last_arrival = _parse_1c_date(c_arrivalSel.LastArrivalDate)
        except Exception as e:
            log_sys(f"Error fetching last arrival date for {s_articleIn}: {e}", 1)
        # Fetch product properties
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
            c_propQuery.SetParameter("ProductRef", c_productRefIn)
            c_propRes = c_propQuery.Execute()
            if c_propRes is not None and not c_propRes.IsEmpty():
                c_sel = c_propRes.Select()
                while c_sel.Next():
                    l_properties.append(structures.Property(c_sel.PropName, c_sel.ValName))
        except Exception as e:
            log_sys(f"Error fetching properties for {s_articleIn}: {e}", 1)

        return structures.Nomenclature(
            s_nameIn=s_nameIn,
            s_articleIn=s_articleIn,
            l_varietyIn=l_varieties,
            s_descriptionIn=s_descriptionIn,
            s_unitIn=s_unitIn,
            s_uuidIn=s_uuidIn,
            s_codeIn=s_codeIn,
            s_parent_uuidIn=s_parent_uuidIn,
            dt_last_arrivalIn=dt_last_arrival,
            l_propertiesIn=l_properties
        )

    @legacy_result(lambda: [])
    def get_images(self, c_productObjIn, s_imageDirIn: str = None) -> list:
        """Downloads images associated with a Nomenclature object from 1C to local disk."""
        self.c_connection.require_c_v8()

        if s_imageDirIn is None:
            s_imageDirIn = "data/images"
        os.makedirs(s_imageDirIn, exist_ok=True)

        l_savedFilenames = []
        l_imageUuids = list(getattr(c_productObjIn, 'l_images', []))

        if not l_imageUuids:
            try:
                log_sys(f"Falling back to direct image reference query for {c_productObjIn.s_code}...")
                c_uuidObj = self.c_v8.NewObject("UUID", c_productObjIn.s_uuid)
                c_productRef = self.c_v8.Catalogs.Номенклатура.GetRef(c_uuidObj)
                
                c_query = self.c_v8.NewObject("Query")
                c_query.Text = """
                    SELECT 
                        ХранилищеФайлов.Ссылка AS ImageRef, 
                        ХранилищеФайлов.Наименование AS ImageName,
                                ХранилищеФайлов.ХешФайла AS FileHash, 
                        ХранилищеФайлов.ВерсияДанных AS DataVersion, 
                        ХранилищеФайлов.ИмяФайла AS FileName,
                        Номенклатура.ОсновноеИзображение AS MainImageRef
                    FROM Справочник.ХранилищеДополнительнойИнформации AS ХранилищеФайлов
                        ЛЕВОЕ СОЕДИНЕНИЕ Справочник.Номенклатура AS Номенклатура
                        ПО ХранилищеФайлов.Объект = Номенклатура.Ссылка
                    WHERE ХранилищеФайлов.Объект = &ProductRef AND ХранилищеФайлов.ПометкаУдаления = ЛОЖЬ
                    ORDER BY ХранилищеФайлов.Ссылка
                """
                c_query.SetParameter("ProductRef", c_productRef)
                c_res = c_query.Execute()
                if not c_res.IsEmpty():
                    c_sel = c_res.Select()
                    order_counter = 0
                    while c_sel.Next():
                        order_counter += 1
                        s_imgUuid = self.c_v8.String(c_sel.ImageRef.UUID())
                        
                        s_mainImageUuid = ""
                        try:
                            if c_sel.MainImageRef and not c_sel.MainImageRef.IsEmpty():
                                s_mainImageUuid = self.c_v8.String(c_sel.MainImageRef.UUID())
                        except Exception:
                            pass

                        if not s_mainImageUuid:
                            try:
                                if c_productRef.ОсновноеИзображение and not c_productRef.ОсновноеИзображение.IsEmpty():
                                    s_mainImageUuid = self.c_v8.String(c_productRef.ОсновноеИзображение.UUID())
                            except Exception:
                                pass

                        is_main = bool(s_mainImageUuid and s_imgUuid == s_mainImageUuid)

                        s_imageName = ""
                        try:
                            s_imageName = self.c_v8.String(c_sel.ImageName)
                        except Exception:
                            pass

                        s_imageCode = ""
                        try:
                            s_imageCode = self.c_v8.String(getattr(c_sel, 'ImageCode', ''))
                        except Exception:
                            pass

                        s_ver = ""
                        try:
                            s_ver = self.c_v8.String(c_sel.FileHash)
                        except Exception:
                            pass
                            
                        if not s_ver:
                            try:
                                s_ver = self.c_v8.XMLСтрока(c_sel.DataVersion)
                            except Exception:
                                try:
                                    s_ver = self.c_v8.String(c_sel.DataVersion)
                                except Exception:
                                    pass
                                    
                        try:
                            s_fname = self.c_v8.String(c_sel.FileName)
                            if s_fname:
                                s_ver += f"_{s_fname}"
                        except Exception:
                            pass
                        l_imageUuids.append({
                            "uuid": s_imgUuid,
                            "version": s_ver,
                            "name": s_imageName,
                            "code": s_imageCode,
                            "is_main": is_main,
                            "order_idx": order_counter
                        })
            except Exception as e:
                log_sys(f"Error fetching image references for {c_productObjIn.s_code}: {e}", 1)

        l_imageUuids = sort_product_images(l_imageUuids)

        s_cleanProductUuid = str(getattr(c_productObjIn, 's_uuid', '')).replace('{', '').replace('}', '').replace('-', '')
        if not s_cleanProductUuid:
            raise ValidationError(f"Cannot save images: product '{getattr(c_productObjIn, 's_name', getattr(c_productObjIn, 's_code', '?'))}' has no UUID.")

        for idx, img_info in enumerate(l_imageUuids):
            if isinstance(img_info, dict):
                s_rawUuid = img_info.get("uuid", "")
                s_version = img_info.get("version", "")
            elif isinstance(img_info, (list, tuple)):
                s_rawUuid = img_info[0]
                s_version = img_info[1] if len(img_info) > 1 else ""
            else:
                s_rawUuid = str(img_info)
                s_version = ""

            if s_version:
                v_hash = hashlib.md5(s_version.encode('utf-8', errors='ignore')).hexdigest()[:8]
                s_fileName = f"{s_cleanProductUuid}_{idx}_{v_hash}.jpg"
            else:
                s_fileName = f"{s_cleanProductUuid}_{idx}.jpg"
                
            s_filePath = os.path.join(s_imageDirIn, s_fileName)
            
            # Fast-path: file with this exact version already exists locally
            if os.path.exists(s_filePath):
                l_savedFilenames.append(s_fileName)
                continue
                
            # Slow-path: only download missing or modified files from 1C
            try:
                log_sys(f"Downloading new/updated image {s_fileName} from 1C...")
                c_imgUuidObj = self.c_v8.NewObject("UUID", s_rawUuid)
                c_imgRef = self.c_v8.Catalogs.ХранилищеДополнительнойИнформации.GetRef(c_imgUuidObj)
                
                c_valueStorage = c_imgRef.Хранилище
                c_binaryData = c_valueStorage.Get()
                
                if c_binaryData:
                    # Remove older versions matching this exact slot
                    for old_f in glob.glob(os.path.join(s_imageDirIn, f"{s_cleanProductUuid}_{idx}_*")):
                        try:
                            os.remove(old_f)
                        except OSError:
                            pass
                    # Also try to remove the non-hashed legacy fallback if it exists
                    legacy_f = os.path.join(s_imageDirIn, f"{s_cleanProductUuid}_{idx}.jpg")
                    if os.path.exists(legacy_f):
                        try:
                            os.remove(legacy_f)
                        except OSError:
                            pass
                            
                    c_binaryData.Write(s_filePath)
                    if os.path.exists(s_filePath):
                        l_savedFilenames.append(s_fileName)
                    else:
                        log_sys(f"Failed to write file to disk: {s_filePath}", 1)
                else:
                    log_sys(f"Record for {s_cleanProductUuid}_{idx} has empty storage.", 1)
            except Exception as e:
                log_sys(f"Error downloading image {s_fileName}: {e}", 1)

        log_sys(f"Images retrieval completed for {c_productObjIn.s_code}: retrieved {len(l_savedFilenames)} images.")
        return l_savedFilenames

    @legacy_result(lambda: [])
    def get_by_group(self, c_groupRefIn) -> list:
        """Retrieves and processes all Nomenclature items under a given group reference using batching."""
        self.c_connection.require_c_v8()

        try:
            s_gName = self.c_v8.String(c_groupRefIn)
            log_sys(f"Fetching nomenclature for group: {s_gName} (BATCH MODE)")
            
            c_query = self.c_v8.NewObject("Query")
            c_query.Text = """
                SELECT Ссылка AS Ref,
                       Наименование AS Name,
                       Код AS Code,
                       Артикул AS Article,
                       ЭтоГруппа AS IsFolder,
                       ISNULL(ДополнительноеОписаниеНоменклатуры, "") AS FullDescription,
                       ISNULL(НаименованиеПолное, "") AS FullName,
                       ISNULL(ЕдиницаХраненияОстатков.Наименование, "шт.") AS Unit
                FROM Справочник.Номенклатура
                WHERE Родитель = &GroupRef AND ПометкаУдаления = ЛОЖЬ
            """
            c_query.SetParameter("GroupRef", c_groupRefIn)

            c_result = c_query.Execute()
            if c_result.IsEmpty():
                log_sys(f"No nomenclature items found in group {s_gName}")
                return []


            l_itemsBasicInfo = []
            l_productRefs = []
            
            c_selection = c_result.Select()
            while c_selection.Next():
                if c_selection.IsFolder:
                    continue
                
                c_productRef = c_selection.Ref
                s_productUuid = self.c_v8.String(c_productRef.UUID())
                
                s_description = self.c_v8.String(c_selection.FullDescription)
                if not s_description:
                    s_description = self.c_v8.String(c_selection.FullName)
                
                l_itemsBasicInfo.append({
                    "ref": c_productRef,
                    "uuid": s_productUuid,
                    "name": c_selection.Name,
                    "code": self.c_v8.String(c_selection.Code),
                    "article": c_selection.Article,
                    "description": s_description,
                    "unit": getattr(c_selection, "Unit", "шт.")
                })
                l_productRefs.append(c_productRef)

            if not l_itemsBasicInfo:
                return []


            d_batchDetails = self.fetch_batch_details(l_productRefs)
            d_batchArrivals = self.fetch_batch_last_arrivals(l_productRefs)
            d_batchProperties = self.fetch_batch_properties(l_productRefs)
            

            l_allCharRefs = []
            for s_productUuid in d_batchDetails:
                for s_charName in d_batchDetails[s_productUuid]:
                    c_charRef = d_batchDetails[s_productUuid][s_charName]["ref"]
                    if c_charRef and not c_charRef.IsEmpty():
                        l_allCharRefs.append(c_charRef)
            
            d_batchChars = self.c_connection.characteristics.fetch_batch(l_allCharRefs)


            d_batchImages = self.fetch_batch_image_metadata(l_productRefs)


            l_nomenclatures = []
            for d_item in l_itemsBasicInfo:
                s_productUuid = d_item["uuid"]
                d_productDetails = d_batchDetails.get(s_productUuid, {})
                
                l_varieties = []
                for s_charName in sorted(d_productDetails.keys()):
                    d_data = d_productDetails[s_charName]
                    s_charUuid = self.c_v8.String(d_data["ref"].UUID()) if d_data["ref"] and not d_data["ref"].IsEmpty() else "NULL"
                    
                    l_characteristics = d_batchChars.get(s_charUuid, [])
                    if not l_characteristics:
                        l_characteristics = self.c_connection.characteristics.parse_name(s_charName)

                    l_varieties.append(structures.Variety(
                        c_priceRetailIn=structures.Price(
                            n_value=d_data["retail"],
                            dt_assigned=d_data.get("retail_date"),
                            s_type="Розничная"
                        ),
                        c_priceOptIn=structures.Price(
                            n_value=d_data["wholesale"],
                            dt_assigned=d_data.get("wholesale_date"),
                            s_type="Оптовая"
                        ),
                        d_countIn=d_data["stocks"],
                        l_characteristicsIn=l_characteristics,
                        c_pricePurchaseIn=structures.Price(
                            n_value=d_data.get("purchase", 0.0),
                            dt_assigned=d_data.get("purchase_date"),
                            s_type="Закупочная"
                        ),
                        s_char_uuidIn=s_charUuid if s_charUuid != "NULL" else ""
                    ))

                if l_varieties:
                    l_nomenclatures.append(structures.Nomenclature(
                        s_nameIn=d_item["name"],
                        s_articleIn=d_item["article"],
                        l_varietyIn=l_varieties,
                        s_descriptionIn=d_item["description"],
                        s_unitIn=d_item["unit"],
                        s_uuidIn=s_productUuid,
                        s_codeIn=self.c_v8.String(d_item["code"]),
                        l_imagesIn=d_batchImages.get(s_productUuid, []),
                        dt_last_arrivalIn=d_batchArrivals.get(s_productUuid),
                        l_propertiesIn=d_batchProperties.get(s_productUuid, [])
                    ))

            log_sys(f"Successfully processed {len(l_nomenclatures)} items in batch mode.")
            return l_nomenclatures
        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error in getNomenclaturesByGroup (batch): {e}") from e

    @legacy_result(lambda: [])
    def get_by_category(self, c_categoryIn) -> list:
        """Retrieves and processes all Nomenclature items belonging to a given category.

        c_categoryIn can be a COM reference object or a string representing the category name.
        """
        self.c_connection.require_c_v8()

        try:
            if isinstance(c_categoryIn, str):
                log_sys(f"Finding category reference by name '{c_categoryIn}' in Справочник. КатегорииОбъектов...")
                c_queryCat = self.c_v8.NewObject("Query")
                c_queryCat.Text = f"""
                    SELECT TOP 1 Ссылка AS Ref
                    FROM Справочник.КатегорииОбъектов
                    WHERE Наименование = &Name AND ПометкаУдаления = ЛОЖЬ
                """
                c_queryCat.SetParameter("Name", c_categoryIn)
                c_resCat = c_queryCat.Execute()
                if c_resCat.IsEmpty():
                    raise NotFoundError(f"Category '{c_categoryIn}' not found in Справочник.КатегорииОбъектов")
                c_selCat = c_resCat.Select()
                c_selCat.Next()
                c_categoryRef = c_selCat.Ref
            else:
                c_categoryRef = c_categoryIn

            s_catName = self.c_v8.String(c_categoryRef)
            log_sys(f"Fetching nomenclature for category: {s_catName} (BATCH MODE)")

            c_query = self.c_v8.NewObject("Query")
            c_query.Text = f"""
                            SELECT Номенклатура.Ссылка AS Ref,
                                   Номенклатура.Наименование AS Name,
                                   Номенклатура.Код AS Code,
                                   Номенклатура.Артикул AS Article,
                                   Номенклатура.ЭтоГруппа AS IsFolder,
                                   ISNULL(Номенклатура.ДополнительноеОписаниеНоменклатуры, "") AS FullDescription,
                                   ISNULL(Номенклатура.НаименованиеПолное, "") AS FullName,
                                   ISNULL(Номенклатура.ЕдиницаХраненияОстатков.Наименование, "шт.") AS Unit
                            FROM Справочник.Номенклатура AS Номенклатура
                            INNER JOIN РегистрСведений.КатегорииОбъектов AS КатегорииОбъектов
                                ON Номенклатура.Ссылка = КатегорииОбъектов.Объект
                            WHERE КатегорииОбъектов.Категория = &CategoryRef 
                              AND Номенклатура.ЭтоГруппа = ЛОЖЬ 
                              AND Номенклатура.ПометкаУдаления = ЛОЖЬ
                        """
            c_query.SetParameter("CategoryRef", c_categoryRef)

            c_result = c_query.Execute()
            if c_result.IsEmpty():
                log_sys(f"No nomenclature items found in category {s_catName}")
                return []

            l_itemsBasicInfo = []
            l_productRefs = []
            
            c_selection = c_result.Select()
            while c_selection.Next():
                if c_selection.IsFolder:
                    continue
                
                c_productRef = c_selection.Ref
                s_productUuid = self.c_v8.String(c_productRef.UUID())
                
                s_description = self.c_v8.String(c_selection.FullDescription)
                if not s_description:
                    s_description = self.c_v8.String(c_selection.FullName)
                
                l_itemsBasicInfo.append({
                    "ref": c_productRef,
                    "uuid": s_productUuid,
                    "name": c_selection.Name,
                    "code": self.c_v8.String(c_selection.Code),
                    "article": c_selection.Article,
                    "description": s_description,
                    "unit": getattr(c_selection, "Unit", "шт.")
                })
                l_productRefs.append(c_productRef)

            if not l_itemsBasicInfo:
                return []


            d_batchDetails = self.fetch_batch_details(l_productRefs)
            d_batchArrivals = self.fetch_batch_last_arrivals(l_productRefs)
            d_batchProperties = self.fetch_batch_properties(l_productRefs)
            

            l_allCharRefs = []
            for s_productUuid in d_batchDetails:
                for s_charName in d_batchDetails[s_productUuid]:
                    c_charRef = d_batchDetails[s_productUuid][s_charName]["ref"]
                    if c_charRef and not c_charRef.IsEmpty():
                        l_allCharRefs.append(c_charRef)
            
            d_batchChars = self.c_connection.characteristics.fetch_batch(l_allCharRefs)


            d_batchImages = self.fetch_batch_image_metadata(l_productRefs)


            l_nomenclatures = []
            for d_item in l_itemsBasicInfo:
                s_productUuid = d_item["uuid"]
                d_productDetails = d_batchDetails.get(s_productUuid, {})
                
                l_varieties = []
                for s_charName in sorted(d_productDetails.keys()):
                    d_data = d_productDetails[s_charName]
                    s_charUuid = self.c_v8.String(d_data["ref"].UUID()) if d_data["ref"] and not d_data["ref"].IsEmpty() else "NULL"
                    
                    l_characteristics = d_batchChars.get(s_charUuid, [])
                    if not l_characteristics:
                        l_characteristics = self.c_connection.characteristics.parse_name(s_charName)

                    l_varieties.append(structures.Variety(
                        c_priceRetailIn=structures.Price(
                            n_value=d_data["retail"],
                            dt_assigned=d_data.get("retail_date"),
                            s_type="Розничная"
                        ),
                        c_priceOptIn=structures.Price(
                            n_value=d_data["wholesale"],
                            dt_assigned=d_data.get("wholesale_date"),
                            s_type="Оптовая"
                        ),
                        d_countIn=d_data["stocks"],
                        l_characteristicsIn=l_characteristics,
                        c_pricePurchaseIn=structures.Price(
                            n_value=d_data.get("purchase", 0.0),
                            dt_assigned=d_data.get("purchase_date"),
                            s_type="Закупочная"
                        ),
                        s_char_uuidIn=s_charUuid if s_charUuid != "NULL" else ""
                    ))

                if l_varieties:
                    l_nomenclatures.append(structures.Nomenclature(
                        s_nameIn=d_item["name"],
                        s_articleIn=d_item["article"],
                        l_varietyIn=l_varieties,
                        s_descriptionIn=d_item["description"],
                        s_unitIn=d_item["unit"],
                        s_uuidIn=s_productUuid,
                        s_codeIn=self.c_v8.String(d_item["code"]),
                        l_imagesIn=d_batchImages.get(s_productUuid, []),
                        dt_last_arrivalIn=d_batchArrivals.get(s_productUuid),
                        l_propertiesIn=d_batchProperties.get(s_productUuid, [])
                    ))

            log_sys(f"Successfully processed {len(l_nomenclatures)} items in batch mode.")
            return l_nomenclatures

        except OneCError:
            raise
        except Exception as e:
            raise OneCError(f"Error in getNomenclaturesByCategory (batch): {e}") from e

    # pre-2.0 private names, still used by consumer projects
    _fetch_batch_details = fetch_batch_details
    _fetch_batch_last_arrivals = fetch_batch_last_arrivals
    _fetch_batch_image_metadata = fetch_batch_image_metadata
    _fetch_batch_properties = fetch_batch_properties
