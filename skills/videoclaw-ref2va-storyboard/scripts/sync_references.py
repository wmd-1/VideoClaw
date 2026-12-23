#!/usr/bin/env python3
"""从后端知识资产同步 H3 references 与任务提示词模板到 Skill，并按 VERSION sha256 校验。

用法：
  python3 sync_references.py                 # 拷贝并校验（源目录默认同仓库 backend）
  python3 sync_references.py --check         # 只校验本地 references 与模板，不写文件
  python3 sync_references.py --source DIR    # 指定后端 references 目录
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import sys

SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = SKILL_DIR.parents[1]
DEFAULT_SOURCE = (
    REPO_ROOT / "video-claw" / "video-claw" / "backend" / "prompts" / "prompt_rewrite" / "references"
)
BACKEND_PROMPT_TEMPLATE = (
    REPO_ROOT / "video-claw" / "video-claw" / "backend" / "prompts" / "openharness" / "storyboard_task_zh.txt"
)
SKILL_TEMPLATE_NAME = "task_prompt_zh.md"
TARGET_FILES = ("base-en.txt", "ref-en.txt")


def parse_version_manifest(text: str) -> dict[str, str]:
    manifest: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        name, digest = line.split(":", 1)
        manifest[name.strip()] = digest.strip()
    return manifest


def sha256_of(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_dir(ref_dir: pathlib.Path, version_text: str | None = None) -> list[str]:
    errors: list[str] = []
    version_path = ref_dir / "VERSION"
    text = version_text if version_text is not None else (
        version_path.read_text(encoding="utf-8") if version_path.exists() else ""
    )
    if not text:
        return ["缺少 VERSION 清单"]
    manifest = parse_version_manifest(text)
    for name in TARGET_FILES:
        expected = manifest.get(name, "")
        target = ref_dir / name
        if not expected or len(expected) != 64:
            errors.append(f"VERSION 缺少 {name} 的有效 sha256")
            continue
        if not target.exists():
            errors.append(f"缺少文件 {name}")
            continue
        actual = sha256_of(target)
        print(f"{name}: sha256={actual} expected={expected}")
        if actual != expected:
            errors.append(f"{name} sha256 不匹配: {actual} != {expected}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="后端 references 源目录")
    parser.add_argument("--check", action="store_true", help="只校验本地文件，不拷贝")
    args = parser.parse_args()

    source = pathlib.Path(args.source)
    target = SKILL_DIR / "references"
    if not args.check:
        if not source.is_dir() or not BACKEND_PROMPT_TEMPLATE.exists():
            print("源目录或后端任务提示词模板不存在", file=sys.stderr)
            return 2
        version_text = (source / "VERSION").read_text(encoding="utf-8")
        source_errors = verify_dir(source, version_text)
        if source_errors:
            for err in source_errors:
                print(f"源校验失败: {err}", file=sys.stderr)
            return 1
        target.mkdir(parents=True, exist_ok=True)
        for name in TARGET_FILES:
            shutil.copyfile(source / name, target / name)
        shutil.copyfile(source / "VERSION", target / "VERSION")
        shutil.copyfile(BACKEND_PROMPT_TEMPLATE, SKILL_DIR / SKILL_TEMPLATE_NAME)
        print(f"已同步到 {target} 与 {SKILL_TEMPLATE_NAME}")
    errors = verify_dir(target)
    if BACKEND_PROMPT_TEMPLATE.read_bytes() != (SKILL_DIR / SKILL_TEMPLATE_NAME).read_bytes():
        errors.append("Skill task_prompt_zh.md 与后端 storyboard_task_zh.txt 不一致")
    if errors:
        for err in errors:
            print(f"校验失败: {err}", file=sys.stderr)
        return 1
    print("OK: references sha256 与 VERSION 一致，任务模板与后端同源")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
