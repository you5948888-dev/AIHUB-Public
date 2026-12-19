"""登录验证码（第 144 轮）。

这一组钉的是**「页面上有这一栏」与「后端真的校验它」是同一条链**：

- 出厂配置开启，且 `/api/auth/status` 如实报告 ``captcha_enabled``；
- 取码接口免鉴权、图是 PNG data URI、落盘目录可用环境变量换；
- 校验**一次性**：对错都消耗，重放不会第二次成功；
- 关闭时登录不要求验证码，且取码接口返回 404（而不是给一张没人看的图）；
- 缺 Pillow 时**明确 503**，不静默放行——静默放行等于这一栏是装饰。

测试侧的前提（``AF_CAPTCHA_ENABLED=false``）由 ``tests/conftest.py`` 声明；
本文件自己把开关打开，跑完还原，避免把进程级 ConfigFactory 留在开启状态。
"""

import base64
import json
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from app.core import captcha as captcha_mod
from app.core.captcha import (
    CAPTCHA_ALPHABET,
    captcha_enabled,
    captcha_ttl_seconds,
    create_captcha,
    verify_captcha,
)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def auth_client():
    """鉴权开启的真实应用（验证码开关由用例自己决定）。"""
    from app.core.config import ConfigFactory
    from app.main import app as real_app

    cfg = ConfigFactory()
    old_enabled = cfg.get("auth.enabled")
    cfg.set("auth.enabled", True)
    real_app.middleware_stack = real_app.build_middleware_stack()
    try:
        with TestClient(real_app) as client:
            yield cfg, client
    finally:
        cfg.set("auth.enabled", old_enabled if old_enabled is not None else False)
        real_app.middleware_stack = real_app.build_middleware_stack()


@pytest.fixture
def captcha_on(auth_client, monkeypatch, tmp_path):
    """鉴权 + 验证码都开启，验证码落到本用例的临时目录。"""
    cfg, client = auth_client
    old = cfg.get("auth.captcha.enabled")
    old_ttl = cfg.get("auth.captcha.ttl_seconds")
    cfg.set("auth.captcha.enabled", True)
    cfg.set("auth.captcha.ttl_seconds", 120)
    monkeypatch.setenv("AF_CAPTCHA_DIR", str(tmp_path / "captcha"))
    try:
        yield cfg, client, tmp_path / "captcha"
    finally:
        cfg.set("auth.captcha.enabled", old if old is not None else True)
        cfg.set("auth.captcha.ttl_seconds", old_ttl if old_ttl is not None else 120)


def _fetch(client, **kwargs):
    response = client.get("/api/auth/captcha", **kwargs)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert set(data) == {"captcha_id", "image", "expires_in"}, data
    return data


def _code_of(directory, captcha_id):
    return json.loads((directory / f"{captcha_id}.json").read_text(encoding="utf-8"))["code"]


def _register(client, username):
    created = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass-123456"},
    )
    assert created.status_code == 200, created.text
    return username, "pass-123456"


class TestDefaultsAndConfig:
    @pytest.mark.parametrize("path", ["config.yaml", "config/config_enterprise.yaml"])
    def test_shipped_configs_enable_captcha(self, path):
        from pathlib import Path

        block = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["auth"]["captcha"]
        assert block["enabled"] is True, f"{path} 的 auth.captcha.enabled 应为 true"
        assert 30 <= block["ttl_seconds"] <= 600, f"{path} 的验证码有效期超出人可接受的范围"

    def test_captcha_needs_the_auth_switch(self, auth_client):
        """总开关关着时不需要验证码——登录本身已经不设防。

        验证码子开关先显式置 True：否则测试前提里的 ``AF_CAPTCHA_ENABLED=false``
        会让「总开关关着也返回 False」这件事变得**无法区分**——把
        ``captcha_enabled()`` 里那段总开关判断整个删掉，用例如样是绿的。
        """
        cfg, _ = auth_client
        old = cfg.get("auth.enabled")
        old_captcha = cfg.get("auth.captcha.enabled")
        cfg.set("auth.captcha.enabled", True)
        cfg.set("auth.enabled", False)
        try:
            assert captcha_enabled() is False, "鉴权关着时仍要求验证码，等于给免登录部署添堵"
        finally:
            cfg.set("auth.enabled", old)
            cfg.set("auth.captcha.enabled", old_captcha)

    def test_tests_declare_captcha_off_and_isolate_the_store(self):
        """测试前提也是出厂口径的一部分，必须由 conftest 明说。

        出厂 ``auth.captcha.enabled=true``，而绝大多数 TestClient 套件只发
        用户名与口令；不显式关掉就会整体 400「请输入验证码」。存储目录同理：
        不指到临时目录，每跑一次测试都会往仓库 ``data/captcha`` 丢文件。
        """
        from pathlib import Path

        src = (Path(__file__).resolve().parents[1] / "tests" / "conftest.py").read_text(
            encoding="utf-8"
        )
        assert 'os.environ.setdefault("AF_CAPTCHA_ENABLED", "false")' in src, (
            "conftest 没有在导入 app 之前显式关掉验证码"
        )
        assert '"AF_CAPTCHA_DIR": base / "captcha"' in src, (
            "conftest 没有把验证码目录隔离到临时目录，测试会写进仓库 data/captcha"
        )

    def test_ttl_is_clamped_and_bad_values_fall_back(self, auth_client):
        cfg, _ = auth_client
        old = cfg.get("auth.captcha.ttl_seconds")
        try:
            cfg.set("auth.captcha.ttl_seconds", 5)
            assert captcha_ttl_seconds() == 30.0, "过短的有效期没有被夹到下限"
            cfg.set("auth.captcha.ttl_seconds", 99999)
            assert captcha_ttl_seconds() == 600.0, "过长的有效期没有被夹到上限"
            cfg.set("auth.captcha.ttl_seconds", "not-a-number")
            assert captcha_ttl_seconds() == 120.0, "非法值没有退回默认，而是被静默吞掉"
        finally:
            cfg.set("auth.captcha.ttl_seconds", old)

    def test_alphabet_excludes_lookalike_characters(self):
        assert not set("0O1IL") & set(CAPTCHA_ALPHABET), (
            "字符集里还有 0/O、1/I/L：用户输错一次就得换一张图"
        )


class TestCaptchaEndpoint:
    def test_endpoint_is_public_and_returns_a_png(self, captcha_on):
        _, client, directory = captcha_on
        response = client.get("/api/auth/captcha")
        assert response.status_code == 200, response.text
        assert response.headers.get("cache-control") == "no-store", (
            "验证码图允许缓存：用户会照着已经失效的旧图输"
        )
        data = _fetch(client)
        assert len(data["captcha_id"]) == 32 and all(c in "0123456789abcdef" for c in data["captcha_id"])
        assert data["image"].startswith("data:image/png;base64,")
        png = base64.b64decode(data["image"].split(",", 1)[1])
        assert png.startswith(PNG_SIGNATURE), "下发的不是一张真 PNG"
        assert data["expires_in"] == 120
        assert (directory / f"{data['captcha_id']}.json").exists(), "验证码没有落盘，登录时无处校验"

    def test_two_codes_are_different(self, captcha_on):
        _, client, _ = captcha_on
        first, second = _fetch(client), _fetch(client)
        assert first["captcha_id"] != second["captcha_id"]
        assert first["image"] != second["image"], "两次取码得到同一张图，脚本可以复用"

    def test_endpoint_says_404_when_disabled(self, auth_client):
        cfg, client = auth_client
        old = cfg.get("auth.captcha.enabled")
        cfg.set("auth.captcha.enabled", False)
        try:
            response = client.get("/api/auth/captcha")
            assert response.status_code == 404, "验证码关着却仍发图：页面看着有防护，后端不看"
        finally:
            cfg.set("auth.captcha.enabled", old)

    def test_missing_renderer_is_a_hard_503(self, captcha_on, monkeypatch):
        """缺 Pillow 时明确失败。静默跳过校验等于这一栏只是装饰。"""
        _, client, _ = captcha_on

        def boom(_code):
            raise ImportError("No module named 'PIL'")

        monkeypatch.setattr(captcha_mod, "_render_png", boom)
        response = client.get("/api/auth/captcha")
        assert response.status_code == 503, response.text
        assert "Pillow" in response.json()["detail"], "503 没把「缺什么」说清楚"

    def test_503_does_not_echo_the_storage_path(self, captcha_on, monkeypatch):
        """存储不可写时异常正文里带绝对路径，而取码口对未登录的人开放。

        路径是部署情报（W93：异常全文不下发），日志留全文，页面上只留
        「去修什么」；两者都要钉——删掉日志运维就没法定位，直接下发就泄露。
        """
        from app.api import auth_api

        _, client, _ = captcha_on

        def boom():
            raise captcha_mod.CaptchaUnavailable(
                "验证码存储目录不可写：D:/srv/secret-captcha"
            )

        monkeypatch.setattr(auth_api, "create_captcha", boom)
        response = client.get("/api/auth/captcha")
        assert response.status_code == 503, response.text
        detail = response.json()["detail"]
        assert "D:/srv" not in detail and "secret-captcha" not in detail, detail
        assert "目录不可写" in detail, "503 没告诉运维该去查哪儿：" + detail


class TestLoginChecksTheCaptcha:
    def test_missing_captcha_is_rejected_before_the_password(self, captcha_on):
        _, client, _ = captcha_on
        response = client.post(
            "/api/auth/login", json={"username": "nobody", "password": "whatever-1"}
        )
        assert response.status_code == 400, response.text
        assert "验证码" in response.json()["detail"]
        assert "access_token" not in response.text

    def test_correct_captcha_with_wrong_password_still_401(self, captcha_on):
        _, client, directory = captcha_on
        data = _fetch(client)
        response = client.post(
            "/api/auth/login",
            json={
                "username": "nobody",
                "password": "whatever-1",
                "captcha_id": data["captcha_id"],
                "captcha_code": _code_of(directory, data["captcha_id"]),
            },
        )
        assert response.status_code == 401, "验证码过了就该进入口令校验，而不是直接放行"
        assert not (directory / f"{data['captcha_id']}.json").exists(), "校验通过后没有消耗掉验证码"

    def test_a_code_can_only_be_used_once(self, captcha_on):
        _, client, directory = captcha_on
        data = _fetch(client)
        code = _code_of(directory, data["captcha_id"])
        first = client.post(
            "/api/auth/login",
            json={
                "username": "nobody",
                "password": "wrong-pass-1",
                "captcha_id": data["captcha_id"],
                "captcha_code": code,
            },
        )
        assert first.status_code == 401
        replay = client.post(
            "/api/auth/login",
            json={
                "username": "nobody",
                "password": "wrong-pass-1",
                "captcha_id": data["captcha_id"],
                "captcha_code": code,
            },
        )
        assert replay.status_code == 400, "同一组验证码被用了第二次"
        assert "验证码" in replay.json()["detail"]

    def test_wrong_code_is_rejected(self, captcha_on):
        _, client, directory = captcha_on
        data = _fetch(client)
        actual = _code_of(directory, data["captcha_id"])
        wrong = "AAAA" if actual != "AAAA" else "BBBB"
        response = client.post(
            "/api/auth/login",
            json={
                "username": "nobody",
                "password": "whatever-1",
                "captcha_id": data["captcha_id"],
                "captcha_code": wrong,
            },
        )
        assert response.status_code == 400
        assert "验证码" in response.json()["detail"]
        assert not (directory / f"{data['captcha_id']}.json").exists(), "填错也应当消耗掉这张图"

    def test_expired_code_is_rejected(self, captcha_on):
        _, client, directory = captcha_on
        data = _fetch(client)
        path = directory / f"{data['captcha_id']}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["expires_at"] = time.time() - 1
        path.write_text(json.dumps(record), encoding="utf-8")
        response = client.post(
            "/api/auth/login",
            json={
                "username": "nobody",
                "password": "whatever-1",
                "captcha_id": data["captcha_id"],
                "captcha_code": record["code"],
            },
        )
        assert response.status_code == 400
        assert "过期" in response.json()["detail"] or "验证码" in response.json()["detail"]

    def test_valid_captcha_and_password_logs_in(self, captcha_on):
        _, client, directory = captcha_on
        username, password = _register(client, f"cap{int(time.time() * 1000) % 100000000}")
        data = _fetch(client)
        response = client.post(
            "/api/auth/login",
            json={
                "username": username,
                "password": password,
                "captcha_id": data["captcha_id"],
                "captcha_code": _code_of(directory, data["captcha_id"]).lower(),
            },
        )
        assert response.status_code == 200, "正确验证码（小写）+ 正确口令仍然登不进来"
        assert response.json()["data"]["access_token"]
        assert not (directory / f"{data['captcha_id']}.json").exists()

    def test_captcha_id_cannot_escape_the_store(self, captcha_on, tmp_path):
        _, client, _ = captcha_on
        response = client.post(
            "/api/auth/login",
            json={
                "username": "nobody",
                "password": "whatever-1",
                "captcha_id": "../../config.yaml",
                "captcha_code": "ABCD",
            },
        )
        assert response.status_code == 400

        # 只在「文件压根不存在」时断言，形状校验看起来也可有可无：路径拼错
        # 同样读不到。这里放一份**内容完全匹配**的记录在存储目录之外，
        # 于是不校验形状就会真的读它、比对通过 → 这份用例才守得住形状校验。
        outside = tmp_path / "secret.json"
        outside.write_text(
            json.dumps({"code": "ABCD", "expires_at": time.time() + 120}), encoding="utf-8"
        )
        ok, reason = verify_captcha("../secret", "ABCD")
        assert (ok, reason) == (False, "expired"), "非法 id 被当成合法路径去读了"
        assert outside.exists(), "存储目录之外的文件被这次校验删掉了"

    def test_login_without_captcha_when_disabled(self, auth_client):
        cfg, client = auth_client
        old = cfg.get("auth.captcha.enabled")
        cfg.set("auth.captcha.enabled", False)
        try:
            username, password = _register(client, f"nocap{int(time.time() * 1000) % 100000000}")
            response = client.post(
                "/api/auth/login", json={"username": username, "password": password}
            )
            assert response.status_code == 200, "关掉验证码后仍要求它，部署被卡在登录页"
        finally:
            cfg.set("auth.captcha.enabled", old)


class TestStatusTellsThePageTheTruth:
    def test_status_reports_enabled(self, captcha_on):
        _, client, _ = captcha_on
        data = client.get("/api/auth/status").json()["data"]
        assert data.get("captcha_enabled") is True, "状态接口没报告验证码开着，页面就不会显示这一栏"

    def test_status_reports_disabled(self, auth_client):
        cfg, client = auth_client
        old = cfg.get("auth.captcha.enabled")
        cfg.set("auth.captcha.enabled", False)
        try:
            data = client.get("/api/auth/status").json()["data"]
            assert data.get("captcha_enabled") is False
        finally:
            cfg.set("auth.captcha.enabled", old)


class TestStoreIsSharedAndBounded:
    def test_records_land_in_the_configured_dir(self, tmp_path, monkeypatch, auth_client):
        cfg, _ = auth_client
        old = cfg.get("auth.captcha.enabled")
        cfg.set("auth.captcha.enabled", True)
        monkeypatch.setenv("AF_CAPTCHA_DIR", str(tmp_path / "shared"))
        try:
            data = create_captcha()
            assert (tmp_path / "shared" / f"{data['captcha_id']}.json").exists(), (
                "验证码没写进共享目录：多副本下取码与登录落在不同进程时永远校验失败"
            )
        finally:
            cfg.set("auth.captcha.enabled", old)

    def test_expired_records_are_purged_on_create(self, auth_client, tmp_path, monkeypatch):
        cfg, _ = auth_client
        old = cfg.get("auth.captcha.enabled")
        cfg.set("auth.captcha.enabled", True)
        monkeypatch.setenv("AF_CAPTCHA_DIR", str(tmp_path / "purge"))
        directory = tmp_path / "purge"
        directory.mkdir()
        stale = directory / ("a" * 32 + ".json")
        stale.write_text(json.dumps({"code": "ABCD", "expires_at": time.time() - 10}), encoding="utf-8")
        try:
            create_captcha()
            assert not stale.exists(), "过期文件没人清：目录会随登录次数无限增长"
        finally:
            cfg.set("auth.captcha.enabled", old)
