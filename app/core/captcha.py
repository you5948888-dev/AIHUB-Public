"""图形验证码（第 144 轮）。

**为什么真的画图，而不是摆一个只有边框的输入框**：登录页照参照图重做后，
界面上有「验证码」一栏。如果后端没有验证码，这一栏就是一件摆设 ——
用户可以随便填，也可以留空，防御价值为零，却让页面看起来「有防护」。
摆样子比没有更糟：它会让运维以为暴力破解已经被挡住了。

**为什么存文件而不是进程内字典**：多副本部署下，取码请求落在副本 A、
登录请求落在副本 B 是常态。进程内字典在 B 看来永远是「验证码不存在」。
与运行租约、取消标记同一套办法：``AF_CAPTCHA_DIR`` 指向共享目录。

**一次性**：校验时先删文件再比对。这样同一张图**无论对错都只能提交一次**，
重放同一组 ``(captcha_id, code)`` 不会第二次成功。TTL 之外的文件按需清理，
不另起线程（进程退出不会留下需要回收的资源）。
"""

import base64
import hmac
import io
import json
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Tuple

from .auth import auth_enabled
from .config import get_config
from .logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "CAPTCHA_ALPHABET",
    "CaptchaUnavailable",
    "captcha_dir",
    "captcha_enabled",
    "captcha_ttl_seconds",
    "create_captcha",
    "verify_captcha",
]

#: 字符集刻意去掉 0/O、1/I/L 这类「看图也分不清」的字符。
#: 用户输错一次就要刷新一张图，模糊字符只会把失败率堆给真实用户。
CAPTCHA_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CAPTCHA_LENGTH = 4

_DEFAULT_TTL_SECONDS = 120.0
_MIN_TTL_SECONDS = 30.0
_MAX_TTL_SECONDS = 600.0

#: ``captcha_id`` 只接受 32 位十六进制。**先校验形状再拼路径**：
#: 即使调用方传 ``../../config.yaml``，也到不了任何真实文件。
_ID_PATTERN = re.compile(r"[0-9a-f]{32}")

_W, _H = 180, 64


class CaptchaUnavailable(RuntimeError):
    """服务端画不出验证码（缺少 Pillow 等）。**明确失败，不静默放行。**"""


def captcha_dir() -> Path:
    """验证码存储目录（环境变量优先，默认 ``data/captcha``）。"""
    override = os.environ.get("AF_CAPTCHA_DIR")
    return Path(override) if override else Path("data") / "captcha"


def _raw_enabled() -> bool:
    return bool(get_config("auth.captcha.enabled", True))


def captcha_enabled() -> bool:
    """登录是否**真的**需要验证码。

    总开关关着时返回 False：登录本身已经不再设防，再要求验证码只是
    给免登录部署添一道没有意义的门槛（测试与内网演示都属于这一类）。
    """
    if not auth_enabled():
        return False
    return _raw_enabled()


def captcha_ttl_seconds() -> float:
    """有效期（秒）。非法值退回默认值并留一条 warning，不在这里静默吞掉。"""
    raw: Any = get_config("auth.captcha.ttl_seconds", _DEFAULT_TTL_SECONDS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("auth.captcha.ttl_seconds=%r 不是数字，按默认 %s 秒", raw, int(_DEFAULT_TTL_SECONDS))
        return _DEFAULT_TTL_SECONDS
    if not _MIN_TTL_SECONDS <= value <= _MAX_TTL_SECONDS:
        logger.warning(
            "auth.captcha.ttl_seconds=%s 超出 [%s, %s]，已夹到边界",
            value,
            int(_MIN_TTL_SECONDS),
            int(_MAX_TTL_SECONDS),
        )
        return min(max(value, _MIN_TTL_SECONDS), _MAX_TTL_SECONDS)
    return value


def _font():
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=46)
    except TypeError:  # Pillow < 10.1 只能接受无参调用
        return ImageFont.load_default()


def _render_png(code: str) -> bytes:
    """把验证码画成 PNG 字节。

    干扰线与噪点照参考站画成深色、铺满全图：样式是给人看的「真验证码」外观，
    密度仍压在人眼可读的上限——验证码的目的是挡机器，不是挡人。
    """
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (_W, _H), (255, 255, 255))
    draw = ImageDraw.Draw(image)

    for _ in range(8):
        x1, y1 = secrets.randbelow(_W), secrets.randbelow(_H)
        x2, y2 = secrets.randbelow(_W), secrets.randbelow(_H)
        shade = 70 + secrets.randbelow(90)
        draw.line((x1, y1, x2, y2), fill=(shade, shade, shade), width=1)

    for _ in range(220):
        x, y = secrets.randbelow(_W), secrets.randbelow(_H)
        shade = 10 + secrets.randbelow(120)
        draw.point((x, y), fill=(shade, shade, shade))

    font = _font()
    step = _W // (CAPTCHA_LENGTH + 1)
    for index, char in enumerate(code):
        shade = 5 + secrets.randbelow(35)
        color = (shade, shade, shade)
        glyph = Image.new("RGBA", (step + 18, _H), (0, 0, 0, 0))
        pen = ImageDraw.Draw(glyph)
        pen.text((4, 8), char, font=font, fill=color)
        pen.text((5, 8), char, font=font, fill=color)
        glyph = glyph.rotate(
            secrets.randbelow(37) - 18, resample=Image.BICUBIC, expand=False
        )
        image.paste(glyph, (index * step + 10, secrets.randbelow(5) - 2), glyph)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _record_path(captcha_id: str) -> Path:
    return captcha_dir() / f"{captcha_id}.json"


def _purge_expired() -> None:
    """顺手清掉过期文件。

    目录读不出来不是错误：验证码本来就会自然过期，登录会给出可读的
    「验证码错误或已过期」，不需要在这里再抛一次。
    """
    now = time.time()
    try:
        entries = list(captcha_dir().glob("*.json"))
    except OSError:
        return
    for entry in entries:
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
            if float(record.get("expires_at", 0)) <= now:
                entry.unlink(missing_ok=True)
        except (OSError, ValueError):
            entry.unlink(missing_ok=True)


def create_captcha() -> Dict[str, Any]:
    """生成一张验证码并落盘。

    Returns:
        ``{"captcha_id", "image", "expires_in"}``，``image`` 是可直接放进
        ``<img src>`` 的 ``data:image/png;base64,...``。

    Raises:
        CaptchaUnavailable: 缺少 Pillow 或目录不可写。
    """
    code = "".join(secrets.choice(CAPTCHA_ALPHABET) for _ in range(CAPTCHA_LENGTH))
    try:
        png = _render_png(code)
    except ImportError as exc:
        raise CaptchaUnavailable("缺少 Pillow，无法生成验证码（pip install pillow）") from exc

    captcha_id = secrets.token_hex(16)
    ttl = captcha_ttl_seconds()
    directory = captcha_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _purge_expired()
        # 先写临时文件再原子替换：另一个请求不会读到写了一半的 JSON。
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False
        ) as handle:
            json.dump({"code": code, "expires_at": time.time() + ttl}, handle)
            temp_path = Path(handle.name)
        os.replace(temp_path, _record_path(captcha_id))
    except OSError as exc:
        raise CaptchaUnavailable(f"验证码存储目录不可写：{directory}") from exc

    return {
        "captcha_id": captcha_id,
        "image": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
        "expires_in": int(ttl),
    }


def verify_captcha(captcha_id: str, code: str) -> Tuple[bool, str]:
    """校验并**消耗**验证码。

    Args:
        captcha_id: 取码时下发的编号
        code: 用户输入的字符（大小写不敏感）

    Returns:
        ``(是否通过, 失败原因)``；原因取 ``"missing"`` / ``"expired"`` /
        ``"mismatch"``，通过时为空串。调用方据此决定给用户哪句话。
    """
    if not captcha_id or not code or not code.strip():
        return False, "missing"
    if not _ID_PATTERN.fullmatch(captcha_id):
        return False, "expired"

    path = _record_path(captcha_id)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return False, "expired"
    finally:
        # 一次性：先删再比。比对失败也删——留着等于允许无限次重试同一张图。
        path.unlink(missing_ok=True)

    try:
        record = json.loads(raw)
        expected = str(record.get("code", ""))
        expires_at = float(record.get("expires_at", 0))
    except (ValueError, TypeError):
        return False, "expired"
    if expires_at <= time.time():
        return False, "expired"
    if not hmac.compare_digest(expected, code.strip().upper()):
        return False, "mismatch"
    return True, ""
