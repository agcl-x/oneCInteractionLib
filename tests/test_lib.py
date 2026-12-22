import sys
import os

# Ensure the library is importable from src directory
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

# Configure console output to support Ukrainian/Cyrillic characters on Windows
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')


def test_legacy_contract():
    """1.x contract (Connection(legacy_errors=True), the transition switch): structures, connection strings and legacy managers returning empty values without a connection."""
    from datetime import datetime
    from oneCInteraction import Connection, Customer, Order, OrderItem, Nomenclature, Variety, Price, Characteristic, Property, Group, Category, DiscountGroup
    from oneCInteraction.log import log_sys, LOGS_DIR
    
    print("Success: Imported Connection and all structures successfully from oneCInteraction!")
    
    # Test Property structure
    c_prop = Property("Колір", "Зелений")
    assert c_prop.s_name == "Колір"
    assert c_prop.s_value == "Зелений"
    print("Success: Property instantiated.")
    
    # Test instantiation of structures
    c_cust = Customer(s_customerIdIn="123456789", s_customerNameIn="Ivan", s_customerSurnameIn="Ivanov", s_customerPhoneIn="+380991112233")
    print("Success: Customer instantiated.")
    
    # Test Price & Variety structures
    c_retail_price = Price(n_value=120.5, dt_assigned=datetime.now(), s_type="Розничная")
    c_opt_price = Price(n_value=100.0, dt_assigned=datetime.now(), s_type="Оптовая")
    c_purchase_price = Price(n_value=80.0, dt_assigned=datetime.now(), s_type="Закупочная")
    
    c_var_no_char = Variety(
        c_priceRetailIn=c_retail_price,
        c_priceOptIn=c_opt_price,
        d_countIn={"Основной склад": 10},
        l_characteristicsIn=[],
        c_pricePurchaseIn=c_purchase_price
    )
    assert c_var_no_char.c_priceRetail.n_value == 120.5
    assert c_var_no_char.c_priceOpt.n_value == 100.0
    assert c_var_no_char.c_pricePurchase.n_value == 80.0
    assert c_var_no_char.c_priceRetail.s_type == "Розничная"
    print("Success: Price and Variety instantiated and verified.")
    
    # Variety with single generic Characteristic
    c_var_generic_char = Variety(
        c_priceRetailIn=c_retail_price,
        c_priceOptIn=c_opt_price,
        d_countIn={"Основной склад": 10},
        l_characteristicsIn=[Characteristic("Характеристика", "Red")],
        c_pricePurchaseIn=c_purchase_price
    )
    
    # Variety with multiple named Characteristics
    c_var_named_chars = Variety(
        c_priceRetailIn=c_retail_price,
        c_priceOptIn=c_opt_price,
        d_countIn={"Основной склад": 10},
        l_characteristicsIn=[
            Characteristic("Цвет", "Синій"),
            Characteristic("Розмір", "M")
        ],
        c_pricePurchaseIn=c_purchase_price
    )

    # New Variety-based construction
    c_item_variety_no_char = OrderItem(s_productCodeIn="ART001", c_varietyIn=c_var_no_char, n_productCountIn=1)
    assert c_item_variety_no_char.c_variety == c_var_no_char
    assert c_item_variety_no_char.s_productName == "", f"Expected default empty product name, got '{c_item_variety_no_char.s_productName}'"
    
    c_item_variety_generic = OrderItem(s_productCodeIn="ART001", c_varietyIn=c_var_generic_char, n_productCountIn=2, s_productNameIn="Двері вхідні")
    assert c_item_variety_generic.c_variety == c_var_generic_char
    assert c_item_variety_generic.s_productName == "Двері вхідні", f"Expected 'Двері вхідні', got '{c_item_variety_generic.s_productName}'"
    
    c_item_variety_named = OrderItem(s_productCodeIn="ART001", c_varietyIn=c_var_named_chars, n_productCountIn=5)
    assert c_item_variety_named.c_variety == c_var_named_chars
    print("Success: New Variety-based OrderItems instantiated and verified.")
    
    c_order = Order(c_orderCustomerIn=c_cust, l_orderItemsListIn=[c_item_variety_named], n_orderCodeIn=1001, s_price_typeIn="Оптовая", s_commentIn="Test comment")
    assert c_order.s_price_type == "Оптовая", f"Expected 'Оптовая', got '{c_order.s_price_type}'"
    assert c_order.s_comment == "Test comment", f"Expected 'Test comment', got '{c_order.s_comment}'"
    
    c_order_default = Order(c_orderCustomerIn=c_cust, l_orderItemsListIn=[c_item_variety_named], n_orderCodeIn=1002)
    assert c_order_default.s_price_type == "", f"Expected default '', got '{c_order_default.s_price_type}'"
    assert c_order_default.s_comment == "", f"Expected default '', got '{c_order_default.s_comment}'"
    print("Success: Order instantiated with variety-based items, price type and comment verified.")
    
    c_var = c_var_no_char
    
    c_nom = Nomenclature(s_nameIn="Product 1", s_articleIn="ART001", l_varietyIn=[c_var], l_propertiesIn=[c_prop])
    assert c_nom.dt_last_arrival is None
    assert len(c_nom.l_properties) == 1
    assert c_nom.l_properties[0].s_name == "Колір"
    
    dt_now = datetime.now()
    c_nom_with_arrival = Nomenclature(
        s_nameIn="Product 2",
        s_articleIn="ART002",
        l_varietyIn=[c_var],
        dt_last_arrivalIn=dt_now
    )
    assert c_nom_with_arrival.dt_last_arrival == dt_now
    print("Success: Nomenclature instantiated and verified with dt_last_arrival.")
    
    c_cat = Category(s_categoryNameIn="Shoes", l_nomenclaturesIn=[c_nom])
    print("Success: Category instantiated.")
    
    # Test DiscountGroup instantiation
    c_dg = DiscountGroup(
        s_nameIn="Гуртова акція",
        s_document_numberIn="DOC001",
        s_discount_type_codeIn="B2B",
        n_discount_percentIn=10.0,
        l_nomenclaturesIn=[{"code": "ART001", "name": "Product 1", "uuid": "uuid1", "char_name": None}]
    )
    assert c_dg.s_name == "Гуртова акція"
    assert c_dg.s_document_number == "DOC001"
    assert c_dg.s_discount_type_code == "B2B"
    assert c_dg.n_discount_percent == 10.0
    assert len(c_dg.l_nomenclatures) == 1
    print("Success: DiscountGroup instantiated.")
    
    c_conn = Connection(s_oneCDatabasePathIn="test_db", s_usernameIn="admin", s_passwordIn="pass", legacy_errors=True)
    print("Success: Connection class instantiated.")
    
    # Test Server Connection instantiation & Factory methods
    c_server_conn = Connection(s_serverIn="srv", s_databaseNameIn="sportmaydan", s_usernameIn="admin", s_passwordIn="pass")
    assert c_server_conn.s_connection_string == "Srvr='srv';Ref='sportmaydan';Usr='admin';Pwd='pass';"
    c_file_factory = Connection.create_file("test_db", "admin", "pass")
    assert c_file_factory.s_connection_string == "File='test_db';Usr='admin';Pwd='pass';"
    c_server_factory = Connection.create_server("srv", "sportmaydan", "admin", "pass")
    assert c_server_factory.s_connection_string == "Srvr='srv';Ref='sportmaydan';Usr='admin';Pwd='pass';"
    print("Success: Server Connection and factory methods instantiated and verified.")
    
    assert c_conn.nomenclature is not None
    assert c_conn.groups is not None
    assert c_conn.orders is not None
    assert c_conn.characteristics is not None
    assert c_conn.categories is not None
    assert c_conn.customers is not None
    assert c_conn.discounts is not None
    assert c_conn.properties is not None
    print("Success: Checked all composition managers exist (including properties).")
    
    # Test OrdersManager when connection is not active
    assert c_conn.orders.get_by_date(datetime.now()) == []
    c_conn.read_only = False  # legacy writers raise ReadOnlyError in read_only mode; here we test "no connection"
    assert c_conn.orders.push(c_order) == ""
    print("Success: OrdersManager.get_by_date and push tested with no active connection.")
    
    # Test PropertiesManager when connection is not active
    assert c_conn.properties.get_assigned_properties("ART001") == []
    c_conn.read_only = False  # write_batch now calls guard_write first; here we test the "no connection" branch
    assert c_conn.properties.write("ART001", "Колір", "Зелений") is False
    assert c_conn.properties.write_batch("ART001", [{"name": "Колір", "value": "Зелений"}]) == []
    c_conn.read_only = True
    assert c_conn.properties.delete("ART001", "Колір") is False
    assert c_conn.properties.get_all_definitions() == []
    print("Success: PropertiesManager tested with no active connection.")
    
    # Test DiscountsManager when connection is not active
    discounts_res = c_conn.discounts.get_active_groups()
    assert isinstance(discounts_res, list) and len(discounts_res) == 0, f"Expected empty list since connection is not active, got {discounts_res}"
    
    discounts_res_filtered = c_conn.discounts.get_active_groups("B2B")
    assert isinstance(discounts_res_filtered, list) and len(discounts_res_filtered) == 0, f"Expected empty list since connection is not active, got {discounts_res_filtered}"
    
    print("Success: DiscountsManager.get_active_groups tested with no active connection (with and without s_discount_type_codeIn parameter).")

    # Test CustomersManager when connection is not active
    cust_res = c_conn.customers.get("CUST001")
    assert cust_res is None, f"Expected None since connection is not active, got {cust_res}"

    c_conn.read_only = False
    cust_create_res = c_conn.customers.create(c_cust)
    assert cust_create_res == "", f"Expected empty string since connection is not active, got {cust_create_res}"
    print("Success: CustomersManager.get and create tested with no active connection.")
    
    # Test NomenclatureManager.search function (connection not active, should return [])
    res = c_conn.nomenclature.search("ворота")
    assert isinstance(res, list), f"Expected list, got {type(res)}"
    assert len(res) == 0, f"Expected empty list because connection is not active, got {res}"
    
    res_name = c_conn.nomenclature.search("ворота", s_searchByIn="name")
    assert isinstance(res_name, list) and len(res_name) == 0
    
    res_article = c_conn.nomenclature.search("sm1111", s_searchByIn="article")
    assert isinstance(res_article, list) and len(res_article) == 0
    
    print("Success: NomenclatureManager.search tested with no active connection (with and without s_searchByIn parameters).")
    
    # Test logging functionality
    print(f"Logs directory configured at: {LOGS_DIR}")
    
    # Write some logs
    log_sys("System started successfully", errorFlag=0)
    
    # Check that the log directory and files were created relative to the running test script
    expected_sys_log = os.path.join(LOGS_DIR, 'system', 'test_lib.log')
    
    assert os.path.exists(expected_sys_log), f"System log file not found at {expected_sys_log}"
    print("Success: Log files were successfully created at the target directory.")
    
    # Clean up logs
    if os.path.exists(expected_sys_log):
        os.remove(expected_sys_log)
    try:
        os.rmdir(os.path.join(LOGS_DIR, 'system'))
        os.rmdir(LOGS_DIR)
    except Exception:
        pass
    print("Success: Log functions tested and verified.")
    


if __name__ == "__main__":
    test_legacy_contract()
