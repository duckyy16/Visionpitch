import ast
import pathlib

tests_dir = pathlib.Path(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\tests")

print("=== TEST SUITE INTEGRITY & AST ASSERTION AUDIT ===")

for p in sorted(tests_dir.glob("test_*.py")):
    content = p.read_text(encoding="utf-8")
    tree = ast.parse(content)
    
    test_funcs = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")]
    
    assert_count = 0
    trivial_asserts = []
    
    for fn in test_funcs:
        fn_asserts = [node for node in ast.walk(fn) if isinstance(node, ast.Assert)]
        assert_count += len(fn_asserts)
        for a in fn_asserts:
            # Check for assert True or assert 1 == 1
            if isinstance(a.test, ast.Constant) and a.test.value is True:
                trivial_asserts.append((fn.name, "assert True"))
            elif isinstance(a.test, ast.Compare):
                # check if left and right are identical constants
                if isinstance(a.test.left, ast.Constant) and len(a.test.comparators) == 1 and isinstance(a.test.comparators[0], ast.Constant):
                    if a.test.left.value == a.test.comparators[0].value:
                        trivial_asserts.append((fn.name, f"assert {a.test.left.value} == {a.test.comparators[0].value}"))
                        
    print(f"File: {p.name:32s} | Test Functions: {len(test_funcs):3d} | Total Asserts: {assert_count:3d} | Trivial Asserts: {len(trivial_asserts)}")
    if trivial_asserts:
        for fn_name, reason in trivial_asserts:
            print(f"  [FLAG] {fn_name}: {reason}")
