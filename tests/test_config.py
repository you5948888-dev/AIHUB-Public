"""配置管理与验证模块测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import ConfigFactory, get_config, get_config_section
from app.core.validator import ConfigValidator, ValidationResult


class TestConfigFactory:
    def test_singleton(self):
        assert ConfigFactory() is ConfigFactory()

    def test_get_nested_key(self):
        ConfigFactory().set("llm.model", "qwen")
        assert ConfigFactory().get("llm.model") == "qwen"

    def test_get_missing_key_returns_default(self):
        assert ConfigFactory().get("nonexistent.key", "fallback") == "fallback"
        assert ConfigFactory().get("nonexistent.key") is None

    def test_set_creates_nested_structure(self):
        ConfigFactory().set("a.b.c", 1)
        assert ConfigFactory().get("a.b.c") == 1

    def test_get_section(self):
        ConfigFactory().set("db.host", "localhost")
        ConfigFactory().set("db.port", 5432)
        section = ConfigFactory().get_section("db")
        assert section == {"host": "localhost", "port": 5432}

    def test_to_dict_is_copy(self):
        ConfigFactory().set("k", "v")
        d = ConfigFactory().to_dict()
        d["k"] = "changed"
        assert ConfigFactory().get("k") == "v"

    def test_convenience_functions(self):
        ConfigFactory().set("foo.bar", "baz")
        assert get_config("foo.bar") == "baz"
        assert get_config_section("foo") == {"bar": "baz"}


class TestValidationResult:
    def test_to_dict(self):
        result = ValidationResult(valid=True, errors=[], warnings=["w1"])
        assert result.to_dict() == {"valid": True, "errors": [], "warnings": ["w1"]}

    def test_invalid_result(self):
        result = ValidationResult(valid=False, errors=["e1"], warnings=[])
        assert result.to_dict()["valid"] is False
        assert result.to_dict()["errors"] == ["e1"]


class TestConfigValidator:
    def test_check_python_version_current(self):
        validator = ConfigValidator()
        result = validator._check_python_version()
        # 当前环境为 3.10+，应通过
        assert result.valid

    def test_validate_all_returns_validation_result(self):
        validator = ConfigValidator()
        result = validator.validate_all()
        assert hasattr(result, "valid")
        assert hasattr(result, "errors")
        assert hasattr(result, "warnings")
        assert isinstance(result.to_dict(), dict)

    def test_check_config_dir(self):
        """必须检查「应用真正加载的那份」配置（第 31 轮）。

        修前这条断言是 ``assert isinstance(result.valid, bool)`` —— **恒真**，
        任何实现都能通过，等于没测（同族判据见 §5.27「守卫若对旧代码也全绿，
        就等于没守住任何东西」）。而实现本身检查的是
        ``config/config.yaml``，一个**应用从来不读**的文件。

        现在断言两件事：① 检查的是 ``ConfigFactory`` 加载的那份路径；
        ② 对本仓库的真实配置，它是通过的（否则这条检查会误报）。
        """
        from app.core.config import _DEFAULT_CONFIG_PATH

        validator = ConfigValidator()
        result = validator._check_config()

        assert result.valid, result.errors
        assert result.errors == []
        assert Path(_DEFAULT_CONFIG_PATH) == Path(__file__).parent.parent / "config.yaml"
        assert "config/config.yaml" != Path(_DEFAULT_CONFIG_PATH).as_posix()


def test_the_second_config_read_path_stays_deleted():
    """W32：启动自检只有一个出口。

    ``check_startup()`` 在 lifespan 里跑一次（内部走 ``validate_all()``）；
    ``validate_config()`` 返回的那份 dict 从来没人读，第 120 轮删除。
    """
    import app.core.validator as validator

    assert not hasattr(validator, "validate_config"), (
        "第二条配置取数路径又长回来了：dict 没人读，只会与启动自检漂移"
    )
    assert callable(validator.check_startup)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
