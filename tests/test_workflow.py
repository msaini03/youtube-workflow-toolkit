import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from workflow import (WorkflowError, digest, import_clips, local_clip, plan,
                      publishing_plan, verify_metadata)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/observatory.json"
META = ROOT / "examples/publishing-draft.json"


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.meta = json.loads(META.read_text(encoding="utf-8"))

    def test_order_and_filenames(self):
        result = plan(self.doc)
        self.assertEqual(result["manifest_sha256"], digest(self.doc))
        self.assertEqual([x["expected_filename"] for x in result["queue"]],
                         ["0001-S01.mp4", "0002-S02.mp4"])
        self.assertEqual(result["status"], "AWAITING_CLIPS")
        self.assertEqual([x["start_sec"] for x in result["queue"]], [0, 10])

    def test_invalid_manifest_blocked(self):
        self.doc["scenes"][1]["continuity_in"] = "unrelated"
        with self.assertRaises(WorkflowError):
            plan(self.doc)

    def test_hash_stable_key_order_and_changes(self):
        self.assertEqual(digest(dict(reversed(list(self.doc.items())))), digest(self.doc))
        modified = copy.deepcopy(self.doc)
        modified["scenes"][0]["voiceover"] = "Changed."
        self.assertNotEqual(digest(modified), digest(self.doc))

    def test_metadata_validate(self):
        self.assertEqual(verify_metadata(self.meta, "short"), [2160, 3840])
        self.meta["tags"] = ["one", "ONE"]
        with self.assertRaises(WorkflowError):
            verify_metadata(self.meta, "short")

    def test_metadata_reject_unknown_or_overlong_fields(self):
        for change in ({"channel_id": "not-allowed"}, {"title": "x" * 101},
                       {"visibility_intent": "send"}, {"target_resolution": []}):
            modified = {**self.meta, **change}
            with self.assertRaises(WorkflowError):
                verify_metadata(modified, "short")

    def test_missing_and_traversal_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("../private.mp4", "file:///x.mp4", "missing.mp4"):
                with self.assertRaises((WorkflowError, OSError)):
                    local_clip(directory, name)

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "original.mp4").write_bytes(b"not video")
            (root / "alias.mp4").symlink_to(root / "original.mp4")
            with self.assertRaises(WorkflowError):
                local_clip(root, "alias.mp4")

    def test_missing_clip_cannot_be_measured(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(WorkflowError):
                import_clips(self.doc, folder)

    def test_cli_plan(self):
        run = subprocess.run([sys.executable, str(ROOT / "workflow.py"), "plan", str(EXAMPLE)],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        self.assertEqual(json.loads(run.stdout)["status"], "AWAITING_CLIPS")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg/FFprobe optional; real media tests skipped")
class RealMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.temp.name)
        cls.doc = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        cls.meta = json.loads(META.read_text(encoding="utf-8"))
        for name in ("0001-S01.mp4", "0002-S02.mp4"):
            cls.render(name, "90x160", "10", "blue")
        cls.inventory = import_clips(cls.doc, cls.folder)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def render(cls, name, size, seconds, color):
        # Synthetic silent solid-color video. No music, external assets or network.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s={size}:r=10:d={seconds}", "-an", "-c:v", "mpeg4",
                        str(cls.folder / name)], check=True, capture_output=True, timeout=20)

    def test_real_metadata_and_draft(self):
        self.assertEqual(len(self.inventory["clips"]), 2)
        self.assertEqual(self.inventory["clips"][0]["video_duration_ms"], 10000)
        self.assertEqual(self.inventory["clips"][0]["width"], 90)
        self.assertFalse(self.inventory["clips"][0]["has_audio_stream"])
        report = publishing_plan(self.doc, self.inventory, self.folder, self.meta)
        self.assertEqual(report["status"], "CLIPS_VERIFIED_REVIEW_REQUIRED")
        self.assertEqual(report["clips_below_target_resolution"], ["S01", "S02"])
        self.assertFalse(report["publish_performed"])

    def test_reordered_inventory_held(self):
        inventory = copy.deepcopy(self.inventory)
        inventory["clips"].reverse()
        with self.assertRaises(WorkflowError):
            publishing_plan(self.doc, inventory, self.folder, self.meta)

    def test_tampered_hash_and_type_held(self):
        for field, val in (("sha256", "0" * 64), ("has_audio_stream", 0)):
            inventory = copy.deepcopy(self.inventory)
            inventory["clips"][0][field] = val
            with self.assertRaises(WorkflowError):
                publishing_plan(self.doc, inventory, self.folder, self.meta)

    def test_wrong_duration_and_aspect_are_held(self):
        for size, seconds in (("90x160", "9"), ("160x90", "10")):
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                shutil.copy2(self.folder / "0002-S02.mp4", folder / "0002-S02.mp4")
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                                f"color=c=red:s={size}:r=10:d={seconds}", "-an", "-c:v", "mpeg4",
                                str(folder / "0001-S01.mp4")], check=True, capture_output=True, timeout=20)
                with self.assertRaises(WorkflowError):
                    import_clips(self.doc, folder)

    def test_modified_actual_bytes_held(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for clip in self.inventory["clips"]:
                shutil.copy2(self.folder / clip["filename"], folder / clip["filename"])
            with (folder / "0001-S01.mp4").open("ab") as stream:
                stream.write(b"changed byte evidence")
            with self.assertRaises(WorkflowError):
                publishing_plan(self.doc, self.inventory, folder, self.meta)

    def test_cli_import_and_publishing_roundtrip(self):
        inv = self.folder / "test-inventory.json"
        cmd = [sys.executable, str(ROOT / "workflow.py"), "import-clips", str(EXAMPLE), str(self.folder)]
        run = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        inv.write_text(run.stdout, encoding="utf-8")
        cmd = [sys.executable, str(ROOT / "workflow.py"), "publishing-plan", str(EXAMPLE),
               str(self.folder), str(inv), str(META)]
        run = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0)
        self.assertFalse(json.loads(run.stdout)["publish_performed"])


if __name__ == "__main__":
    unittest.main()
