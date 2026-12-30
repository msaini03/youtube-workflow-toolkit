# YouTube Workflow Toolkit

A dependency-free offline validator for original scripted video production manifests. Before handing scenes to an editor, catch discontinuities, mistimed 10-second slots, oversized prompts, missing cues, duplicate IDs and incorrect duration/aspect metadata.

**No video generation, account connection, upload, provider integration, network calls, secret/key requirement, or publishing is performed.** The defaults are a chosen project convention, not a claim about a particular provider's API.

## Run

Requires Python 3.10 or later.

~~~sh
python scene_validator.py examples/observatory.json
python scene_validator.py examples/observatory.json --strict --prompt-limit 900
python -m unittest discover -s tests -v
~~~

The included fictional observatory example returns a JSON report with valid=true, two scenes, zero errors and zero warnings. Exit status 0: checks pass; 1: validation findings (or a warning with --strict); 2: invalid JSON, invalid arguments, or unreadable input.

## Version 1 schema

Exactly these root fields:

| Field | Type / rule |
|---|---|
| version | Integer 1 |
| format | short or long |
| aspect_ratio | 9:16 for short and 16:9 for long |
| duration_sec | Positive integer multiple of 10, exactly 10 * scene count; max 36,000 |
| scenes | 1–3,600 ordered objects |

Each scene has exactly these fields:

- id: unique ASCII letters/digits/underscore/hyphen, 1–64 chars.
- start_sec and end_sec: integers in sequential 10-second slots starting at zero.
- prompt: nonblank string, at most 900 Unicode code points by default; CLI limit is configurable.
- continuity_in and continuity_out: nonblank text, exact equality between consecutive scene boundaries.
- voiceover, camera, sound: nonblank cues. Use an explicit phrase such as "silence" if no sound is intended. Cues are at most 2,000 code points.
- A warning suggests manual listening if a voiceover has more than 30 whitespace-delimited words in one slot.

UTF-8 JSON up to 2 MB; UTF-8 BOM is accepted. Duplicate JSON keys, non-finite constants, unknown fields, invalid surrogates in cues and unexpected controls fail closed. The CLI emits machine-readable JSON; issue indexes are zero-based. A bounded prompt length is a local check, not provider-specific character/grapheme/token counting.

## Scope and limits

Continuity matching is exact metadata equality, not visual continuity. Voice density is a rough warning, not evidence of language-specific narration duration. The checker does not verify copyright, factual accuracy, cinema quality, image contents, realistic motion, voice synthesis, captions, actual 4K output, or upload readiness. It never reads a provider's credentials or sends user data externally. Review real rendered outputs independently.

The example is fictional and is not an actual production or client project. MIT licensed.

## Clip production queue and verification

The independent workflow CLI provides an explicit artifact lifecycle. It validates the manifest before producing a queue, imports evidence from actual local MP4 clips, and re-probes/hash-checks every clip when producing a draft publishing plan. No hidden account connection, generation, assembly, or upload occurs.

~~~sh
python workflow.py plan examples/observatory.json > queue.json
# Generate or record your own licensed/original clips externally. Save them using
# the names in queue.json: 0001-S01.mp4, 0002-S02.mp4, etc.
python workflow.py import-clips examples/observatory.json ./clips > inventory.json
python workflow.py publishing-plan examples/observatory.json ./clips inventory.json examples/publishing-draft.json > review-plan.json
~~~

Import/verification requires an installed FFprobe executable (part of FFmpeg) on PATH. The checker accepts only local MP4 files with exact expected basenames; it rejects symbolic links, traversal, non-MP4 names, missing files, clips outside the 1-byte–2 GB bound, changed file metadata, unknown measurements, and unsupported containers/settings. Every video stream and container duration must be within 100 ms of ten seconds, with exactly one video stream and an exact aspect ratio. It records the file byte count, SHA-256, measured durations, width, height, and audio-stream presence. This is metadata measurement, not complete decode, visual or audio quality assurance. The inventory hash is tied to the exact manifest. Publication planning rejects reordered, stale, or type-confused evidence and re-measures real files, rather than trusting supplied JSON.

The publishing draft contains only title, description, tags, language, a visibility intent, and desired resolution (720p, 1080p or 2160p). No channel/account identifiers or credentials are accepted. The report lists clips below the desired native pixel dimensions, so an upscaled image is not automatically called authentic 4K. There is no actual final render; a successful metadata audit always returns CLIPS_VERIFIED_REVIEW_REQUIRED with manual checks and publish_performed=false. Exit code 1 is HOLD, not a partial publish. Every workflow writes JSON to standard output only.

The optional real-media tests create two tiny, silent, solid-color original clips with FFmpeg in a temporary folder. These are intentionally not cinematic examples, and below-resolution holds are tested. Tests still run without FFmpeg, skipping media-dependent tests explicitly. The tool is not an official YouTube product and does not implement an API integration or mobile-app automation.

This project can help an authorized creator execute and verify a script-to-clips handoff. It cannot generate unlimited clips or publish automatically. No paid service or secret value is required, and there are no environment credential placeholders because the tool has no authenticated feature.
