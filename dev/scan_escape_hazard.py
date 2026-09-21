r"""扫描项目内非 raw 字符串中的 Windows 路径转义隐患（\u/\U/\N/\x 后接非法十六进制）。

只读扫描，不改代码。仅检查能被 tokenize 解析的 .py 文件（跳过语法错误的文件本身）。
"""
from __future__ import annotations

import io
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".venv", "build", "dist", "__pycache__", ".git", "node_modules"}

BAD_PREFIXES = ("\\u", "\\U", "\\N", "\\x")


def scan_file(path: Path) -> list[str]:
    """返回该文件的可疑行描述列表。"""
    findings: list[str] = []
    try:
        src = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return findings

    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        # 已存在语法错误的文件跳过（本扫描不负责语法检查）
        return findings

    for tok in tokens:
        if tok.type == tokenize.STRING:
            raw_prefix = tok.string[:3].lower()
            if "r" in raw_prefix:  # raw 字符串不受转义影响
                continue
            body = tok.string
            for bad in BAD_PREFIXES:
                start = 0
                while True:
                    idx = body.find(bad, start)
                    if idx == -1:
                        break
                    start = idx + 1
                    # 双反斜杠（\\u）是合法转义（字面 \u），跳过
                    if idx > 0 and body[idx - 1] == "\\" \
                            and (idx < 2 or body[idx - 2] != "\\"):
                        continue
                    tail = body[idx + 2: idx + 8]
                    valid = all(c in "0123456789abcdefABCDEF" for c in tail[:4]) \
                        if bad != "\\N" else tail.startswith("{")
                    if not valid:
                        findings.append(
                            f"  行 {tok.start[0]}: 非 raw 字符串含 {bad} 且非合法转义"
                            f" -> {tok.string[:60]!r}"
                        )
                        break
            if findings and findings[-1].startswith(f"  行 {tok.start[0]}:"):
                continue
    return findings


def main() -> int:
    total = 0
    for path in sorted(ROOT.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        findings = scan_file(path)
        if findings:
            total += len(findings)
            print(f"[{path.relative_to(ROOT)}]")
            for line in findings:
                print(line)
    if total == 0:
        print("扫描完成：未发现非 raw 字符串转义隐患。")
    else:
        print(f"\n扫描完成：发现 {total} 处可疑。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
