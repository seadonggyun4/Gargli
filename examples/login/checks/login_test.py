"""The project's existing command. Exercise the WSGI target without a listening port."""
import json
from pathlib import Path
from runpy import run_path

application = run_path(str(Path(__file__).resolve().parents[1] / "product" / "login.py"))["application"]
cases = []
for case, credential, expected_code, expects_session in [
    ("valid", "Bearer demo", 200, True), ("invalid", "invalid", 401, False)
]:
    response = []
    list(application({"HTTP_AUTHORIZATION": credential}, lambda status, headers: response.extend([status, headers])))
    status, headers = response
    has_session = any(k.lower() == "set-cookie" for k, _ in headers)
    actual = int(status.split()[0])
    cases.append({"id": case, "status": "PASS" if (actual, has_session) == (expected_code, expects_session) else "FAIL",
                  "observed": f"HTTP {actual}, session cookie present={has_session}"})
print(json.dumps({"cases": cases}))
raise SystemExit(int(any(case["status"] == "FAIL" for case in cases)))
