import os
import json
import argparse
from src.oneCInteraction.connection import Connection

def export_nomenclature(db_path, username, password, output_file, ignored_groups=None):
    if ignored_groups is None:
        ignored_groups = []
        
    print(f"Connecting to 1C (DB: {db_path})...")
    conn = Connection(
        s_oneCDatabasePathIn=db_path,
        s_usernameIn=username,
        s_passwordIn=password
    )
    conn.initiate_connection()
    
    print(f"Fetching groups tree (ignored groups: {ignored_groups})...")
    root_groups = conn.groups.get_tree(ignored_groups)
    
    result = []
    
    def process_group(group_obj, parent_path):
        current_path = parent_path + [group_obj.s_name]
        print(f"Processing group: {' -> '.join(current_path)}")
        
        # Fetch nomenclatures
        noms = conn.nomenclature.get_by_group(group_obj.c_ref)
        
        group_data = {
            "name": group_obj.s_name,
            "code": group_obj.s_code,
            "uuid": group_obj.s_uuid,
            "path": current_path,
            "nomenclatures": [],
            "sub_groups": []
        }
        
        for nom in noms:
            nom_data = {
                "name": nom.s_name,
                "code": nom.s_code,
                "article": nom.s_article,
                "uuid": nom.s_uuid,
                "unit": nom.s_unit,
                "description": nom.s_description,
            }
            
            # Extract varieties info
            varieties = []
            for var in nom.l_variety:
                chars = []
                for char in var.l_characteristics:
                    chars.append({
                        "name": getattr(char, 's_name', str(char)),
                        "value": getattr(char, 's_value', '')
                    })
                
                prices = {}
                for price_obj in (var.c_priceRetail, var.c_priceOpt, var.c_pricePurchase):
                    if price_obj:
                        prices[price_obj.s_type] = price_obj.n_value

                stocks = 0
                if var.d_count:
                    # stocks is a dict mapping warehouse name to count
                    stocks = sum(stock for warehouse, stock in var.d_count.items() if isinstance(stock, (int, float)))
                    
                varieties.append({
                    "characteristics": chars,
                    "prices": prices,
                    "stocks": stocks
                })
            
            nom_data["varieties"] = varieties
            group_data["nomenclatures"].append(nom_data)
            
        for sub_group in group_obj.l_subGroups:
            group_data["sub_groups"].append(process_group(sub_group, current_path))
            
        return group_data

    for rg in root_groups:
        result.append(process_group(rg, []))
        
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        
    print(f"Exported successfully to {output_file}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export nomenclatures tree from 1C")
    parser.add_argument("--db", required=True, help="Path to 1C database directory")
    parser.add_argument("--user", required=True, help="1C Username")
    parser.add_argument("--password", required=True, help="1C Password")
    parser.add_argument("--out", default="export_nomenclatures.json", help="Output JSON file name")
    parser.add_argument("--ignore", default="", help="Comma-separated list of group names to ignore")
    args = parser.parse_args()
    
    # Split the ignore string by commas and clean up whitespace
    ignored_list = [g.strip() for g in args.ignore.split(",")] if args.ignore else []
    
    export_nomenclature(args.db, args.user, args.password, args.out, ignored_list)
