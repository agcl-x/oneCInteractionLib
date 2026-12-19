import sys
import os

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

# Додаємо поточну папку до шляху, щоб імпортувати src
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from src.oneCInteraction.connection import Connection

def main():
    # Варіант 1: Файлова база
    # conn = Connection.create_file(
    #     s_databasePathIn=r"C:\Path\To\Your\1C\Database",
    #     s_usernameIn="YourUsername",
    #     s_passwordIn="YourPassword"
    # )

    # Варіант 2: База на сервері 1С:Підприємства (Кластер серверів + Ім'я бази)
    server_cluster = "srv"
    database_name = "sportmaydan"
    username = "YourUsername"
    password = "YourPassword"

    print(f"Підключення до серверної бази: {server_cluster}/{database_name}...")
    conn = Connection.create_server(
        s_serverIn=server_cluster,
        s_databaseNameIn=database_name,
        s_usernameIn=username,
        s_passwordIn=password
    )
    
    # TODO: Введіть код номенклатури, яку хочете знайти
    target_code = "000000001"

    conn.initiate_connection()
    if conn.c_v8 is None:
        print("Помилка: Не вдалося підключитися до 1С.")
        if conn.s_last_error:
            print(f"Причина: {conn.s_last_error}")
        return

    print(f"Шукаю номенклатуру з кодом '{target_code}'...")
    
    # Викликаємо метод get, передаючи пошук по коду
    nomenclature = conn.nomenclature.get(s_codeIn=target_code)
    
    if nomenclature is None:
        print(f"Номенклатуру з кодом '{target_code}' не знайдено.")
        return

    print("\n--- ДАНІ НОМЕНКЛАТУРИ ---")
    print(f"Назва: {nomenclature.s_name}")
    print(f"Артикул: {nomenclature.s_article}")
    print(f"Код: {nomenclature.s_code}")
    print(f"UUID: {nomenclature.s_uuid}")
    print(f"UUID Групи: {nomenclature.s_parent_uuid}")
    print(f"Одиниця виміру: {nomenclature.s_unit}")
    
    if hasattr(nomenclature, 's_description'):
        print(f"Опис: {nomenclature.s_description}")
        
    if hasattr(nomenclature, 'l_images'):
        print(f"Зображення (UUID): {nomenclature.l_images}")

    conn.close_connection()

if __name__ == "__main__":
    main()
