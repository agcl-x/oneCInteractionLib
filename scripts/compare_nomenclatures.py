import json
import argparse
from deepdiff import DeepDiff

def compare_exports(file1, file2, ignore_order=True):
    print(f"Comparing '{file1}' and '{file2}'...")
    
    try:
        with open(file1, 'r', encoding='utf-8') as f1:
            data1 = json.load(f1)
    except Exception as e:
        print(f"Error reading {file1}: {e}")
        return

    try:
        with open(file2, 'r', encoding='utf-8') as f2:
            data2 = json.load(f2)
    except Exception as e:
        print(f"Error reading {file2}: {e}")
        return
        
    # Using deepdiff to compare the nested JSON structures
    # ignore_order=True helps when lists (like sub_groups or nomenclatures) come back in a different order
    diff = DeepDiff(data1, data2, ignore_order=ignore_order)
    
    if not diff:
        print("The files are identical!")
    else:
        print("Differences found:")
        print(json.dumps(json.loads(diff.to_json()), indent=2, ensure_ascii=False))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare two nomenclature JSON exports")
    parser.add_argument("file1", help="First JSON file")
    parser.add_argument("file2", help="Second JSON file")
    parser.add_argument("--strict-order", action="store_true", help="Do not ignore order in lists")
    args = parser.parse_args()
    
    # We might need deepdiff installed for this script to work.
    # If it is not installed, the user can install it via: pip install deepdiff
    compare_exports(args.file1, args.file2, ignore_order=not args.strict_order)
