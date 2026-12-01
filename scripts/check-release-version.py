"""Validate plugin versions or update them from a published release tag."""

import argparse
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = (".claude-plugin/plugin.json", "skills/.codex-plugin/plugin.json")
COMPONENT = r"(?:0|[1-9][0-9]*)"
VERSION = rf"{COMPONENT}\.{COMPONENT}\.{COMPONENT}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply-tag", help="apply a stable release tag, e.g. v0.3.1")
    args = parser.parse_args()
    versions = {}
    contents = {}
    for manifest in MANIFESTS:
        contents[manifest] = (ROOT / manifest).read_text()
        version = json.loads(contents[manifest])["version"]
        if not isinstance(version, str) or not re.fullmatch(VERSION, version):
            parser.exit(1, f"{manifest} needs a MAJOR.MINOR.PATCH version, got {version!r}\n")
        versions[manifest] = version

    if len(set(versions.values())) != 1:
        parser.exit(1, f"Plugin versions differ: {versions}\n")
    current = versions[MANIFESTS[0]]
    if args.apply_tag is None:
        print(f"v{current}")
        return
    match = re.fullmatch(rf"v({VERSION})", args.apply_tag)
    if not match:
        parser.exit(1, f"Expected a stable tag like v0.3.1, got {args.apply_tag!r}\n")
    target = match.group(1)
    if tuple(map(int, target.split("."))) < tuple(map(int, current.split("."))):
        parser.exit(1, f"Release {target} is older than marketplace version {current}\n")

    for manifest, source in contents.items():
        data = json.loads(source)
        data["version"] = target
        # Keep each manifest's existing JSON formatting.
        updated = re.sub(r'("version"\s*:\s*)"' + re.escape(current) + '"',
                         lambda m: m[1] + json.dumps(target), source, count=1)
        if json.loads(updated) != data:
            parser.exit(1, f"Could not update version in {manifest}\n")
        (ROOT / manifest).write_text(updated)
    print(f"v{target}")


if __name__ == "__main__":
    main()
