"""Reporter fixtures cover the old native gate's missing, ambiguous and unverified cases."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from gargli.adapters import OUTPUT_LIMIT, run_checker


class LocalCheckerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def run_script(self, body, cases=("api",), **options):
        script = self.root / "check.py"
        script.write_text(body)
        spec = {"format": "cases-json", "argv": [sys.executable, str(script)], **options}
        return run_checker(spec, list(cases), self.root)

    def report(self, report, cases=("api",), exit_code=0, **options):
        data = json.dumps(report)
        return self.run_script(f"print({data!r}); raise SystemExit({exit_code})", cases, **options)

    def test_bind_only_requested_cases_and_observations(self):
        doc = {"cases": [{"id": "api", "status": "FAIL", "observed": "session was created on HTTP 401"},
                         {"id": "ui", "status": "PASS", "observed": "logged in"}]}
        result = self.report(doc, exit_code=1)
        self.assertEqual(set(result["cases"]), {"api"})
        case = result["cases"]["api"]
        self.assertEqual(case["status"], "FAIL")
        self.assertIn("HTTP 401", case["observed"])
        actual_sha = hashlib.sha256((json.dumps(doc) + "\n").encode()).hexdigest()
        self.assertEqual(case["evidence"], "stdout:sha256:" + actual_sha)
        self.assertEqual(result["receipt"]["exit_code"], 1)

    def test_exit_zero_requires_a_named_observed_pass(self):
        row = {"id": "api", "status": "PASS", "observed": "401; no session"}
        for rows, code in [([row], "CASE_PASSED"), ([], "CASE_MISSING"),
                           ([row, row], "AMBIGUOUS_CASE"), ([dict(row, status="SKIP")], "CASE_SKIPPED"),
                           ([dict(row, observed="")], "MISSING_OBSERVATION"),
                           ([dict(row, status="SOMETHING_ELSE")], "UNKNOWN_CASE_STATUS")]:
            with self.subTest(code=code):
                case = self.report({"cases": rows})["cases"]["api"]
                self.assertEqual(case["code"], code)
                self.assertEqual(case["status"], "PASS" if code == "CASE_PASSED" else "UNVERIFIED")

    def test_environment_error_invalid_report_and_nonzero_exit(self):
        for stdout in ["all tests passed", '{"cases": [], "cases": []}',
                       '{"extra": NaN, "cases": []}', "[]"]:
            case = self.run_script(f"print({stdout!r})")["cases"]["api"]
            self.assertEqual(case["code"], "INVALID_REPORT")
        doc = {"cases": [{"id": "api", "status": "PASS", "observed": "HTTP 200"}]}
        self.assertEqual(self.report(doc, exit_code=1)["cases"]["api"]["code"], "CHECKER_EXIT")
        result = run_checker({"format": "cases-json", "argv": [str(self.root / "absent")]}, ["api"], self.root)
        self.assertEqual(result["cases"]["api"]["code"], "LAUNCH_ERROR")

    def test_unsupported_does_not_start_program(self):
        result = self.run_script("open('side-effect','w').close()", format="browser-snapshot")
        self.assertEqual(result["cases"]["api"]["code"], "UNSUPPORTED_CHECKER")
        self.assertFalse((self.root / "side-effect").exists())

    def test_timeout_after_pipe_close_and_output_budget(self):
        timed = self.run_script("import os,time; os.close(1); os.close(2); time.sleep(10)", timeout_seconds=1)
        self.assertEqual(timed["cases"]["api"]["code"], "TIMEOUT")
        overflow = self.run_script(f"import sys; sys.stderr.buffer.write(b'x' * {OUTPUT_LIMIT+1})")
        self.assertEqual(overflow["cases"]["api"]["code"], "OUTPUT_LIMIT")
        self.assertLessEqual(overflow["receipt"]["stderr_bytes_captured"], OUTPUT_LIMIT)

    def test_playwright_one_result_per_title_and_no_flaky_green(self):
        passed = {"expectedStatus": "passed", "status": "expected", "results": [{"status": "passed", "retry": 0}]}
        skipped = dict(passed, status="skipped", results=[{"status": "skipped", "retry": 0}])
        for tests, code in [([passed], "CASE_PASSED"), ([passed, passed], "AMBIGUOUS_CASE"),
                            ([skipped], "CASE_SKIPPED"), ([dict(passed, status="flaky")], "AMBIGUOUS_ATTEMPT"),
                            ([dict(passed, expectedStatus="failed")], "NONSTANDARD_EXPECTATION")]:
            with self.subTest(code=code):
                doc = {"errors": [], "suites": [{"specs": [], "suites": [{"specs": [{"title": "api", "tests": tests}]}]}]}
                case = self.report(doc, format="playwright-json")["cases"]["api"]
                self.assertEqual(case["code"], code)

    def test_out_of_test_playwright_errors_block(self):
        doc = {"errors": [{"message": "global teardown failed"}], "suites": []}
        self.assertEqual(self.report(doc, format="playwright-json")["cases"]["api"]["code"], "INVALID_REPORT")

    @unittest.skipUnless(os.environ.get("GARGLI_PLAYWRIGHT_CLI"), "set GARGLI_PLAYWRIGHT_CLI to installed playwright/cli.js")
    def test_real_playwright_runner(self):
        # Versioned Playwright distribution supplied by the caller. No browser install.
        cli = Path(os.environ["GARGLI_PLAYWRIGHT_CLI"]).resolve(strict=True)
        test_lib = json.dumps(str(cli.with_name("test.js")))
        (self.root / "qa.spec.js").write_text(
            f"const {{test, expect}} = require({test_lib});\n"
            "test('api', async () => { expect({status:401, session:null}.session).toBeNull(); });\n"
            "test.skip('skipped', async () => {});\n"
        )
        spec = {"argv": ["node", str(cli), "test", "--reporter=json", "--workers=1"], "format": "playwright-json"}
        result = run_checker(spec, ["api", "skipped", "missing"], self.root)
        self.assertEqual(result["receipt"]["reason"], "EXITED", result["receipt"])
        self.assertEqual({k:v["code"] for k,v in result["cases"].items()},
                         {"api":"CASE_PASSED", "skipped":"CASE_SKIPPED", "missing":"CASE_MISSING"})


if __name__ == "__main__":
    unittest.main()
