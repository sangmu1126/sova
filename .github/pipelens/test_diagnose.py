import unittest

from diagnose import diagnose


class DiagnosisTests(unittest.TestCase):
    def test_pytest_mapping_error_requires_location_and_exception(self):
        line = "E    KeyError: 'os'"
        self.assertIn("unknown", diagnose(line)[0])
        report = diagnose(line + "\ninfra/check.py:34: KeyError")
        self.assertIn("test_failure", report[0])
        self.assertIn("infra/check.py:34", report[-1])

    def test_assertion_and_prettier_locations(self):
        self.assertIn(
            "tests/orders.py:106", diagnose("tests/orders.py:106: AssertionError")[-1]
        )
        report = diagnose(
            "[warn] src/components/Example.tsx\n"
            "[warn] Code style issues found in the above file. Run Prettier with --write."
        )
        self.assertIn("console/src/components/Example.tsx", report[-1])

    def test_registry_error_and_untrusted_text(self):
        report = diagnose(
            "Error response from daemon: https://auth.docker.io/token: 403 Forbidden\n"
            "API_KEY=never-print-this\n<img src=invalid>"
        )
        self.assertIn("Docker Hub", report[0])
        self.assertNotIn("never-print-this", str(report))
        self.assertNotIn("<img", str(report))


if __name__ == "__main__":
    unittest.main()
