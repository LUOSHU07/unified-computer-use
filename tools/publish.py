"""把开发目录发布到公开仓库目录：过滤临时产物 + 应用脱敏规则。

背景：开发目录是工作区，含大量中间产物与本地环境细节（账号目录、内网地址、
本地绝对路径）。公开仓库不能带这些。手工同步两次都会漏掉或回退，所以固化成流程。

用法：
    python tools/publish.py                 # 预演，只报告将要做什么
    python tools/publish.py --apply         # 实际同步
    python tools/publish.py --apply --check # 同步后再扫一遍残留

脱敏规则放在 tools/redact-rules.local.txt，不进仓库（含真实环境值）。
格式每行一条：`查找 => 替换`，按出现顺序应用。

退出码：0 正常；1 有未脱敏残留（配合 --check）；2 环境错误。
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

DEV = Path(__file__).resolve().parent.parent
PUB = DEV.parent / (DEV.name + "-github")
RULES_FILE = DEV / "tools" / "redact-rules.local.txt"

# 不进入发布目录的内容：缓存、临时基准工作区、运行产物。
# 注意：tools/ 本身要发布（publish.py 是发布流程的一部分），
# 只有 redact-rules.local.txt 通过下面的 EXCLUDE_FILE_PATTERNS 排除。
EXCLUDE_DIRS = {
    "__pycache__", ".pytest_cache", ".git", ".stress-work", ".work-bsk",
    ".bench", ".venv", "node_modules",
}
EXCLUDE_FILE_PATTERNS = [
    re.compile(p) for p in (
        r"\.pyc$", r"\.log$", r"-screenshot-\d+\.png$", r"^daemon-.*\.log$",
        r"redact-rules\.local\.txt$",
    )
]
TEXT_SUFFIX = {".md", ".py", ".json", ".txt", ".ps1", ".yaml", ".yml", ".toml", ".cfg", ".ini"}
# 代码里的本地路径不能简单换成占位符——那会让脚本无法运行。
# 这类文件只报告，由人改成相对路径或环境变量后再发布。
CODE_SUFFIX = {".py", ".ps1"}


def load_rules() -> list[tuple[str, str]]:
    if not RULES_FILE.exists():
        print(f"缺少脱敏规则文件: {RULES_FILE}")
        print("每行一条：`查找 => 替换`。该文件不进仓库。")
        sys.exit(2)
    rules: list[tuple[str, str]] = []
    for line in RULES_FILE.read_text(encoding="utf-8").splitlines():
        line = line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "=>" not in line:
            continue
        find, repl = line.split("=>", 1)
        rules.append((find.strip(), repl.strip()))
    return rules


def excluded(rel: Path) -> bool:
    # 精确目录名 + 所有 .ucu- 前缀目录（各测试脚本的 workdir、fast_shot 的
    # Playwright 临时目录）。这些是运行产物，一旦含文件就会被误收集进发布仓库。
    if any(part in EXCLUDE_DIRS or part.startswith(".ucu") for part in rel.parts):
        return True
    return any(p.search(rel.name) for p in EXCLUDE_FILE_PATTERNS)


def redact(text: str, rules: list[tuple[str, str]]) -> tuple[str, int]:
    hits = 0
    out = text
    for find, repl in rules:
        if find and find in out:
            hits += out.count(find)
            out = out.replace(find, repl)
    return out, hits


def collect() -> list[Path]:
    files = []
    for f in DEV.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(DEV)
        if excluded(rel):
            continue
        files.append(f)
    return files


def _scan_residual(dest: Path, rules: list[tuple[str, str]]) -> int:
    """扫描 dest 目录里是否还有规则里 find 字符串的残留。返回命中数。"""
    findings = 0
    for find, _ in rules:
        if not find:
            continue
        for f in dest.rglob("*"):
            if not f.is_file() or excluded(f.relative_to(dest)):
                continue
            if f.suffix.lower() not in TEXT_SUFFIX:
                continue
            try:
                if find in f.read_text(encoding="utf-8", errors="replace"):
                    print(f"  残留「{find}」: {f.relative_to(dest)}")
                    findings += 1
            except OSError:
                continue
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="发布到公开仓库目录并脱敏")
    ap.add_argument("--apply", action="store_true", help="实际写入（默认只预演）")
    ap.add_argument("--check", action="store_true", help="同步后扫描残留")
    ap.add_argument("--dest", default=str(PUB), help="目标目录")
    args = ap.parse_args()

    dest = Path(args.dest)
    if not dest.exists():
        print(f"目标目录不存在: {dest}")
        return 2

    rules = load_rules()
    files = collect()
    print(f"源: {DEV}")
    print(f"目标: {dest}")
    print(f"待同步 {len(files)} 个文件，脱敏规则 {len(rules)} 条\n")

    changed = added = redacted_files = 0
    total_hits = 0
    manual: list[tuple[str, int]] = []
    for f in files:
        rel = f.relative_to(DEV)
        target = dest / rel
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            # 二进制等无法按文本处理的，直接复制
            if args.apply:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, target)
            continue

        new_text, hits = redact(text, rules)
        if hits and f.suffix.lower() in CODE_SUFFIX:
            # 代码文件：不自动写。占位符会破坏可运行性。
            old = target.read_text(encoding="utf-8") if target.exists() else None
            if old != new_text:
                manual.append((str(rel), hits))
            continue
        if hits:
            redacted_files += 1
            total_hits += hits
            print(f"  脱敏 {rel}  ({hits} 处)")

        old = target.read_text(encoding="utf-8") if target.exists() else None
        if old == new_text:
            continue
        if old is None:
            added += 1
            print(f"  新增 {rel}")
        else:
            changed += 1
            print(f"  更新 {rel}")
        if args.apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_text, encoding="utf-8")

    print(f"\n汇总：新增 {added}，更新 {changed}，脱敏 {redacted_files} 个文件共 {total_hits} 处")
    if manual:
        print(f"\n需手工处理（代码含本地路径，未自动覆盖）: {len(manual)}")
        for name, hits in manual:
            print(f"  {name}  ({hits} 处)")
        print("  改为相对路径或环境变量后重跑，或用 --skip-manual 忽略")

    if args.check:
        print("\n=== 残留扫描 ===")
        findings = _scan_residual(dest, rules)
        if findings:
            print(f"  共 {findings} 处残留，不应提交")
            return 1
        print("  无残留")

    if not args.apply:
        print("（预演模式，未写入；加 --apply 执行）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
