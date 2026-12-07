import ast
import os
import glob

TEST_DIR = 'tests'

test_files = glob.glob(os.path.join(TEST_DIR, '*.py'))
print(f"Analyzing {len(test_files)} test files in {TEST_DIR}...")

findings = []
total_test_funcs = 0
total_assertions = 0
suspicious_assertions = 0
mock_usages = []

class TestVisitor(ast.NodeVisitor):
    def __init__(self, filename):
        self.filename = filename
        self.current_func = None
        self.func_assertions = 0

    def visit_FunctionDef(self, node):
        is_test = node.name.startswith('test_')
        old_func = self.current_func
        old_count = self.func_assertions

        if is_test:
            self.current_func = node.name
            self.func_assertions = 0
            global total_test_funcs
            total_test_funcs += 1

            # Check if body is just pass or docstring
            body_nodes = [n for n in node.body if not isinstance(n, ast.Expr) or not isinstance(n.value, (ast.Constant, ast.Str))]
            if len(body_nodes) == 1 and isinstance(body_nodes[0], ast.Pass):
                findings.append(f"EMPTY TEST: {self.filename}:{node.lineno} {node.name} body is only 'pass'")

        self.generic_visit(node)

        if is_test:
            if self.func_assertions == 0:
                findings.append(f"ZERO ASSERTIONS: {self.filename}:{node.lineno} {node.name} has 0 assert statements")
            self.current_func = old_func
            self.func_assertions = old_count

    def visit_Assert(self, node):
        global total_assertions, suspicious_assertions
        total_assertions += 1
        if self.current_func:
            self.func_assertions += 1

        test_expr = node.test

        # Check trivial assert True
        if isinstance(test_expr, ast.Constant):
            if test_expr.value is True:
                findings.append(f"TRIVIAL ASSERT: {self.filename}:{node.lineno} assert True in {self.current_func}")
                suspicious_assertions += 1
            elif test_expr.value == 1:
                findings.append(f"TRIVIAL ASSERT: {self.filename}:{node.lineno} assert 1 in {self.current_func}")
                suspicious_assertions += 1

        # Check assert 1 == 1 or x == x
        if isinstance(test_expr, ast.Compare):
            if isinstance(test_expr.left, ast.Constant) and len(test_expr.comparators) == 1 and isinstance(test_expr.comparators[0], ast.Constant):
                if test_expr.left.value == test_expr.comparators[0].value:
                    findings.append(f"TAUTOLOGY ASSERT: {self.filename}:{node.lineno} {ast.unparse(test_expr)} in {self.current_func}")
                    suspicious_assertions += 1

        self.generic_visit(node)

    def visit_Import(self, node):
        for alias in node.names:
            if 'mock' in alias.name:
                mock_usages.append((self.filename, node.lineno, alias.name))
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        if node.module and 'mock' in node.module:
            mock_usages.append((self.filename, node.lineno, node.module))
        self.generic_visit(node)


for tf in sorted(test_files):
    if os.path.basename(tf) == '__init__.py':
        continue
    with open(tf, 'r', encoding='utf-8') as f:
        tree = ast.parse(f.read(), filename=tf)
    visitor = TestVisitor(tf)
    visitor.visit(tree)

print(f"\nAST Analysis Results:")
print(f"Total test functions: {total_test_funcs}")
print(f"Total assertions: {total_assertions}")
print(f"Suspicious assertions: {suspicious_assertions}")
print(f"Mock imports found: {len(mock_usages)}")
for m in mock_usages:
    print(f"  Mock import: {m[0]}:{m[1]} -> {m[2]}")

print(f"\nFindings count: {len(findings)}")
for f in findings:
    print(f"  - {f}")
