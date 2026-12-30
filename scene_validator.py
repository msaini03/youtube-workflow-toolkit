"""Offline validation of a deliberately small, documented scene manifest format."""
import argparse
import json
import re
import sys
from pathlib import Path

MAX_FILE = 2_000_000
MAX_SCENES = 3600
FIELDS = {"id", "start_sec", "end_sec", "prompt", "continuity_in", "continuity_out",
          "voiceover", "camera", "sound"}
ROOT_FIELDS = {"version", "format", "aspect_ratio", "duration_sec", "scenes"}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class InvalidManifest(ValueError):
    """Raised for malformed transport data rather than ordinary scene findings."""


def no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidManifest("Duplicate JSON key: " + key)
        result[key] = value
    return result


def reject_constant(value):
    raise InvalidManifest("Non-finite JSON constant: " + value)


def read_manifest(path):
    with open(path, "rb") as stream:
        content = stream.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise InvalidManifest("Manifest exceeds 2 MB")
    return json.loads(content.decode("utf-8-sig"), object_pairs_hook=no_duplicate_keys,
                      parse_constant=reject_constant)


def _valid_text(value, limit):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and all(not 0xD800 <= ord(c) <= 0xDFFF and (ord(c) >= 32 or c in "\t\n\r")
                    for c in value))


def validate(doc, prompt_limit=900):
    """Return findings without modifying the manifest; errors make it invalid."""
    if type(prompt_limit) is not int or not 1 <= prompt_limit <= 100_000:
        raise ValueError("prompt_limit must be an integer from 1 to 100000")
    issues = []

    def issue(code, msg, index=None, severity="error"):
        issues.append({"severity": severity, "code": code, "scene_index": index, "message": msg})

    if not isinstance(doc, dict):
        issue("ROOT", "Root must be an object")
        return report(0, issues)
    if set(doc) != ROOT_FIELDS:
        issue("ROOT_FIELDS", "Root fields must exactly match the documented schema")
    if type(doc.get("version")) is not int or doc["version"] != 1:
        issue("VERSION", "version must be integer 1")
    fmt = doc.get("format")
    ratio = doc.get("aspect_ratio")
    if fmt not in ("short", "long"):
        issue("FORMAT", "format must be short or long")
    elif ratio != {"short": "9:16", "long": "16:9"}[fmt]:
        issue("ASPECT", "This schema requires 9:16 shorts and 16:9 long videos")
    duration = doc.get("duration_sec")
    duration_valid = type(duration) is int and 10 <= duration <= MAX_SCENES * 10 and duration % 10 == 0
    if not duration_valid:
        issue("DURATION", "duration_sec must be a positive multiple of 10, no more than 36000")
    scenes = doc.get("scenes")
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= MAX_SCENES:
        issue("SCENES", "scenes must be an array with 1 to 3600 entries")
        return report(0, issues)
    if duration_valid and duration != 10 * len(scenes):
        issue("DURATION_COUNT", "duration_sec must equal 10 times the number of scenes")
    seen = set()
    prev_out = None
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            issue("SCENE", "Scene must be an object", index)
            prev_out = None
            continue
        if set(scene) != FIELDS:
            issue("SCENE_FIELDS", "Scene fields must exactly match the documented schema", index)
        scene_id = scene.get("id")
        if not isinstance(scene_id, str) or not ID_RE.fullmatch(scene_id):
            issue("ID", "id must be 1–64 ASCII letters, digits, underscores or hyphens", index)
        elif scene_id in seen:
            issue("DUPLICATE_ID", "Duplicate id", index)
        else:
            seen.add(scene_id)
        for name, expected in (("start_sec", 10 * index), ("end_sec", 10 * (index + 1))):
            val = scene.get(name)
            if type(val) is not int or val != expected:
                issue("TIMING", f"{name} must be integer {expected}", index)
        prompt = scene.get("prompt")
        if not _valid_text(prompt, prompt_limit):
            issue("PROMPT", f"Prompt must be nonempty text of at most {prompt_limit} code points", index)
        for field in ("continuity_in", "continuity_out", "voiceover", "camera", "sound"):
            if not _valid_text(scene.get(field), 2000):
                issue("CUE", f"{field} must be nonempty safe text, at most 2000 code points", index)
        if index and prev_out is not None and scene.get("continuity_in") != prev_out:
            issue("CONTINUITY", "Continuity in must exactly match previous continuity out", index)
        current_out = scene.get("continuity_out")
        prev_out = current_out if _valid_text(current_out, 2000) else None
        if _valid_text(scene.get("voiceover"), 2000) and len(scene["voiceover"].split()) > 30:
            issue("VOICE_DENSITY", "More than 30 whitespace-delimited words in 10 seconds; listen manually",
                  index, "warning")
    return report(len(scenes), issues)


def report(count, issues):
    errors = sum(x["severity"] == "error" for x in issues)
    return {"valid": errors == 0, "scene_count": count, "errors": errors,
            "warnings": len(issues) - errors, "findings": issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--prompt-limit", type=int, default=900)
    parser.add_argument("--strict", action="store_true", help="Warnings also fail validation")
    args = parser.parse_args(argv)
    try:
        result = validate(read_manifest(args.manifest), args.prompt_limit)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        # No raw file text emitted; parse errors are safe location/shape feedback.
        print(json.dumps({"valid": False, "transport_error": str(exc)}, ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return int(not result["valid"] or (args.strict and result["warnings"] > 0))


if __name__ == "__main__":
    sys.exit(main())
