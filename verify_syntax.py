import ast
try:
    ast.parse(open("check_links.py").read())
    print("Syntax OK")
except SyntaxError as e:
    print(f"Syntax Error: {e}")