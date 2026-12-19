"""文档↔代码配置契约守卫（第 72 轮）。

起因是一个**后果最严重**的缺陷：两份部署指南都写「必须配置
`JWT_SECRET_KEY=…`」，而代码里这个名字**零命中** —— 它只认
`AF_JWT_SECRET`。照文档配置的人，密钥不会被读到，系统静默回落到
**进程内随机生成**的密钥：每次重启所有登录失效；多副本部署时
各副本互相不认对方的 token（表现为随机 401）。

为什么前 71 轮没抓到：已有的 11 把横向尺子全在查
「代码↔代码」「代码↔接口」「界面↔接口」，**没有一把查「文档↔代码」**。
**没有尺子的维度，就是不会被发现的维度。**

本组守卫钉三件事：
1. 文档声称的配置名，代码里必须能找到消费点；
2. **密钥类名字只能有一个来源**（不许再出现 `JWT_SECRET_KEY`）；
3. 判据本身要精确 —— 两类**合法写法**不许被误伤（见下）。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "check_doc_env_contract.py"
sys.path.insert(0, str(ROOT))

from scripts import check_doc_env_contract as DEC  # noqa: E402

#: 这些文档按 H10 不随仓库分发；CI 里只有 .env.example。
#: 「没读到」不能当成「通过」，也不能当成「失败」——如实跳过。
_DOC_SOURCES = [ROOT / rel for rel in DEC.CLAIM_SOURCES if rel.startswith("docs/")]
needs_docs = pytest.mark.skipif(
    not all(p.exists() for p in _DOC_SOURCES),
    reason="docs/ 未随仓库分发（H10），无法检查文档↔代码契约",
)


def _read_doc(rel: str) -> str:
    """读内部文档；仓库分发版里没有 docs/ 时跳过，而不是报错。"""
    path = ROOT / rel
    if not path.exists():
        pytest.skip(f"{rel} 未随仓库分发（H10）")
    return path.read_text(encoding="utf-8")


def _run() -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


@needs_docs
class TestTheRulerPasses:
    def test_ruler_is_green(self):
        rc, out = _run()
        assert rc == 0, f"配置契约尺子未通过（rc={rc}）：\n{out[-800:]}"

    def test_it_measures_enough(self):
        """非空性：两侧都要量到足够多的名字，否则「全过」不可采信。"""
        claimed = DEC.claimed_names()
        known = DEC.code_known_names()
        assert len(claimed) >= DEC.MIN_CLAIMED, f"只声称了 {len(claimed)} 个名字"
        assert len(known) >= DEC.MIN_KNOWN, f"只从代码里读到 {len(known)} 个名字"


class TestTheRulerHasTeeth:
    """判据必须能抓出真缺陷（敏感性）且不误伤合法写法（特异性）。"""

    def test_catches_a_name_no_code_reads(self):
        broken, _ = DEC.classify({"JWT_SECRET_KEY": ["假文档.md"]}, {"AF_JWT_SECRET": ["x"]})
        assert any(
            n == "JWT_SECRET_KEY" for n, _ in broken
        ), "原始缺陷（文档写 JWT_SECRET_KEY）没有被抓出来 —— 尺子没牙"

    def test_does_not_flag_a_real_name(self):
        broken, _ = DEC.classify({"AF_JWT_SECRET": ["假文档.md"]}, {"AF_JWT_SECRET"})
        assert not broken, f"真实存在的名字被误报：{broken}"

    def test_does_not_flag_dynamically_read_names(self):
        """**动态拼接读取**的名字不许误报。

        `app/core/provider_settings.py` 用 `os.getenv(f"{prefix}_MULTIMODAL_URL")`
        读取，字面量永远不出现。第一版按「字面量」判，把
        `COMPANY_MULTIMODAL_URL` 等 6 个合法名字全判成了缺陷。
        """
        suffixes, prefixes = DEC.dynamic_read_suffixes()
        assert suffixes, "没有识别出任何动态拼接后缀（f-string 被 tokenize 拆碎了？）"
        assert "COMPANY" in prefixes and "PUBLIC" in prefixes
        fake = {"COMPANY_MULTIMODAL_URL": ["假文档.md"], "PUBLIC_EMBED_KEY": ["假文档.md"]}
        broken, _ = DEC.classify(fake, set())
        assert not broken, f"动态读取的名字被误报：{broken}"

    @needs_docs
    def test_does_not_flag_documented_shell_variables(self):
        """文档里**被 `$NAME` 引用**的是脚本局部变量，不是配置项。

        `docs/企业级部署指南.md` 的备份步骤里有
        `BACKUP_DIR="backups/…"` 然后 `mkdir -p $BACKUP_DIR` ——
        第一版把它当成「配了不生效的配置名」报了出来。
        """
        src = _read_doc("docs/企业级部署指南.md")
        assert "$BACKUP_DIR" in src, "样例失效了：文档里没有 $BACKUP_DIR"
        claimed = DEC.claimed_names()
        assert "BACKUP_DIR" not in claimed, "脚本局部变量被当成了配置项"

    def test_key_secret_has_exactly_one_name(self):
        """密钥类名字只有一个来源（第 72 轮的核心判据）。

        第 124 轮多副本新增的 `AF_JWT_SECRET_FILE` 放的是**文件路径**、不是密钥值，
        所以判据从「只许一个名字」细化成两条：装密钥值的名字**有且只有一个**，
        路径项只能是「那个名字 + `_FILE`」——`JWT_SECRET_PATH`、
        `AF_SHARED_SECRET` 这类第三种写法照样判负（配错名字 = 静默回落到随机密钥）。
        """
        claimed = DEC.claimed_names()
        jwt_names = sorted(n for n in claimed if "JWT" in n or "SECRET" in n)
        secret = [n for n in jwt_names if not n.endswith("_FILE")]
        assert secret == ["AF_JWT_SECRET"], f"密钥类名字不唯一：{secret}（配错名字 → 静默回落到随机密钥）"
        files = [n for n in jwt_names if n.endswith("_FILE")]
        assert files == ["AF_JWT_SECRET_FILE"], f"密钥文件路径项必须叫 <唯一密钥名>_FILE，实得 {files}"


@needs_docs
class TestDeploymentDocsWarnAboutAuth:
    """鉴权默认关闭，部署文档必须写明 —— 否则「按文档部署」= 不设防。"""

    def test_auth_switch_is_documented(self):
        claimed = DEC.claimed_names()
        assert "AF_AUTH_ENABLED" in claimed, "部署文档没有写明鉴权开关"
        # 光「声称了」不够：正文里写一个代码根本不认的名字（例如把
        # AF_AUTH_ENABLED=true 改成 AF_AUTH_ON=true）同样是「配了不生效」。
        # 文档声称的每个名字都必须能在代码里找到消费点。
        broken, _ = DEC.classify(claimed, DEC.code_known_names())
        assert not broken, f"部署文档声称了代码不识别的配置名：{broken}"

    def test_deploy_guide_has_an_auth_section(self):
        src = _read_doc("docs/生产环境部署指南.md")
        assert "AF_AUTH_ENABLED" in src, "生产部署指南没有提鉴权开关"
        assert "鉴权" in src, "生产部署指南没有鉴权章节"

    def test_deploy_guide_claims_only_real_names(self):
        """**逐份文档**查「声称的名字代码认不认」，不是全局查一份总账。

        第 113 轮变异检验暴露了 `test_auth_switch_is_documented` 的弱点：
        它只看「所有材料合起来有没有这个名字」，所以正文里把
        `AF_AUTH_ENABLED=true` 写成 `AF_AUTH_ON=true` 它照样绿 ——
        而**照着这一份部署的人**配的是那个代码不认的名字。
        用户读的是单篇文档，尺子就得按单篇判。
        """
        rel = "docs/生产环境部署指南.md"
        claimed = DEC.claimed_names()
        guide_only = {name: files for name, files in claimed.items() if rel in files}
        assert guide_only, f"{rel} 一个配置名都没声称，这份守卫等于没跑"
        broken, _ = DEC.classify(guide_only, DEC.code_known_names())
        assert not broken, f"{rel} 声称了代码不识别的配置名：{broken}"


@needs_docs
class TestTheRulerFloorReconcilesWithMeasurement:
    """第 89 轮：尺子的字面量地板必须**等于现场实测**，不留余量（第 37 轮的规矩）。

    靶子：`MIN_CHECKS` 原先登记 7，而 `main()` 实测记 **9** 条
    （3 条非空性/契约 + 3 条密钥类断言 + `self_check()` 的 3 条）—— 严格档下
    报「下限陈旧(5)」。它藏了整整一轮，是因为**门 C 原先不打开严格档**
    （只有 `verify_ui_all.sh` 打开，而那条通路没跑这把尺子）。
    **没有对账，字面量地板就是「第二处来源」，必然漂移。**
    """

    def test_floor_equals_the_measured_record_count(self):
        rc, out = _run()
        m = re.search(r"量了 (\d+) 条断言", out)
        assert m, f"尺子没有打出「量了 N 条断言」，读不到实测值：\n{out[-600:]}"
        measured = int(m.group(1))
        assert DEC.MIN_CHECKS == measured, f"地板写的是 {DEC.MIN_CHECKS}，实测 {measured} —— 必须逐字相等（不留余量）"


#: 现行文档份数下限（第 113 轮实测：根目录 10 份 + `docs/`（排除 archive 与
#: 迭代记录）33 份 = 43）。挡的是「清单缩水 → 「全绿」其实是「没扫」」。
MIN_OPERATIONAL_DOCS = 43

#: 部署/操作类文档里不允许再出现的旧名字与旧命令。
#: 否定句里允许出现（「不是 config/config.yaml」「不要用 gunicorn」）——
#: 这些句子本身就是在纠正旧文档，不能一刀切。
_STALE_SNIPPETS = {
    "IntelligentAcademicQA": "旧项目名",
    "academic-qa": "旧项目名 / 容器名",
    "/opt/academic": "旧安装路径",
    "data/app.db": "旧数据库文件名",
    "config/config.yaml": "应用不读取的配置副本",
    "gunicorn app.main:app": "项目未安装 gunicorn",
    "pip install gunicorn": "项目未安装 gunicorn",
    "JWT_SECRET_KEY": "旧 JWT 变量名",
}

_NEGATIONS = (
    "不是",
    "不再",
    "不要",
    "不含",
    "不包含",
    "不支持",
    "不会",
    "不使用",
    "不生效",
    "没用",
    "跑不起来",
    "不保证",
    "旧",
    "历史",
    "错误",
    "并非",
    "已废弃",
    "零命中",
    "等于没配",
)


def find_stale_names(text: str) -> list[tuple[str, int, str]]:
    """找出现行文档里**未被否定**的旧名字/旧命令。

    返回 (片段, 行号, 原因)。纯函数，便于单独验证灵敏度与特异性。
    否定判断带上一行上下文：常见写法是「不要照旧文档去」换行后接
    `pip install gunicorn`，一行内看不到否定词。
    """
    hits: list[tuple[str, int, str]] = []
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        context = (lines[idx - 1] if idx else "") + line
        for snippet, why in _STALE_SNIPPETS.items():
            if snippet in line and not any(neg in context for neg in _NEGATIONS):
                hits.append((snippet, idx + 1, why))
    return hits


@needs_docs
class TestCurrentDocsDoNotUseOldNames:
    """用户按文档操作会踩到的旧名字，不能再出现在现行部署文档里。

    2026-10-23 第 113 轮：部署文档里还有旧项目名、`config/config.yaml`、
    `data/app.db`、`gunicorn` 等写法。修正后加这把尺子，防止再从旧文档
    复制回来。

    **清单是扫出来的，不是手写的** —— 手写清单会漏（第一版就漏了
    `MODEL_USAGE_GUIDE.md` 与根目录那几份），而漏掉的文件等于没在守。
    排除两类历史材料：`docs/archive/` 与 `docs/迭代记录-*.md`。
    """

    @staticmethod
    def operational_docs() -> list[str]:
        """现行文档的**相对路径**清单（扫出来的，不是手写的）。

        返回相对路径而不是 `Path`：读文件一律走 `_read_doc(rel)`，
        这样本文件里不会多出「静态判不了目标」的 `read_text` ——
        `check_guard_targets_exist.py` 的「判不了不许涨」上限（第 113 轮
        由 35 重钉为 36，就是这一处）就是靠这个口径保持在**一处**的
        （第 45 轮：「判不了」与「没问题」肉眼同形）。
        """
        root_docs = sorted(p.name for p in ROOT.glob("*.md"))
        doc_dir = sorted(
            f"docs/{p.relative_to(ROOT / 'docs').as_posix()}"
            for p in (ROOT / "docs").rglob("*.md")
            if "archive" not in p.parts and not p.name.startswith("迭代记录")
        )
        return [*root_docs, *doc_dir]

    def test_no_stale_names_in_operational_docs(self):
        problems = []
        rels = self.operational_docs()
        assert (
            len(rels) >= MIN_OPERATIONAL_DOCS
        ), f"只扫到 {len(rels)} 份现行文档，下限 {MIN_OPERATIONAL_DOCS} —— 清单缩水会让「全绿」变成「没扫」"
        for rel in rels:
            for snippet, lineno, why in find_stale_names(_read_doc(rel)):
                problems.append(f"{rel}:{lineno} 出现 {snippet!r}（{why}）")
        assert not problems, "现行文档仍在教用户使用旧名字：\n" + "\n".join(problems)

    def test_the_scan_covers_the_root_docs_and_skips_history(self):
        """范围必须**含**根目录那几份、**不含**历史材料。

        第一版把手写清单当范围，`MODEL_USAGE_GUIDE.md` 里那句
        「读写的是 `config/config.yaml`」就这么过去了。
        """
        rels = self.operational_docs()
        names = {r.rsplit("/", 1)[-1] for r in rels}
        for must in ("MODEL_USAGE_GUIDE.md", "AI模型配置指南.md", "README.md", "CONTRIBUTING.md", "SECURITY.md"):
            assert must in names, f"{must} 不在扫描范围内 —— 清单又在偷偷缩水"
        assert not any("archive" in r for r in rels), "历史归档不该被当成现行文档来判"
        assert not any("迭代记录" in r for r in rels), "迭代记录是历史材料，不许按现行文档判"

    def test_scanner_has_teeth(self):
        text = "JWT_SECRET_KEY=x\npip install gunicorn\ngunicorn app.main:app\n"
        hits = find_stale_names(text)
        assert {s for s, _, _ in hits} == {
            "JWT_SECRET_KEY",
            "pip install gunicorn",
            "gunicorn app.main:app",
        }

    def test_scanner_allows_negated_corrections(self):
        text = (
            "只认 AF_JWT_SECRET，旧文档里的 JWT_SECRET_KEY 不会被读取。\n"
            "仓库根是 config.yaml，不是 config/config.yaml。\n"
            "本仓库不包含 gunicorn，不要用 gunicorn app.main:app。\n"
        )
        assert find_stale_names(text) == []


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
