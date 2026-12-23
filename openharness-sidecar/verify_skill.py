#!/usr/bin/env python3
"""校验 Sidecar 镜像内 Skill 文件、references sha256 与 VERSION 一致（构建期与运行期均可执行）。"""
from __future__ import annotations

import hashlib
import os
import pathlib
import sys

DEFAULT_SKILL_DIR = "/root/.openharness/skills/videoclaw-ref2va-storyboard"
REQUIRED_FILES = ("SKILL.md", "references/ref-en.txt", "references/base-en.txt", "references/VERSION")


def sha256_of(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_skill(skill_dir: str | pathlib.Path) -> tuple[bool, list[str], str]:
    root = pathlib.Path(skill_dir)
    errors: list[str] = []
    for rel in REQUIRED_FILES:
        if not (root / rel).is_file():
            errors.append(f"缺少文件 {rel}")
    version_hash = ""
    version_file = root / "references" / "VERSION"
    if version_file.is_file():
        manifest = {}
        for line in version_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            manifest[k.strip()] = v.strip()
        version_hash = sha256_of(version_file)[:16]
        for name in ("base-en.txt", "ref-en.txt"):
            target = root / "references" / name
            expected = manifest.get(name, "")
            if not target.is_file() or not expected:
                continue
            actual = sha256_of(target)
            print(f"{name}: sha256={actual} expected={expected}", flush=True)
            if actual != expected:
                errors.append(f"{name} sha256 与 VERSION 不一致")
    return (not errors), errors, version_hash


if __name__ == "__main__":
    ok, errs, vhash = verify_skill(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("OH_SKILL_DIR", DEFAULT_SKILL_DIR))
    if errs:
        for e in errs:
            print(f"FAIL: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"OK: skill files present, sha256 matches VERSION (version={vhash})")
