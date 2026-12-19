"""「同一个语义只应有一个来源」——配置文件与数据库连接串（第 31 轮）。

本轮治的是三件同族的事：

1. **``database.url`` 有三处声明，而三个默认值里有两个不一样。**
   ``app/main.py`` → ``data/aihub.db``（cwd 相对）；
   ``app/core/database.py`` → ``data/app.db``（**该文件从来不存在**，
   而且没有任何配置文件写过这个键 —— 典型的「幽灵键」：代码读、没人写）；
   ``config/config.yaml`` → ``data/aihub.db``（cwd 相对）。
   现在统一走 ``app/core/database.py::resolve_database_url()``。

2. **``config/config.yaml`` 是一份「应用不读的配置」。**
   11 个段落里 10 个没有任何消费者，唯一活着的键还是上面那个
   ``database.url``。它现在只留给 ``switch_provider.py`` 用，
   段落白名单 = ``{ai_models}``。

3. **``README.md`` 让用户 ``cp config/config.yaml.example config/config.yaml``，
   而那个 ``.example`` 文件并不存在**；目标文件本来就在仓库里。
   同族的还有 ``validator._check_config()`` —— 它检查的也是
   「一个应用不读的文件」。

判据（本轮确立）：**同一个语义只应有一处解析实现，且要有断言把
「只有一处」钉住。** 样板见
``test_only_one_place_builds_the_text_model_request``（第 15 轮）。
"""

import ast
import logging
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import ConfigFactory
from app.core.database import _DEFAULT_DB_FILENAME, _ROOT, resolve_database_url

ROOT = Path(__file__).parent.parent
APP_DIR = ROOT / "app"
SCRIPTS_DIR = ROOT / "scripts"
DATABASE_PY = APP_DIR / "core" / "database.py"
CONFIG_PY = APP_DIR / "core" / "config.py"
CONFIG_YAML = ROOT / "config.yaml"
LEGACY_CONFIG = ROOT / "config" / "config.yaml"
README = ROOT / "README.md"


# --------------------------------------------------------------------------
# 辅助
# --------------------------------------------------------------------------


def _iter_py(root: Path):
    for p in sorted(root.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        yield p


def _string_literals_outside_docstrings(path: Path) -> list[str]:
    """取模块里**真正的字符串字面量**，排除注释与 docstring。

    用 AST 而不是正则：注释在 AST 里根本不存在，docstring 可以精确识别。
    （第 30 轮踩过一次坑：正则会命中自己的注释，于是守卫被注释绊倒。）
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    docstrings.add(id(body[0].value))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            out.append(node.value)
    return out


def _readme_prose(path: Path) -> str:
    """README 的文本，**去掉围栏代码块里的注释行**。

    第 39 轮「纯静态守卫普查」抓出来的：`test_it_points_at_the_config_the_app_
    actually_loads` 断言 `"config.yaml" in text` / `"DATABASE_URL" in text`，
    而 README 里这两个词**只出现在一段 ```bash 代码块的 `#` 注释里**
    （第 102、107 行）。实测：把那两句真正有用的说明删掉、只留一行
    「旧版这里提过 DATABASE_URL 与 config.yaml」，**32/32 仍全绿** ——
    注释里的字样冒充了「真的写了」。

    与 `_string_literals_outside_docstrings` 是同一条判据（第 30 轮）：
    **守卫读的必须是会被执行/被渲染的那部分，不能含注释。**
    这里剥两样：
      · 围栏代码块里以 `#` 开头的整行（README 的注释只有这种形态）；
      · HTML 注释 `<!-- ... -->`。
    """
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    kept = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        kept.append(line)
    return "\n".join(kept)


@pytest.fixture
def known_config(monkeypatch):
    """把配置固定成一个已知状态，并确保环境变量不干扰。

    ``_loaded=True`` + ``_config={}`` 让 ``_ensure_loaded()`` 不再去读盘，
    于是每个用例都从同一个起点出发（不依赖「前面某个用例刚好加载过配置」）。
    """
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(ConfigFactory, "_config", {}, raising=False)
    monkeypatch.setattr(ConfigFactory, "_loaded", True, raising=False)
    yield


# --------------------------------------------------------------------------
# 1. database.url 只有一处解析实现
# --------------------------------------------------------------------------


class TestDatabaseUrlHasOneImplementation:
    def test_env_wins(self, known_config, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
        assert resolve_database_url() == "postgresql://u:p@h/db"

    def test_config_wins_over_the_default(self, known_config, monkeypatch):
        """配置里写了就用配置的（绝对路径原样使用）。"""
        monkeypatch.setattr(
            ConfigFactory,
            "_config",
            {"database": {"url": "sqlite:///D:/custom.db"}},
            raising=False,
        )
        assert resolve_database_url() == "sqlite:///D:/custom.db"

    def test_a_relative_path_from_config_is_anchored_too(
        self, known_config, monkeypatch, caplog
    ):
        """配置里的相对路径与 ``.env`` 里的那条**同源**，一起锚定。"""
        monkeypatch.setattr(
            ConfigFactory, "_config", {"database": {"url": "sqlite:///custom.db"}}, raising=False
        )
        with caplog.at_level(logging.WARNING):
            got = resolve_database_url()
        assert got == f"sqlite:///{_ROOT.as_posix()}/custom.db", got
        assert "相对路径" in caplog.text

    def test_blank_config_falls_through_to_the_default(self, known_config, monkeypatch):
        """``url: ""`` 的语义是「用默认值」，不是「连到一个叫空字符串的库」。"""
        monkeypatch.setattr(
            ConfigFactory, "_config", {"database": {"url": "   "}}, raising=False
        )
        assert resolve_database_url().startswith("sqlite:///")
        assert resolve_database_url().endswith(_DEFAULT_DB_FILENAME)

    def test_blank_env_falls_through(self, known_config, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "   ")
        assert resolve_database_url().endswith(_DEFAULT_DB_FILENAME)

    def test_the_env_url_is_not_written_back_into_the_config_cache(self, known_config, monkeypatch):
        """环境变量**不许**被回写进 ``_config["database"]["url"]``（第 114 轮 W24 的根因）。

        ``_config`` 是**进程级缓存**，而 ``resolve_database_url()`` 的第 2 优先级
        正好读它 —— 回写于是形成回环：环境变量撤掉之后，配置里仍然留着那个 URL。

        实测症状：先跑 ``tests/test_agent_tools.py``（临时库）再跑
        ``tests/test_permissions.py``，后者新建的 app 连到**前者已经删掉的临时库**，
        4 条鉴权用例从 403 变 401，失败信息指向一段无辜的鉴权代码。
        生产侧同一条路径：改过又撤掉环境变量的进程会一直连旧库。
        """
        cfg = ConfigFactory()
        monkeypatch.setenv("DATABASE_URL", "sqlite:///D:/from_env.db")
        cfg._override_from_env()

        # 环境变量该在第 1 优先级生效……
        assert resolve_database_url() == "sqlite:///D:/from_env.db"
        # ……但不许被回写成「配置」，否则撤掉环境变量也洗不掉它
        assert str(ConfigFactory._config.get("database", {}).get("url", "") or "") == ""

        monkeypatch.delenv("DATABASE_URL")
        assert resolve_database_url().endswith(_DEFAULT_DB_FILENAME), "撤掉环境变量后仍连着那个库"

    def test_the_default_is_anchored_to_the_repo_root_not_the_cwd(
        self, known_config, monkeypatch, tmp_path
    ):
        """**这条是本轮的核心。**

        原先 ``app/main.py`` 拼的是 ``Path("data") / "aihub.db"`` ——
        从 ``app/`` 目录启动就会得到 ``app/data/aihub.db``，一个**第二个空库**，
        而 ``make init-db``（在仓库根跑）建出来的默认管理员在里面看不见。
        症状是「登录不上」，与真实原因（路径不对）相距很远。
        """
        from_root = resolve_database_url()
        monkeypatch.chdir(tmp_path)
        assert resolve_database_url() == from_root
        assert _ROOT.as_posix() in from_root

    def test_a_relative_sqlite_url_is_anchored_and_leaves_a_trace(
        self, known_config, monkeypatch, caplog
    ):
        """**本仓库的 ``.env`` 里写的就是这个相对路径。**

        ``DATABASE_URL=sqlite:///data/aihub.db`` —— SQLAlchemy 按
        **当前工作目录**解释它，于是 ``cd app && python main.py`` 会连到
        ``app/data/aihub.db``（第二个空库）。cwd 不是一个稳定的身份，
        所以这里把它锚定到项目根，**并且留一条 warning**（不静默改写用户配置）。
        """
        monkeypatch.setenv("DATABASE_URL", "sqlite:///data/aihub.db")
        with caplog.at_level(logging.WARNING):
            got = resolve_database_url()

        assert _ROOT.as_posix() in got, f"相对路径没有被锚定：{got}"
        assert got.endswith("data/aihub.db")
        assert "相对路径" in caplog.text, "锚定了却没留痕 —— 用户会以为配置被原样使用"

    def test_absolute_sqlite_urls_are_left_alone(self, known_config, monkeypatch):
        """只动相对路径。绝对路径与内存库原样返回。"""
        for url in ("sqlite:///D:/x/y.db", "sqlite:////var/lib/x.db", "sqlite://"):
            monkeypatch.setenv("DATABASE_URL", url)
            assert resolve_database_url() == url, url

    def test_non_sqlite_urls_are_left_alone(self, known_config, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
        assert resolve_database_url() == "postgresql://u:p@h/db"

    def test_the_default_filename_is_the_one_that_actually_gets_used(self):
        """默认文件名必须是 ``aihub.db``。

        这不是审美问题：仓库里 ``data/aihub.db`` 是**实际存在且在用**的那个，
        而 ``data/app.db`` 从来不存在。统一到「已经在用的那个」＝不改行为。
        （这里只钉文件名，不钉「文件存在」—— 全新 checkout 上 data/ 是空的。）
        """
        assert _DEFAULT_DB_FILENAME == "aihub.db"
        assert "app.db" not in _DEFAULT_DB_FILENAME

    def test_no_other_app_module_builds_its_own_sqlite_default(self):
        """**应用代码**（``app/``）里除 ``app/core/database.py`` 外，
        不许有第二处拼 sqlite 默认路径。

        判据：AST 取**真正的字符串字面量**（排除注释与 docstring），
        看还有没有别处写死了数据库文件名。

        范围只限 ``app/``：``scripts/`` 下是**验收脚本与变异脚本**，
        它们提到 ``app.db``/``aihub.db`` 是正常的 ——
        验收脚本要断言「没造出那个库」，变异脚本要构造「退回旧写法」。
        脚本侧的约束由下一条用例负责（必须**调用**解析器）。
        """
        offenders = []
        for path in _iter_py(APP_DIR):
            if path == DATABASE_PY:
                continue
            for lit in _string_literals_outside_docstrings(path):
                if "aihub.db" in lit or "app.db" in lit:
                    offenders.append(f"{path.relative_to(ROOT)}: {lit!r}")
        assert not offenders, "应用里还有第二处自己拼数据库路径：\n" + "\n".join(offenders)

    def test_no_other_app_module_reads_database_url_env(self):
        """**应用代码**（``app/``）里 ``DATABASE_URL`` 只许在 ``config.py``
        （覆盖进配置）与 ``database.py``（解析器）里出现。

        否则「换个库」这件事就有两处入口，迟早分叉。

        范围只限 ``app/``：``scripts/verify_ui_*.py`` 是**验收脚本**，
        它们不在应用进程里，必须自己按同一个 ``DATABASE_URL`` 初始化，
        才可能对同一个库做播种与断言（见下一条用例）。
        """
        allowed = {CONFIG_PY, DATABASE_PY}
        offenders = []
        for path in _iter_py(APP_DIR):
            if path in allowed:
                continue
            for lit in _string_literals_outside_docstrings(path):
                if "DATABASE_URL" in lit:
                    offenders.append(f"{path.relative_to(ROOT)}: {lit!r}")
        assert not offenders, "应用里还有第二处读 DATABASE_URL：\n" + "\n".join(offenders)

    def test_verification_scripts_never_default_to_the_production_database(self):
        """验收脚本必须连**隔离库**。

        它们读 ``DATABASE_URL`` 是对的（不在应用进程里，得自己初始化），
        但**不许兜底到生产库**：``verify_ui_content.py`` 的注释里写着
        「否则临时记录会落在 config.yaml 的默认库（＝生产库）上」。
        所以这里禁止的是「验收脚本自己写死生产库文件名」。
        """
        offenders = []
        for path in _iter_py(SCRIPTS_DIR):
            if not path.name.startswith("verify_ui_"):
                continue
            for lit in _string_literals_outside_docstrings(path):
                if "sqlite:///" in lit and _DEFAULT_DB_FILENAME in lit:
                    offenders.append(f"{path.relative_to(ROOT)}: {lit!r}")
        assert not offenders, (
            "验收脚本里写死了生产库路径，会污染真实数据：\n" + "\n".join(offenders)
        )

    def test_the_three_call_sites_go_through_the_resolver(self):
        """``main.py`` / ``init_db.py`` / ``cleanup_data.py`` 都必须**调用**解析器。

        **第 87 轮修**：原先只断言 ``"resolve_database_url" in src`` —— 太松。
        那三处都还 import 着这个名字，于是「把调用点换回自己拼的默认值
        （import 留着）」这种回归照样通过（M255/M256 正是这样一直
        「未被抓住」）。判据必须是**真的调用它**（AST 里存在一个 Call）。
        """
        for rel in ("app/main.py", "scripts/init_db.py", "scripts/cleanup_data.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            calls = [
                n
                for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.Call)
                and (
                    (isinstance(n.func, ast.Name) and n.func.id == "resolve_database_url")
                    or (
                        isinstance(n.func, ast.Attribute)
                        and n.func.attr == "resolve_database_url"
                    )
                )
            ]
            assert calls, (
                f"{rel} 没有**调用** resolve_database_url（只 import 不算）—— "
                "同一个语义又有了第二处来源"
            )

    def test_initialize_without_an_argument_uses_the_resolver(self, monkeypatch):
        """``DatabaseFactory.initialize()`` 不传参时必须落到解析器上。"""
        from app.core import database as db_mod

        sentinel = "sqlite:///sentinel-from-resolver.db"
        monkeypatch.setattr(db_mod, "resolve_database_url", lambda: sentinel)
        monkeypatch.setattr(db_mod.DatabaseFactory, "_initialized", False, raising=False)
        monkeypatch.setattr(db_mod, "_create_engine", None, raising=False)

        captured = {}

        real_create_engine = db_mod.create_engine

        def fake_create_engine(url, *a, **kw):
            captured["url"] = url
            # 内存库是 SingletonThreadPool，不认 pool_size/max_overflow；
            # 这里只验证 URL 走了解析器，池参数不在本用例的断言范围内。
            portable = {k: v for k, v in kw.items() if k in ("echo", "connect_args")}
            return real_create_engine("sqlite://", *a, **portable)

        monkeypatch.setattr(db_mod, "create_engine", fake_create_engine)
        try:
            db_mod.DatabaseFactory.initialize()
        finally:
            monkeypatch.setattr(db_mod.DatabaseFactory, "_initialized", False, raising=False)
            db_mod.DatabaseFactory._engine = None
            db_mod.DatabaseFactory._session_factory = None

        assert captured.get("url") == sentinel


# --------------------------------------------------------------------------
# 2. config/config.yaml 只给 CLI 用
# --------------------------------------------------------------------------


class TestTheLegacyConfigIsOnlyForTheCli:
    def test_it_declares_no_consumer_less_sections(self):
        """段落白名单 = ``{ai_models}``。

        第 31 轮删掉的 10 个段落（``agents``/``database``/``logging``/
        ``monitoring``/``project``/``redis``/``server``/``tools``/
        ``vectorstore``/``workflows``）都没有消费者 ——
        留着只会让运维以为改这里有作用。
        """
        data = yaml.safe_load(LEGACY_CONFIG.read_text(encoding="utf-8"))
        assert set(data) == {"ai_models"}, (
            "config/config.yaml 又出现了应用不读的段落："
            f"{sorted(set(data) - {'ai_models'})}"
        )

    def test_it_says_it_is_not_loaded_by_the_app(self):
        """头部必须写明「应用不读这个文件」——否则它看起来像一份生效的配置。"""
        text = LEGACY_CONFIG.read_text(encoding="utf-8")
        assert "应用不读这个文件" in text
        assert "switch_provider.py" in text

    def test_the_removed_sections_do_not_come_back(self):
        for dead in (
            "agents",
            "database",
            "logging",
            "monitoring",
            "project",
            "redis",
            "server",
            "tools",
            "vectorstore",
            "workflows",
        ):
            data = yaml.safe_load(LEGACY_CONFIG.read_text(encoding="utf-8"))
            assert dead not in data, f"死段落 {dead} 又回到 config/config.yaml 了"

    def test_the_provider_catalog_is_still_there(self):
        """``switch_provider.py`` 靠它工作，不能连它一起删。"""
        data = yaml.safe_load(LEGACY_CONFIG.read_text(encoding="utf-8"))
        providers = data["ai_models"]["providers"]
        assert {"company_internal", "public", "deepseek", "mimo", "openai"} <= set(providers)
        assert "current_provider" in data["ai_models"]["defaults"]

    def test_it_documents_that_dollar_braces_are_not_expanded(self):
        """``${VAR}`` 不会被展开 —— 这一点必须写在文件里。

        ``ConfigFactory.load()`` 只做 ``yaml.safe_load``，读到的是字面量。
        不写明的话，下一个人会以为把密钥填进 ``${...}`` 就生效了。
        """
        text = LEGACY_CONFIG.read_text(encoding="utf-8")
        assert "不会被展开" in text


# --------------------------------------------------------------------------
# 3. README 的引导步骤必须真的能跑
# --------------------------------------------------------------------------


class TestTheReadmeOnboardingActuallyRuns:
    def test_it_does_not_tell_users_to_copy_a_missing_example(self):
        """修前：``cp config/config.yaml.example config/config.yaml``，
        而 ``config/config.yaml.example`` **不存在**（``ls`` 无输出），
        目标文件还本来就在仓库里 —— 这一步既做不到、也没必要。"""
        text = README.read_text(encoding="utf-8")
        assert "config.yaml.example" not in text

    def test_every_config_example_it_mentions_exists(self):
        text = README.read_text(encoding="utf-8")
        for name in ("config/config.yaml.example", "config/config_enterprise.yaml.example"):
            if name in text:
                assert (ROOT / name).exists(), f"README 提到 {name}，但它不存在"

    def test_it_points_at_the_config_the_app_actually_loads(self):
        # 剥掉注释行再断言（第 39 轮）：原先 README 里这两个词**只**活在
        # 代码块注释里，把真说明删掉守卫也照绿。见 `_readme_prose` 的 docstring。
        text = _readme_prose(README)
        assert "config.yaml" in text, "README 没告诉用户配置在哪个文件（注释不算）"
        assert "DATABASE_URL" in text, "README 没告诉用户怎么换库（注释不算）"
        # 还必须**真的剥掉了注释行**，否则注释里的字样会冒充真说明：
        # README 里 `# 访问 http://localhost:8090` 只活在松弛的代码块注释里，
        # 一旦退回「原文读取」，它就会出现在 text 里。
        assert "http://localhost:8090" not in text, "注释行没有被剥掉（注释里的字样冒充了真说明）"


# --------------------------------------------------------------------------
# 4. validator 检查的必须是应用真正加载的那份
# --------------------------------------------------------------------------


class TestTheValidatorChecksTheRealFile:
    def test_it_checks_the_path_config_factory_loads(self):
        src = (APP_DIR / "core" / "validator.py").read_text(encoding="utf-8")
        assert "_DEFAULT_CONFIG_PATH" in src
        # 不许再直接写死那个「应用不读的文件」
        code_literals = _string_literals_outside_docstrings(APP_DIR / "core" / "validator.py")
        assert not [s for s in code_literals if "config/config.yaml" in s], (
            "validator 又去检查 config/config.yaml 了 —— 那是应用不读的文件"
        )

    def test_an_empty_config_is_an_error_not_a_pass(self, monkeypatch):
        """「文件在、但一个键都没读到」才是「配置没生效」的真实症状。

        修前 ``_check_config()`` 只做 ``exists()``，从不读值，
        而且「文件不存在」只算 warning —— 于是「启动检查通过」什么也没证明。
        """
        from app.core.validator import ConfigValidator

        monkeypatch.setattr(ConfigFactory, "_config", {}, raising=False)
        monkeypatch.setattr(ConfigFactory, "_loaded", True, raising=False)
        result = ConfigValidator()._check_config()
        assert result.valid is False
        assert any("空" in e for e in result.errors)

    def test_a_missing_config_file_is_an_error(self, monkeypatch):
        from app.core.validator import ConfigValidator

        monkeypatch.setattr(
            "app.core.config._DEFAULT_CONFIG_PATH", str(ROOT / "no-such-config.yaml")
        )
        result = ConfigValidator()._check_config()
        assert result.valid is False
        assert any("不存在" in e for e in result.errors)

    def test_it_passes_on_this_repo(self):
        from app.core.validator import ConfigValidator

        result = ConfigValidator()._check_config()
        assert result.valid is True, result.errors


# --------------------------------------------------------------------------
# 5. config.yaml 里不许再有幽灵键
# --------------------------------------------------------------------------


class TestTheConfigLivesInExactlyOnePlace:
    """``ConfigFactory`` 是单例 —— 但它的状态原先有**两个存储位置**。

    修前 ``load()`` 写的是 ``instance._config`` / ``instance._config_path``，
    而类里声明的是 ``_config: dict = {}``。于是：

        ConfigFactory._config     → 恒为 {}（类属性，从来没被赋值过）
        ConfigFactory()._config   → 真正的配置（实例属性）

    实测 ``load()`` 之后两者 ``is`` 为 **False**。任何通过类访问它的人
    （包括测试里的 ``monkeypatch.setattr(ConfigFactory, "_config", …)``）
    都在对着一个空字典操作。

    症状很有辨识度：**同一个用例单独跑绿、整套跑红** ——
    整套跑时前面已经有人调过 ``load()``，实例属性存在，
    类属性上的改动不再被读到。（这正是本轮 3 个用例在整套里翻红的原因。）
    """

    def test_the_class_attribute_and_the_instance_attribute_are_the_same_object(self):
        ConfigFactory.load(str(CONFIG_YAML))
        assert ConfigFactory._config is ConfigFactory()._config, (
            "ConfigFactory 有两个 _config（类一个、实例一个）—— "
            "通过类读到的那个永远是空的"
        )

    def test_loading_populates_the_class_attribute(self):
        ConfigFactory.load(str(CONFIG_YAML))
        assert ConfigFactory._config, "load() 之后类属性仍然是空的"
        assert "_config" not in ConfigFactory().__dict__, (
            "load() 又把状态写到实例上了 —— 又会分叉"
        )

    def test_a_class_level_patch_is_actually_seen(self, monkeypatch):
        """这条守的是**测试手段本身**：类属性上的 monkeypatch 必须真的生效。

        上面那 3 个用例就是栽在这里 —— 它们 patch 类属性，而值在实例上，
        于是整套跑时 patch 形同虚设。
        """
        ConfigFactory.load(str(CONFIG_YAML))
        monkeypatch.setattr(ConfigFactory, "_config", {"sentinel": {"x": 1}}, raising=False)
        assert ConfigFactory().to_dict() == {"sentinel": {"x": 1}}


class TestNoPhantomKeys:
    def test_database_url_is_declared_where_the_code_reads_it(self):
        """``database.url`` 修前是「幽灵键」：``database.py`` 读它，
        **没有任何配置文件写过它**，于是永远退回硬编码默认值。"""
        data = yaml.safe_load(CONFIG_YAML.read_text(encoding="utf-8"))
        assert "database" in data, "config.yaml 没有 database 段 —— database.url 又变成幽灵键了"
        assert "url" in data["database"]

    def test_the_resolver_reads_that_exact_key(self):
        src = DATABASE_PY.read_text(encoding="utf-8")
        assert 'get_config("database.url"' in src
