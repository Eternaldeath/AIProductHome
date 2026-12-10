import ast
import sys

try:
    with open(r"d:\Data\Code\AI\AIProductHome\check_links.py", encoding="utf-8") as f:
        content = f.read()
    ast.parse(content)
    print("Syntax OK")
except SyntaxError as e:
    print(f"Syntax Error: {e}")
    sys.exit(1)