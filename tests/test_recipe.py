import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from apick_lib.client import ApickError  # noqa: E402
from apick_lib.engine import main  # noqa: E402

with open(os.path.join(ROOT, "recipe.json"), encoding="utf-8") as fh:
    RECIPE = json.load(fh)
with open(os.path.join(HERE, "fixture.json"), encoding="utf-8") as fh:
    FX = json.load(fh)


class MockClient:
    def __init__(self, calls, fail=None):
        self.calls = calls
        self.fail = fail

    def call(self, endpoint, method="POST", params=None, files=None, json_body=False, output="json", timeout=None):
        self.calls.append({"endpoint": endpoint, "method": method, "params": params or {}, "files": files or {}})
        if self.fail:
            raise ApickError(self.fail)
        key = next((k for k in FX["mock"] if k == endpoint), None) or next(k for k in FX["mock"] if endpoint.startswith(k))
        m = FX["mock"][key]
        if "__binary" in m:
            import base64
            return {"data": None, "cost": m.get("cost"), "bytes": base64.b64decode(m["__binary"]), "content_type": "application/pdf", "filename": m.get("filename", "result.pdf")}
        return {"data": m["data"] if "data" in m else m, "cost": m.get("cost")}


def sample_input(d):
    f = os.path.join(d, FX["sampleFile"])
    kind = FX["sampleKind"]
    if kind == "none":
        return []
    if kind == "text":
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(FX["sampleText"])
    elif kind == "file":
        with open(f, "wb") as fh:
            fh.write(b"mock-bytes")
    elif kind == "csv":
        with open(f, "w", encoding="utf-8", newline="") as fh:
            fh.write(FX["sampleCsv"])
    else:
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("\n".join(FX["sampleValues"]) + "\n")
    return [f]


OPT_ARGS = [x for k, v in (FX.get("sampleOptions") or {}).items() for x in ("--" + k, str(v))]


def run(argv, input_fn=None, fail=None, no_client=False, env=None):
    d = tempfile.mkdtemp(prefix="apick-t-")
    out, err, calls = [], [], []
    try:
        inp = input_fn(d) if input_fn else []
        kwargs = dict(stdout=out.append, stderr=err.append, env=env if env is not None else {"APICK_API_KEY": "apick-mock-key-0001"}, cwd=d,
                      sleep=lambda s: None, stdin_text=lambda: "", write_bin=lambda dd, name, b: os.path.join("out", name))
        if not no_client:
            kwargs["client"] = MockClient(calls, fail)
        code = main(RECIPE, inp + argv + ["--no-save", "--state", os.path.join(d, "s.json"), "--outdir", os.path.join(d, "out")], **kwargs)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    return code, "".join(out), "".join(err), calls


class RecipeTest(unittest.TestCase):
    def test_expected_rows(self):
        code, out, err, _ = run(["--format", "json", "--yes"] + OPT_ARGS, sample_input)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["결과"], FX["expectedRows"])

    def test_expected_values(self):
        _, out, _, _ = run(["--format", "json", "--yes"] + OPT_ARGS, sample_input)
        first = json.loads(out)["결과"][0]
        for k, v in FX["expect"].items():
            self.assertEqual(str(first[k]), str(v), k)

    def test_request_shape(self):
        _, _, _, calls = run(["--format", "json", "--yes"] + OPT_ARGS, sample_input)
        self.assertEqual([c["endpoint"] for c in calls], FX["expectedEndpoints"])
        self.assertEqual(calls[0]["params"], FX["expectedFirstParams"])

    def test_api_error_row(self):
        code, out, _, _ = run(["--format", "json", "--yes"] + OPT_ARGS, sample_input, fail="모의 오류")
        self.assertEqual(code, 1)
        self.assertTrue(json.loads(out)["결과"][0]["처리상태"].startswith("오류: 모의 오류"))

    def test_dry_run(self):
        code, out, _, calls = run(["--dry-run"] + OPT_ARGS, sample_input)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 0)
        self.assertIn("dry-run", out)

    def test_missing_key(self):
        code, _, err, _ = run(["--yes"] + OPT_ARGS, sample_input, no_client=True, env={})
        self.assertEqual(code, 2)
        self.assertIn("APICK_API_KEY", err)

    def test_help(self):
        code, out, _, _ = run(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("사용법", out)


if __name__ == "__main__":
    unittest.main()
