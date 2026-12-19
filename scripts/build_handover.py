#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""build_handover.py —— 把**不随仓库分发**的内部文档打成可校验的私有交付包（第 108 轮，H10）。

## 决策：方案 B（私有归档），不选「随仓库发布文档」

`docs/`、`.iteration-refinement/` 等目录按 `.gitignore` 不进仓库，理由有三条：

1. 文档里含本机路径、内部拓扑、历史安全细节 —— 随仓库发布要先做一轮脱敏，
   而脱敏是**一次性手工动作**，下次更新又会漏；
2. 文档的读者是接手的人，不是 `clone` 下来的陌生人；它需要的是**完整**，
   而公开仓库需要的是**最小**，两个目标相反；
3. 方案 A 的验收（「新环境 clone 后能读到交接文档」）与「不公开内部细节」
   直接冲突 —— 只能二选一。

所以选 B：`logs/handover/handover.zip` + `manifest.json`（都在 `.gitignore`
覆盖的 `logs/` 下，**永不入库**）。验收口径是「解压后的文件数与哈希逐条等于
清单」，而不是「看起来打进去了」。

## 安全边界

* 打包前用 `check_secret_scan.scan_text()`（第 93 轮的同一套规则）逐文件扫描；
  命中就**拒绝打包**（报告只列路径，不打印密钥）；
* `.env`、`*.key`、`*.pem`、`id_rsa*` 一律排除 —— 备份与密钥不进交付包；
* manifest 记录每个文件的 sha256 与字节数；`--verify` 会**真正解压到临时目录**
  再逐文件核对，不是只读 zip 目录。

用法：
    python scripts/build_handover.py                 # 打包 docs/ → logs/handover/
    python scripts/build_handover.py --verify        # 解压并逐文件核对 manifest
    python scripts/build_handover.py --self-check    # 合成场景证明牙口
退出码：0 通过 / 1 校验失败 / 2 自检失败 / 3 没量（源目录不存在）/ 4 写不进去。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.check_secret_scan import scan_text  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("docs",)
OUT_DIR = ROOT / "logs" / "handover"
ZIP_PATH = OUT_DIR / "handover.zip"
MANIFEST_PATH = OUT_DIR / "manifest.json"

#: 永不进交付包的文件名/后缀（密钥与本地配置）。
EXCLUDED_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519"}
EXCLUDED_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".db", ".sqlite"}


class HandoverError(Exception):
    """打包被安全边界拒绝（不是 I/O 失败）。"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_excluded(path: Path) -> bool:
    name = path.name.lower()
    if name in EXCLUDED_NAMES or name.startswith("id_rsa") or name.startswith("id_ed25519"):
        return True
    return path.suffix.lower() in EXCLUDED_SUFFIXES


def iter_sources(root: Path, source_dirs: tuple[str, ...] = SOURCE_DIRS) -> list[Path]:
    """收集要打包的文件（递归、排序、排除密钥/本地库）。"""
    out: list[Path] = []
    for rel in source_dirs:
        base = root / rel
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and not is_excluded(path):
                out.append(path)
    return out


def _scan(path: Path, data: bytes) -> list[tuple[str, str]]:
    """对可解码的正文跑密钥规则；二进制跳过（它不是文本泄露面）。"""
    if b"\0" in data[:8000]:
        return []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return []
    return scan_text(text)


def build(
    root: Path,
    zip_path: Path,
    manifest_path: Path,
    source_dirs: tuple[str, ...] = SOURCE_DIRS,
) -> dict:
    """打包并写 manifest；返回 manifest 字典。命中密钥时抛 `HandoverError`。"""
    files = iter_sources(root, source_dirs)
    if not files:
        raise FileNotFoundError(f"源目录里没有任何文件：{source_dirs}")

    entries: list[dict] = []
    rejected: list[str] = []
    payloads: list[tuple[str, bytes]] = []
    for path in files:
        data = path.read_bytes()
        if _scan(path, data):
            rejected.append(str(path.relative_to(root)).replace("\\", "/"))
            continue
        arcname = str(path.relative_to(root)).replace("\\", "/")
        payloads.append((arcname, data))
        entries.append({"path": arcname, "size": len(data), "sha256": _sha256(data)})
    if rejected:
        # 只列路径 —— 报告本身不许成为泄露面
        raise HandoverError("以下文件命中密钥规则，拒绝打包：" + "、".join(rejected))

    entries.sort(key=lambda e: e["path"])
    manifest = {
        "format": "aihub-handover-v1",
        "source_dirs": list(source_dirs),
        "file_count": len(entries),
        "files": entries,
    }
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in payloads:
            # 固定时间戳：同样的输入得到同样的 zip（便于比对，不泄露打包时间）
            info = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def verify(zip_path: Path, manifest_path: Path) -> list[str]:
    """**真正解压**到临时目录，逐文件核对 manifest。返回问题列表（空=通过）。"""
    problems: list[str] = []
    if not zip_path.is_file():
        return [f"交付包不存在：{zip_path}"]
    if not manifest_path.is_file():
        return [f"清单不存在：{manifest_path}"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"清单读不出：{exc}"]
    declared = {e["path"]: e for e in manifest.get("files", [])}
    if manifest.get("file_count") != len(declared):
        problems.append(f"清单自相矛盾：file_count={manifest.get('file_count')}，" f"实际条目 {len(declared)}")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            extra = names - set(declared)
            missing = set(declared) - names
            if extra:
                problems.append(f"包里有清单外的文件：{sorted(extra)[:5]}")
            if missing:
                problems.append(f"清单里的文件在包里缺失：{sorted(missing)[:5]}")
            with tempfile.TemporaryDirectory(prefix="handover-verify-") as tmp:
                zf.extractall(tmp)
                for arcname, entry in declared.items():
                    target = Path(tmp) / arcname
                    if not target.is_file():
                        continue  # 已在 missing 里报过
                    data = target.read_bytes()
                    if len(data) != entry.get("size"):
                        problems.append(f"{arcname}：字节数 {len(data)} ≠ 清单 {entry.get('size')}")
                    if _sha256(data) != entry.get("sha256"):
                        problems.append(f"{arcname}：sha256 与清单不符")
                    if is_excluded(target):
                        problems.append(f"{arcname}：密钥/本地库文件混进了交付包")
    except zipfile.BadZipFile as exc:
        return [f"交付包不是合法 zip：{exc}"]
    return problems


def self_check() -> list[str]:
    """合成场景：敏感（有密钥必须拒）、特异性（正常包必须过）、
    非空性（文件数必须对上）、篡改（改一个字节必须被抓）。"""
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix="handover-selfcheck-") as tmp:
        root = Path(tmp) / "repo"
        docs = root / "docs"
        docs.mkdir(parents=True)
        (docs / "a.md").write_text("hello\n", encoding="utf-8")
        (docs / "sub").mkdir()
        (docs / "sub" / "b.md").write_text("world\n", encoding="utf-8")
        (docs / ".env").write_text("SECRET=1\n", encoding="utf-8")
        out = Path(tmp) / "out"
        zip_path, manifest_path = out / "handover.zip", out / "manifest.json"

        manifest = build(root, zip_path, manifest_path)
        if manifest["file_count"] != 2:
            problems.append(f"非空性失败：应打包 2 个文件，实得 {manifest['file_count']}")
        if verify(zip_path, manifest_path):
            problems.append("特异性失败：正常交付包校验不通过")
        if any(".env" in n for n in zipfile.ZipFile(zip_path).namelist()):
            problems.append("排除失败：.env 混进了交付包")

        # 篡改：改清单里的哈希，校验必须报出来
        tampered = json.loads(manifest_path.read_text(encoding="utf-8"))
        tampered["files"][0]["sha256"] = "0" * 64
        tampered_path = Path(tmp) / "tampered.json"
        tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
        if not verify(zip_path, tampered_path):
            problems.append("敏感性失败：篡改哈希没有被抓出来")

        # 密钥：合成一个令牌，构建必须拒绝
        token = "sk-" + "A1b2C3d4E5f6G7h8I9j0"
        (docs / "leak.md").write_text("key=" + token + "\n", encoding="utf-8")
        try:
            build(root, zip_path, manifest_path)
        except HandoverError:
            pass
        else:
            problems.append("敏感性失败：含密钥的文档没有被拒绝打包")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="内部文档私有交付包")
    parser.add_argument("--verify", action="store_true", help="解压并核对 manifest")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--source", action="append", default=None, help="源目录（可多次；默认 docs）")
    args = parser.parse_args(argv)

    if args.self_check:
        problems = self_check()
        if problems:
            print("自检失败（这次的数字不可采信）：")
            for p in problems:
                print(f"  · {p}")
            return 2
        print("自检 通过（敏感/特异/非空/篡改/密钥拒绝 五侧都成立）")
        return 0

    if args.verify:
        problems = verify(ZIP_PATH, MANIFEST_PATH)
        if problems:
            print("交付包校验失败：")
            for p in problems:
                print(f"  **失败** {p}")
            return 1
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        print(f"交付包校验 通过：{manifest['file_count']} 个文件逐条对上清单")
        return 0

    sources = tuple(args.source) if args.source else SOURCE_DIRS
    if not any((ROOT / s).is_dir() for s in sources):
        print(f"**没量成**：源目录都不存在 {sources}（docs 按设计不进仓库）")
        print("  这份交付包只能在持有本地文档的机器上构建。")
        return 3
    try:
        manifest = build(ROOT, ZIP_PATH, MANIFEST_PATH, sources)
    except HandoverError as exc:
        print(f"**失败** {exc}")
        return 1
    except OSError as exc:
        print(f"**失败** 写不进交付包：{exc}")
        return 4
    problems = verify(ZIP_PATH, MANIFEST_PATH)
    if problems:
        print("构建后自校验失败：")
        for p in problems:
            print(f"  **失败** {p}")
        return 1
    print(f"交付包已生成：{ZIP_PATH}")
    print(f"清单：{MANIFEST_PATH}（{manifest['file_count']} 个文件）")
    print("验收：`python scripts/build_handover.py --verify` 逐文件解压核对")
    return 0


if __name__ == "__main__":
    sys.exit(main())
