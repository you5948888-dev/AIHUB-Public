"""第 31 轮：在**真实进程**里验收「同一个语义只有一个来源」。

## 修之前

``database.url`` 这一个语义有**三处声明**，而三个默认值里有两个不一样：

    app/main.py             → data/aihub.db   （**cwd 相对**）
    app/core/database.py    → data/app.db     （**该文件从来不存在**）
    config/config.yaml      → data/aihub.db   （cwd 相对）

后果：从 ``app/`` 目录启动会得到 ``app/data/aihub.db`` —— **第二个空库**，
而 ``make init-db``（在仓库根跑）建出来的默认管理员在里面看不见。
症状是「登录不上」，与真实原因（路径不对）相距很远。

**而且这个缺陷在本仓库是活的**：``.env`` 里写着
``DATABASE_URL=sqlite:///data/aihub.db`` —— 一个**相对**路径。
相对路径按「当前工作目录」解释，于是「数据在哪儿」取决于运维当时
站在哪个目录敲的命令。本轮的解析器会把相对路径锚定到项目根，并留一条 warning。

同族还有两处「声明与事实不符」：
``README.md`` 让用户 ``cp config/config.yaml.example config/config.yaml``
而那个 ``.example`` **不存在**；``validator._check_config()`` 检查的是
``config/config.yaml`` —— **一个应用从来不读的文件**。

## 本脚本验收什么（真子进程 / 真服务，不是读源码）

1. **解析结果与当前工作目录无关**（真子进程，分别在仓库根 / ``app/`` /
   一个临时目录里跑）；
2. **相对 URL（``.env`` 里那种）同样被锚定**，三个 cwd 结果一致，
   且**留了一条 warning**（不静默改写用户配置）；
3. **``scripts/init_db.py`` 传给数据库工厂的 URL，在两个不同 cwd 下完全相同**
   （在子进程里把 ``DatabaseFactory.initialize`` 换成一个记录器，
   于是既能观察真实入参，又不会碰到真实库）；
4. **``config/config.yaml`` 不参与运行时解析**：往它里面注入一个哨兵 URL，
   解析结果里**不许**出现那个哨兵（这是反证，不是「看着像没读」）；
5. **README 的引导步骤真的能跑**：启动命令的模块路径可导入、
   ``config.yaml`` 存在、README 里不再出现拷贝 ``.example`` 的指令；
6. **真服务**：给一个 ``DATABASE_URL`` 起服务，断言那个库文件真的被建出来、
   且启动日志里有应用自己的 INFO（把第 30 轮的日志接线一起验了）。

用法：本脚本自己起服务，不需要先起。
    python scripts/verify_db_sources.py

## 第 41 轮：接入共享尺子（`scripts/_ui_ruler.py`）

**取证**：横向验收里每一把尺子都接了共享尺子，只剩本脚本还在自造判定
（`grep -l "_ui_ruler" scripts/*.py`）。而它的收尾是
``return 0 if ok == len(RESULTS) else 1`` —— **没有下限**：
若哪天子进程跑不起来、`RESULTS` 为空，``0 == 0`` 为真，**报「全绿」**。
这与第 34 轮那 18 把尺子、第 38 轮的列表契约、第 40 轮的字段契约
是**同一个缺陷的第七种形态**：**「尺子瞎了」与「全都通过了」输出完全相同**。

**修法**：判定交给 `Ruler`，并把实测断言数写成下限 `MIN_CHECKS`
（**先量后设**：本轮实测 23，不是静态数出来的 —— 静态 grep 数到 25，
两个方向都错过，见第 34/37 轮）。低于下限即判「没量」（退出码 3），
与「有失败」（1）分开。
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts._ui_ruler import Ruler, child_pythonpath  # noqa: E402

PORT = int(os.environ.get("AF_PORT", "8094"))
BASE = f"http://127.0.0.1:{PORT}"

#: ``.env`` 里那条真实的相对 URL —— 本脚本专门拿它做一组对照。
ENV_RELATIVE_URL = "sqlite:///data/aihub.db"

#: 本脚本的**业务断言数**下限（**第 41 轮现场实测回填**，不是静态数出来的）。
#:
#: 为什么必须有这个数：本轮之前的收尾是 ``return 0 if ok == len(RESULTS) else 1``
#: —— ``RESULTS`` 为空时 ``0 == 0`` 为真，于是**一条断言都没跑也报「全绿」**。
#: 这正是第 34/38/40 轮反复修的那一族缺陷的同一形态：**「尺子瞎了」与
#: 「全都通过了」输出完全相同**。下限锚在这里，低于它即判「没量」（退出码 3）。
#:
#: 取值 = 实测的 `len(RESULTS)`（= 23）。注意 `Ruler` 的 `min_checks`
#: 数的是**记录条数**，实际会传 `MIN_CHECKS + 1`（逐条断言 + 一条下限记录）。
MIN_CHECKS = 23

RESULTS = []


def check(ok, name, detail=""):
    RESULTS.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""), flush=True)


def _env(**extra):
    """子进程环境：仓库根 + **调用方那一份**依赖路径（`child_pythonpath()`）。

    **``DATABASE_URL`` 必须显式置空**（不是删掉）：仓库里的 ``.env``
    也写了 ``DATABASE_URL``，而 ``load_dotenv`` **不会覆盖已存在的**
    环境变量 —— 置空才能既挡住 ``.env``，又让 ``if os.getenv(...)`` 判为假。
    留着它会把「默认路径解析」这件事整个掩盖掉（那就什么都验不到了）。

    **第 81 轮**：这里原先写死 ``ROOT / ".pylibs"``。那是 cp313 二进制，
    只配套托管解释器；在别的解释器上（conda 3.12 / CI）探针会在**导入期**崩
    （``pydantic_core._pydantic_core``），**而这次崩溃会被记成 rc=1「真有毛病」**
    —— 于是尺子量到的是自己的口径，报出来的却像被测对象坏了。改走共享入口。
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = child_pythonpath()
    env["PYTHONIOENCODING"] = "utf-8"
    env["DATABASE_URL"] = ""
    env.update(extra)
    return env


def _run_probe(cwd: Path, code: str, **env_extra) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(cwd),
        env=_env(**env_extra),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"probe failed in {cwd}:\n{proc.stderr}")
    return proc


def _resolve_in(cwd: Path, **env_extra) -> str:
    return _run_probe(cwd, RESOLVE_CODE, **env_extra).stdout.strip()


RESOLVE_CODE = (
    "import sys;"
    "sys.path.insert(0, r'{}');".format(str(ROOT))
    + "from app.core.database import resolve_database_url as r;"
    "print(r())"
)

#: 记录 ``init_db.py`` 真正传给数据库工厂的 URL，然后**不真的连库**。
INIT_DB_PROBE = """
import sys, json
sys.path.insert(0, r"{root}")
from app.core import database as db
from app.core import migrations as migrations_mod

captured = []
class _Recorder:
    @staticmethod
    def initialize(url=None, *a, **kw):
        captured.append(url)
    @staticmethod
    def create_tables(*a, **kw):
        pass
    @staticmethod
    def migrate_index_question_links(*a, **kw):
        pass
    @staticmethod
    def session_scope(*a, **kw):
        raise SystemExit(0)

db.DatabaseFactory.initialize = _Recorder.initialize
db.DatabaseFactory.create_tables = _Recorder.create_tables
db.DatabaseFactory.migrate_index_question_links = _Recorder.migrate_index_question_links
db.DatabaseFactory.session_scope = _Recorder.session_scope
migrations_mod.upgrade_database = lambda *a, **kw: None

import runpy
try:
    runpy.run_path(r"{init_db}", run_name="__main__")
except SystemExit:
    pass
print("AF_CAPTURED=" + json.dumps(captured))
""".format(root=str(ROOT), init_db=str(ROOT / "scripts" / "init_db.py"))

#: 带标记输出，避免被 ``init_db.py`` 自己的 print 混进来。
_CAPTURED_PREFIX = "AF_CAPTURED="


def _captured_urls(proc: subprocess.CompletedProcess) -> list:
    for line in proc.stdout.splitlines():
        if line.startswith(_CAPTURED_PREFIX):
            return json.loads(line[len(_CAPTURED_PREFIX):])
    raise ValueError(f"探针没有输出捕获结果：\n{proc.stdout}\n{proc.stderr}")


def main():
    tmpdir = Path(tempfile.mkdtemp(prefix="af_r31_"))

    print("=" * 72)
    print("① 解析结果与当前工作目录无关（真子进程，无 DATABASE_URL）")
    from_root = _resolve_in(ROOT)
    from_app = _resolve_in(ROOT / "app")
    from_tmp = _resolve_in(tmpdir)
    check(bool(from_root), "仓库根解析出一个 URL", from_root)
    check(
        from_root == from_app,
        "从 app/ 目录跑，结果与仓库根一致（修前这里会变成 app/data/aihub.db）",
        f"{from_root} vs {from_app}",
    )
    check(
        from_root == from_tmp,
        "从一个无关的临时目录跑，结果仍一致",
        f"{from_root} vs {from_tmp}",
    )
    check(
        ROOT.as_posix() in from_root,
        "默认路径锚定在项目根目录上（绝对路径，不随 cwd 变）",
        from_root,
    )
    check(
        "app.db" not in from_root,
        "默认路径不再是那个从来不存在的 app.db",
        from_root,
    )

    print("=" * 72)
    print(f"①b 相对 URL（.env 里那条 {ENV_RELATIVE_URL}）也必须锚定")
    rel_root = _resolve_in(ROOT, DATABASE_URL=ENV_RELATIVE_URL)
    rel_app = _resolve_in(ROOT / "app", DATABASE_URL=ENV_RELATIVE_URL)
    rel_tmp = _resolve_in(tmpdir, DATABASE_URL=ENV_RELATIVE_URL)
    check(
        rel_root == rel_app == rel_tmp,
        "三个 cwd 解析出同一个库（修前它们会指向三个不同的文件）",
        f"{rel_root} | {rel_app} | {rel_tmp}",
    )
    check(ROOT.as_posix() in rel_root, "相对 URL 被锚定到项目根", rel_root)
    check(rel_root.endswith("data/aihub.db"), "锚定后仍指向 data/aihub.db", rel_root)
    proc = _run_probe(ROOT, RESOLVE_CODE, DATABASE_URL=ENV_RELATIVE_URL)
    check(
        "相对路径" in proc.stderr,
        "锚定时留了一条 warning（不静默改写用户配置）",
        proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "(stderr 为空)",
    )

    print("=" * 72)
    print("② init_db.py 在两个不同 cwd 下给数据库工厂同一个 URL")
    try:
        urls_root = _captured_urls(_run_probe(ROOT, INIT_DB_PROBE))
        urls_app = _captured_urls(_run_probe(ROOT / "app", INIT_DB_PROBE))
    except Exception as e:  # pragma: no cover - 探针本身坏了要说清楚
        check(False, "init_db.py 探针可运行", str(e))
        urls_root = urls_app = []
    check(len(urls_root) == 1, "init_db.py 调用了一次数据库初始化", str(urls_root))
    check(
        urls_root == urls_app and bool(urls_root),
        "从 app/ 目录跑 make init-db，落到的库与仓库根完全相同",
        f"{urls_root} vs {urls_app}",
    )
    if urls_root:
        check(
            ROOT.as_posix() in urls_root[0],
            "init-db 的库锚定在项目根（与 app 用的是同一个）",
            urls_root[0],
        )

    print("=" * 72)
    print("③ config/config.yaml 不参与运行时解析（反证）")
    legacy = ROOT / "config" / "config.yaml"
    original = legacy.read_text(encoding="utf-8")
    sentinel = "sqlite:///SENTINEL-FROM-LEGACY-CONFIG.db"
    try:
        # 往那个「应用不读的文件」里注入一个哨兵。若应用真的读它，
        # 解析结果就会变成哨兵 —— 这正是我们要证伪的。
        legacy.write_text(original + f"\ndatabase:\n  url: {sentinel}\n", encoding="utf-8")
        got = _resolve_in(ROOT)
        check(
            "SENTINEL-FROM-LEGACY-CONFIG" not in got,
            "config/config.yaml 里的 database.url 对运行时毫无影响",
            f"解析结果={got}",
        )
        check(got == from_root, "注入哨兵后解析结果一字未变", f"{got}")
    finally:
        legacy.write_text(original, encoding="utf-8")
    check(
        legacy.read_text(encoding="utf-8") == original,
        "哨兵已复原（脚本可重复运行）",
    )

    print("=" * 72)
    print("④ README 的引导步骤真的能跑")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    check(
        "config.yaml.example" not in readme,
        "README 不再让用户拷贝那个不存在的 .example",
    )
    check((ROOT / "config.yaml").exists(), "README 指向的 config.yaml 确实在仓库里")
    try:
        proc = subprocess.run(
            [sys.executable, "-c", "import app.main; print('ok')"],
            cwd=str(ROOT),
            env=_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        check(proc.returncode == 0 and "ok" in proc.stdout, "启动命令的模块路径可导入")
    except Exception as e:  # pragma: no cover
        check(False, "启动命令的模块路径可导入", str(e))

    print("=" * 72)
    print("⑤ 真服务：DATABASE_URL 指向哪，库就建在哪（并把日志接线一起验了）")
    db_file = tmpdir / "af_r31_verify.db"
    log_file = tmpdir / "server.log"
    env = _env(DATABASE_URL=f"sqlite:///{db_file.as_posix()}", PORT=str(PORT))
    with open(log_file, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.main"],
            cwd=str(ROOT),
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
        )
    try:
        ready = False
        for _ in range(120):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(f"{BASE}/health", timeout=2) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except (urllib.error.URLError, OSError):
                time.sleep(0.5)
        check(ready, "服务起来了（/health 200）")
        check(db_file.exists(), "DATABASE_URL 指定的库文件真的被建出来了", str(db_file))
        check(
            not (ROOT / "data" / "app.db").exists(),
            "没有顺手造出那个从来不该存在的 data/app.db",
        )
        log_text = log_file.read_text(encoding="utf-8", errors="replace")
        # 第 30 轮接线的日志：应用自己的 INFO 必须出现在启动日志里
        check(
            "数据库初始化完成" in log_text,
            "启动日志里有应用自己的 INFO（第 30 轮的日志接线仍然有效）",
        )
        check(
            bool(re.search(r"\[INFO\]", log_text)),
            "日志带了级别标记（格式串真的生效）",
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()

    print("=" * 72)
    ok = sum(RESULTS)
    print(f"{ok}/{len(RESULTS)} 项通过")

    # 判定交给共享尺子（第 41 轮）。**不再自己写 `return 0 if ok == len(RESULTS) else 1`**
    # —— 那句在 RESULTS 为空时报绿（0 == 0），是「尺子瞎了」与「全都过」同形的老坑。
    #
    # `Ruler` 的 `min_checks` 数的是**记录条数**，而下面除了逐条断言还会多记一条
    # 「断言数达到下限」，所以传 `MIN_CHECKS + 1`（23 + 1 = 24）。
    ruler = Ruler("db_sources", MIN_CHECKS + 1)
    for passed in RESULTS:
        ruler.record(passed, "逐条断言")
    # 显式记一条「量够没有」，让「23/23」与「0/0」在报告里长得不一样。
    ruler.record(len(RESULTS) >= MIN_CHECKS,
                 "断言数达到下限",
                 f"{len(RESULTS)} 条（下限 {MIN_CHECKS}）")
    return ruler.finish()


#: 命令行面（第 128 轮 W66）：本脚本原先**完全不看** argv，拼错的开关会被静默忽略。
_ARGS = {"prog": "verify_db_sources.py", "summary": "数据库来源核对（配置 / 环境 / 实际文件一致）", "flags": (), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
