"""第 108 轮（H10）：内部文档私有交付包必须「数得上、对得齐、拒绝密钥」。

## 决策

`docs/` 不随仓库发布，交付走**方案 B**：`logs/handover/handover.zip` +
`manifest.json`（两者都在 `.gitignore` 覆盖的 `logs/` 下，永不入库）。
验收口径是「解压后的文件数与哈希逐条等于清单」，不是「看起来打进去了」。

## 守卫

1. 打包时排除 `.env` / `*.key` / `*.pem`，且含密钥的文档**拒绝打包**；
2. `--verify` **真正解压**再逐文件核对（改一个字节、塞一个额外文件都要报）；
3. 清单的 `file_count` 必须等于条目数（自相矛盾的清单不可采信）；
4. README 里写着方案 B 与验收命令 —— 决策不能只活在聊天记录里。
"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_handover.py"
README = ROOT / "README.md"


def _load():
    spec = importlib.util.spec_from_file_location("build_handover", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fixture(tmp_path: Path):
    root = tmp_path / "repo"
    docs = root / "docs"
    (docs / "sub").mkdir(parents=True)
    (docs / "a.md").write_text("hello\n", encoding="utf-8")
    (docs / "sub" / "b.md").write_text("world\n", encoding="utf-8")
    (docs / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (docs / "server.pem").write_text("-----BEGIN " + "PRIVATE KEY-----\n", encoding="utf-8")
    return root, tmp_path / "out" / "handover.zip", tmp_path / "out" / "manifest.json"


class TestPackingRespectsTheBoundary:
    def test_env_and_keys_are_excluded_and_manifest_matches(self, tmp_path):
        mod = _load()
        root, zip_path, manifest_path = _fixture(tmp_path)
        manifest = mod.build(root, zip_path, manifest_path)
        assert manifest["file_count"] == 2
        names = zipfile.ZipFile(zip_path).namelist()
        assert sorted(names) == ["docs/a.md", "docs/sub/b.md"]
        assert mod.verify(zip_path, manifest_path) == []

    def test_document_with_a_token_is_refused(self, tmp_path):
        mod = _load()
        root, zip_path, manifest_path = _fixture(tmp_path)
        token = "sk-" + "A1b2C3d4E5f6G7h8I9j0"
        (root / "docs" / "leak.md").write_text("key=" + token + "\n", encoding="utf-8")
        try:
            mod.build(root, zip_path, manifest_path)
        except mod.HandoverError as exc:
            assert "leak.md" in str(exc)
            assert token not in str(exc), "拒绝信息里不许出现密钥原文"
        else:
            raise AssertionError("含密钥的文档没有被拒绝打包")


class TestVerificationHasTeeth:
    def test_tampered_hash_is_caught(self, tmp_path):
        mod = _load()
        root, zip_path, manifest_path = _fixture(tmp_path)
        mod.build(root, zip_path, manifest_path)
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        data["files"][0]["sha256"] = "0" * 64
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps(data), encoding="utf-8")
        problems = mod.verify(zip_path, bad)
        assert any("sha256" in p for p in problems), problems

    def test_extra_file_in_the_zip_is_caught(self, tmp_path):
        mod = _load()
        root, zip_path, manifest_path = _fixture(tmp_path)
        mod.build(root, zip_path, manifest_path)
        with zipfile.ZipFile(zip_path, "a") as zf:
            zf.writestr("docs/sneaky.md", "not in manifest")
        problems = mod.verify(zip_path, manifest_path)
        assert any("清单外" in p for p in problems), problems

    def test_count_mismatch_is_caught(self, tmp_path):
        mod = _load()
        root, zip_path, manifest_path = _fixture(tmp_path)
        mod.build(root, zip_path, manifest_path)
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        data["file_count"] = 99
        manifest_path.write_text(json.dumps(data), encoding="utf-8")
        problems = mod.verify(zip_path, manifest_path)
        assert any("file_count" in p for p in problems), problems

    def test_missing_archive_is_reported_not_silently_passed(self, tmp_path):
        mod = _load()
        problems = mod.verify(tmp_path / "nope.zip", tmp_path / "nope.json")
        assert problems, "不存在的交付包必须报出来"


class TestTheDecisionIsWrittenDown:
    def test_self_check_passes(self):
        assert _load().self_check() == []

    def test_readme_documents_private_archive(self):
        text = README.read_text(encoding="utf-8")
        assert "私有" in text and "handover.zip" in text, "README 没有写清「内部文档走私有归档」这个决策"
        assert "build_handover.py --verify" in text, "README 没有写验收命令 —— 接手的人不知道文件数怎么核对"
