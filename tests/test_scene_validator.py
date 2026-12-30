import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scene_validator import InvalidManifest, read_manifest, validate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/observatory.json"


class SceneValidatorTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def codes(self, document):
        return {f["code"] for f in validate(document)["findings"]}

    def test_sample(self):
        self.assertEqual(validate(self.doc), {
            "valid": True, "scene_count": 2, "errors": 0, "warnings": 0, "findings": []})

    def test_long_mode(self):
        self.doc.update(format="long", aspect_ratio="16:9")
        self.assertTrue(validate(self.doc)["valid"])

    def test_wrong_ratio(self):
        self.doc["aspect_ratio"] = "16:9"
        self.assertIn("ASPECT", self.codes(self.doc))

    def test_exact_duration_and_timing(self):
        self.doc["duration_sec"] = 30
        self.doc["scenes"][0]["end_sec"] = 9
        self.doc["scenes"][1]["start_sec"] = 11
        self.assertEqual(self.codes(self.doc), {"DURATION_COUNT", "TIMING"})

    def test_bool_is_not_integer(self):
        self.doc["version"] = True
        self.doc["scenes"][0]["start_sec"] = False
        self.assertEqual(self.codes(self.doc), {"VERSION", "TIMING"})

    def test_unicode_count(self):
        self.doc["scenes"][0]["prompt"] = "अ" * 900
        self.assertTrue(validate(self.doc)["valid"])
        self.doc["scenes"][0]["prompt"] += "अ"
        self.assertIn("PROMPT", self.codes(self.doc))

    def test_continuity(self):
        self.doc["scenes"][1]["continuity_in"] = "different lantern"
        self.assertIn("CONTINUITY", self.codes(self.doc))

    def test_duplicate_id_and_missing_fields(self):
        self.doc["scenes"][1]["id"] = self.doc["scenes"][0]["id"]
        del self.doc["scenes"][1]["camera"]
        self.assertTrue({"DUPLICATE_ID", "SCENE_FIELDS", "CUE"} <= self.codes(self.doc))

    def test_root_and_scene_type_fail_closed(self):
        self.assertIn("ROOT", self.codes([]))
        self.doc["scenes"][0] = None
        self.assertIn("SCENE", self.codes(self.doc))

    def test_invalid_cue_codepoints(self):
        self.doc["scenes"][0]["camera"] = "\ud800"
        self.assertIn("CUE", self.codes(self.doc))

    def test_nonfinite_and_duplicate_json_key(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.json"
            for data in ['{"version":1,"version":2}', '{"version":NaN}']:
                p.write_text(data, encoding="utf-8")
                with self.assertRaises(InvalidManifest):
                    read_manifest(p)

    def test_input_not_mutated(self):
        before = copy.deepcopy(self.doc)
        validate(self.doc)
        self.assertEqual(before, self.doc)

    def test_warning(self):
        self.doc["scenes"][0]["voiceover"] = "word " * 31
        result = validate(self.doc)
        self.assertTrue(result["valid"])
        self.assertEqual(result["warnings"], 1)

    def test_cli_success(self):
        run = subprocess.run([sys.executable, str(ROOT / "scene_validator.py"), str(EXAMPLE)],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        self.assertTrue(json.loads(run.stdout)["valid"])

    def test_cli_strict_warning(self):
        self.doc["scenes"][0]["voiceover"] = "word " * 31
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "dense.json"
            p.write_text(json.dumps(self.doc), encoding="utf-8")
            run = subprocess.run([sys.executable, str(ROOT / "scene_validator.py"), str(p), "--strict"],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 1)

    def test_cli_bad_json_transport(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "invalid.json"
            p.write_text("{", encoding="utf-8")
            run = subprocess.run([sys.executable, str(ROOT / "scene_validator.py"), str(p)],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 2)
            self.assertFalse(json.loads(run.stdout)["valid"])


if __name__ == "__main__":
    unittest.main()
