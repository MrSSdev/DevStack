"""Verify the exact fixture route filters without starting installed services."""
import ast
from pathlib import Path
import re
import unittest


class BrowserContextOriginContractTests(unittest.TestCase):
    def exercise_route(self, fixture, origin_name, setup):
        path = Path(__file__).with_name(fixture)
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        names = {origin_name, 'EXTERNAL_HTTP'}
        assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                       and isinstance(node.targets[0], ast.Name) and node.targets[0].id in names]
        self.assertEqual(len(assignments), 2)
        registration = next(node for node in ast.walk(setup(tree)) if isinstance(node, ast.Call)
                            and isinstance(node.func, ast.Attribute) and node.func.attr == 'route')
        # Execute the actual fixture's route registration with a fake browser.
        observed = []
        context = type('Context', (), {'route': lambda _, pattern, handler: observed.append(pattern)})()
        harness = {'re': re, 'context': context,
                   'self': type('Acceptance', (), {'context': context, 'guard_external_request': lambda _: None})()}
        module = ast.Module(body=assignments + [ast.Expr(value=registration, lineno=1, col_offset=0)],
                            type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), harness)
        self.assertEqual(len(observed), 1)
        route = observed[0]
        self.assertEqual(harness[origin_name], 'https://devstack.local')
        for allowed in ('https://devstack.local', 'https://devstack.local/',
                        'https://devstack.local/#/projects', 'https://devstack.local/api/session'):
            self.assertIsNone(route.match(allowed), allowed)
        for guarded in ('http://devstack.local/', 'https://devstack.local:8443/',
                        'https://devstack.test/', 'https://paperclip.local/',
                        'https://project-fixture.test/', 'https://devstack.local.example.invalid/',
                        'https://devstack.local@external.invalid/', 'https://example.invalid/tracker'):
            self.assertIsNotNone(route.match(guarded), guarded)

    def test_shared_browser_suite_guard(self):
        def set_up(tree):
            suite = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                         and node.name == 'BrowserAcceptance')
            return next(node for node in suite.body if isinstance(node, ast.FunctionDef) and node.name == 'setUp')
        self.exercise_route('browser-smoke.py', 'BASE', set_up)

    def test_tools_browser_suite_guard(self):
        def exercise(tree):
            return next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'exercise')
        self.exercise_route('extensions-browser-smoke.py', 'ORIGIN', exercise)


if __name__ == '__main__':
    unittest.main()
