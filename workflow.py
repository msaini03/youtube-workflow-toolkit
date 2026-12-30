"""Prepare, import and independently recheck an offline video production queue."""
import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from scene_validator import read_manifest, validate, no_duplicate_keys, reject_constant

MAX_FILE_BYTES = 2_000_000_000
MANIFEST_LIMIT = 2_000_000
TOLERANCE_MS = 100
BASENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.mp4$", re.IGNORECASE)


class WorkflowError(ValueError):
    pass


def read_json(path):
    with open(path, "rb") as stream:
        raw = stream.read(MANIFEST_LIMIT + 1)
    if len(raw) > MANIFEST_LIMIT:
        raise WorkflowError("JSON document exceeds 2 MB")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=no_duplicate_keys,
                      parse_constant=reject_constant)


def digest(doc):
    raw = json.dumps(doc, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def plan(doc):
    outcome = validate(doc)
    if not outcome["valid"]:
        raise WorkflowError("Invalid scene manifest; run scene_validator.py for findings")
    return {"version": 1, "manifest_sha256": digest(doc), "status": "AWAITING_CLIPS",
            "format": doc["format"], "aspect_ratio": doc["aspect_ratio"],
            "duration_sec": doc["duration_sec"], "queue": [
                {"id": scene["id"], "start_sec": scene["start_sec"],
                 "end_sec": scene["end_sec"], "prompt": scene["prompt"],
                 "continuity_in": scene["continuity_in"], "continuity_out": scene["continuity_out"],
                 "voiceover": scene["voiceover"], "camera": scene["camera"], "sound": scene["sound"],
                 "expected_filename": f"{index:04d}-{scene['id']}.mp4",
                 "status": "AWAITING_CLIP"}
                for index, scene in enumerate(doc["scenes"], 1)]}


def local_clip(directory, filename):
    if not isinstance(filename, str) or not BASENAME_RE.fullmatch(filename) or ".." in filename:
        raise WorkflowError("Expected a simple .mp4 basename; no paths or traversal")
    if Path(directory).is_symlink():
        raise WorkflowError("Clip directory must not be a symbolic link")
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise WorkflowError("Clip directory must be a directory")
    path = root / filename
    if path.is_symlink() or not path.is_file() or path.resolve(strict=True).parent != root:
        raise WorkflowError(f"Missing or unsafe clip file: {filename}")
    size = path.stat().st_size
    if not 1 <= size <= MAX_FILE_BYTES:
        raise WorkflowError(f"Clip size must be 1 to {MAX_FILE_BYTES} bytes: {filename}")
    return path


def measured_clip(directory, filename, ffprobe="ffprobe"):
    """Use actual FFprobe metadata and SHA256. Never execute media as code."""
    path = local_clip(directory, filename)
    before = path.stat()
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    if not shutil.which(ffprobe):
        raise WorkflowError("FFprobe not installed; metadata cannot be verified")
    try:
        # Deliberately restricted to local MP4/MOV demuxing. Disable external data references.
        result = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file",
                                 "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
                                 "-show_entries", "format=duration:stream=codec_type,width,height,duration",
                                 "-of", "json", str(path)], capture_output=True, timeout=20, check=True)
        data = json.loads(result.stdout.decode("utf-8"))
    except (subprocess.SubprocessError, OSError, UnicodeError, ValueError) as exc:
        raise WorkflowError(f"FFprobe could not verify MP4 metadata: {filename}") from exc
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise WorkflowError(f"Clip changed during measurement: {filename}")
    streams = data.get("streams", [])
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    if len(video_streams) != 1:
        raise WorkflowError(f"Expected exactly one video stream: {filename}")
    video = video_streams[0]
    try:
        v = Decimal(str(video["duration"]))
        container = Decimal(str(data["format"]["duration"]))
        if not v.is_finite() or not container.is_finite() or not 0 < v <= 86400 or not 0 < container <= 86400:
            raise ValueError("Duration out of range")
        duration_ms = int((v * 1000).to_integral_value())
        container_ms = int((container * 1000).to_integral_value())
        width, height = video["width"], video["height"]
        if type(width) is not int or type(height) is not int or not 0 < width <= 16384 or not 0 < height <= 16384:
            raise ValueError("Resolution out of range")
    except (KeyError, TypeError, InvalidOperation, ValueError) as exc:
        raise WorkflowError(f"Invalid measured video duration/resolution: {filename}") from exc
    return {"filename": filename, "sha256": sha.hexdigest(), "bytes": after.st_size,
            "video_duration_ms": duration_ms, "container_duration_ms": container_ms,
            "width": width, "height": height,
            "has_audio_stream": any(s.get("codec_type") == "audio" for s in streams)}


def _check_clip(measurement, scene, ratio):
    if abs(measurement["video_duration_ms"] - 10000) > TOLERANCE_MS:
        raise WorkflowError(f"{scene['id']}: video duration deviates by more than 100 ms")
    if abs(measurement["container_duration_ms"] - 10000) > TOLERANCE_MS:
        raise WorkflowError(f"{scene['id']}: container duration deviates by more than 100 ms")
    x, y = map(int, ratio.split(":"))
    if measurement["width"] * y != measurement["height"] * x:
        raise WorkflowError(f"{scene['id']}: measured aspect ratio differs from manifest")


def import_clips(doc, directory):
    queue = plan(doc)
    records = []
    for row in queue["queue"]:
        measurement = measured_clip(directory, row["expected_filename"])
        _check_clip(measurement, row, queue["aspect_ratio"])
        records.append({"id": row["id"], **measurement})
    return {"version": 1, "manifest_sha256": queue["manifest_sha256"],
            "status": "CLIPS_MEASURED", "clips": records}


PUBLISH_FIELDS = {"title", "description", "tags", "language", "visibility_intent", "target_resolution"}
RESOLUTIONS = {
    "short": {"720p": [720, 1280], "1080p": [1080, 1920], "2160p": [2160, 3840]},
    "long": {"720p": [1280, 720], "1080p": [1920, 1080], "2160p": [3840, 2160]},
}


def verify_metadata(metadata, fmt):
    if not isinstance(metadata, dict) or set(metadata) != PUBLISH_FIELDS:
        raise WorkflowError("Publishing metadata fields must match documented schema")
    def goodstr(s, limit):
        return (isinstance(s, str) and bool(s.strip()) and len(s) <= limit
                and all((ord(c) >= 32 or c in "\t\n\r") and not 0xD800 <= ord(c) <= 0xDFFF for c in s))
    if not goodstr(metadata["title"], 100) or not goodstr(metadata["description"], 5000):
        raise WorkflowError("Title/description must be nonblank and within chosen 100/5000 code point limits")
    tags = metadata["tags"]
    if (not isinstance(tags, list) or len(tags) > 30
            or any(not goodstr(tag, 50) for tag in tags) or len({tag.casefold() for tag in tags}) != len(tags)):
        raise WorkflowError("Tags: maximum 30 unique nonblank strings, ≤50 code points each")
    if not goodstr(metadata["language"], 30):
        raise WorkflowError("Language must be a nonblank label up to 30 characters")
    if metadata["visibility_intent"] not in ("private", "unlisted", "public"):
        raise WorkflowError("visibility_intent is a draft label: private, unlisted or public")
    resolution = metadata["target_resolution"]
    if not isinstance(resolution, str) or resolution not in RESOLUTIONS[fmt]:
        raise WorkflowError("target_resolution must be 720p, 1080p or 2160p")
    return RESOLUTIONS[fmt][resolution]


def publishing_plan(doc, inventory, directory, metadata):
    queue = plan(doc)
    if (not isinstance(inventory, dict) or set(inventory) != {"version", "manifest_sha256", "status", "clips"}
            or type(inventory.get("version")) is not int or inventory["version"] != 1
            or inventory.get("status") != "CLIPS_MEASURED"
            or inventory.get("manifest_sha256") != queue["manifest_sha256"]):
        raise WorkflowError("Inventory does not match this manifest")
    # Re-measure files; stale/tampered expected byte/hash/metadata or reordering is rejected.
    actual = import_clips(doc, directory)
    if inventory != actual:
        raise WorkflowError("Inventory disagrees with measured clips; re-import and review")
    # Python compares bool/int as equal. Also require byte-equivalent canonical JSON structure.
    if digest(inventory) != digest(actual):
        raise WorkflowError("Inventory contains unexpected field types")
    target = verify_metadata(metadata, doc["format"])
    below_target = [clip["id"] for clip in actual["clips"]
                    if clip["width"] < target[0] or clip["height"] < target[1]]
    return {"version": 1, "status": "CLIPS_VERIFIED_REVIEW_REQUIRED",
            "manifest_sha256": queue["manifest_sha256"], "inventory_sha256": digest(actual),
            "clip_count": len(actual["clips"]), "ordered_clips": actual["clips"],
            "publishing_metadata_draft": metadata, "target_width": target[0], "target_height": target[1],
            "clips_below_target_resolution": below_target,
            "checklist": [
                {"step": "Scene ordering and exact continuity labels", "state": "validated"},
                {"step": "Actual MP4 bytes and probe metadata match inventory", "state": "validated"},
                {"step": "Target resolution check", "state": "hold" if below_target else "pass",
                 "note": "Upscaling does not create authentic native detail"},
                {"step": "Human visual review, actual character continuity, rights and claims", "state": "manual"},
                {"step": "Assemble and review narration, sound, captions and final video decode", "state": "manual"},
                {"step": "Verify final exported duration, dimensions, visual/audio quality", "state": "manual"},
                {"step": "Confirm correct channel, policy and publication authorization", "state": "manual"},
                {"step": "Upload/schedule through official authorized workflow", "state": "not_performed"}],
            "publish_performed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan", help="Export ordered prompt/manual clip-generation queue")
    p.add_argument("manifest", type=Path)
    p = sub.add_parser("import-clips", help="Measure local MP4 files by expected basename, no network")
    p.add_argument("manifest", type=Path)
    p.add_argument("clip_directory", type=Path)
    p = sub.add_parser("publishing-plan", help="Re-check local files and export draft publication checklist")
    p.add_argument("manifest", type=Path)
    p.add_argument("clip_directory", type=Path)
    p.add_argument("inventory", type=Path)
    p.add_argument("metadata", type=Path)
    args = parser.parse_args(argv)
    try:
        doc = read_manifest(args.manifest)
        if args.command == "plan":
            result = plan(doc)
        elif args.command == "import-clips":
            result = import_clips(doc, args.clip_directory)
        else:
            result = publishing_plan(doc, read_json(args.inventory), args.clip_directory,
                                     read_json(args.metadata))
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        print(json.dumps({"status": "HOLD", "error": str(exc)}, ensure_ascii=True))
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
