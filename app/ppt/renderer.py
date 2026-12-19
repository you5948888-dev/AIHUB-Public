"""演示文稿渲染器。

把一份演示文稿渲染成自包含的单文件 HTML。

设计要点：
- **按版式渲染**：封面 / 目录 / 章节 / 内容 / 双栏 / 引用 / 结尾，
  每页按用途选择结构，而不是所有页面一个样
- **按模板渲染**：字号、行高、对齐、装饰条、页码由模板的风格参数决定
- **全部转义**：幻灯片内容来自模型，属不可信输入，一律 HTML 转义
"""

import html
from typing import Any, Dict, List

from ..models import PPT_THEMES

# 默认风格参数：模板未指定的项走这里
DEFAULT_STYLE = {
    "title_size": 40,
    "body_size": 19,
    "line_height": 1.9,
    "align": "left",
    "decor": "bar",
    "show_pager": True,
    "accent_block": True,
}

DECOR_CSS = {
    "bar": "padding-left:18px;border-left:6px solid {accent};",
    "line": "padding-bottom:12px;border-bottom:2px solid {accent};display:inline-block;",
    # dot 的圆点由 _build_css 里的 ::before 绘制，这里只留出位置
    "dot": "padding-left:26px;position:relative;",
    "none": "",
}


def _esc(value: Any) -> str:
    """转义为 HTML 安全文本。"""
    return html.escape(str(value if value is not None else ""))


def _points(slide: Dict[str, Any]) -> List[str]:
    """取要点列表，兼容字符串形式。"""
    raw = slide.get("points")
    if isinstance(raw, str):
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if isinstance(raw, list):
        return [str(p).strip() for p in raw if str(p).strip()]
    return []


def _resolve_layout(slide: Dict[str, Any], idx: int, total: int) -> str:
    """确定该页版式。

    显式声明优先；旧数据没有 layout 字段时按位置推断——
    第一页视为封面、最后一页（且多于 2 页）视为结尾，其余为内容页。
    """
    layout = (slide.get("layout") or "").strip()
    if layout:
        return layout
    if idx == 0:
        return "cover"
    if total > 2 and idx == total - 1 and not _points(slide):
        return "end"
    return "content"


def _render_cover(slide, style, ctx) -> str:
    title = _esc(slide.get("title") or ctx["title"])
    subtitle = _esc(slide.get("subtitle") or "")
    points = _points(slide)
    sub_html = f'<p class="sub">{subtitle}</p>' if subtitle else ""
    if not subtitle and points:
        sub_html = f'<p class="sub">{_esc(points[0])}</p>'
    accent_block = '<div class="accent-block"></div>' if style["accent_block"] else ""
    return f'{accent_block}<h1 class="cover-title">{title}</h1>{sub_html}'


def _render_toc(slide, style, ctx) -> str:
    points = _points(slide)
    items = "".join(
        f'<li><span class="toc-no">{i:02d}</span><span>{_esc(p)}</span></li>' for i, p in enumerate(points, 1)
    )
    return f'<h2>{_esc(slide.get("title") or "目录")}</h2><ul class="toc">{items}</ul>'


def _render_section(slide, style, ctx) -> str:
    no = slide.get("section_no") or ctx["section_seq"]
    points = _points(slide)
    sub = f'<p class="sub">{_esc(points[0])}</p>' if points else ""
    return (
        f'<div class="section-no">{_esc(no)}</div>'
        f'<h1 class="section-title">{_esc(slide.get("title") or "")}</h1>{sub}'
    )


def _render_content(slide, style, ctx) -> str:
    points = _points(slide)
    lis = "".join(f"<li>{_esc(p)}</li>" for p in points)
    body = f"<ul>{lis}</ul>" if lis else ""
    return f'<h2>{_esc(slide.get("title") or "")}</h2>{body}'


def _render_two_col(slide, style, ctx) -> str:
    points = _points(slide)
    left = slide.get("left") if isinstance(slide.get("left"), list) else points[: (len(points) + 1) // 2]
    right = slide.get("right") if isinstance(slide.get("right"), list) else points[(len(points) + 1) // 2 :]
    left_title = _esc(slide.get("left_title") or "对比项 A")
    right_title = _esc(slide.get("right_title") or "对比项 B")
    left_html = "".join(f"<li>{_esc(p)}</li>" for p in left) or "<li>—</li>"
    right_html = "".join(f"<li>{_esc(p)}</li>" for p in right) or "<li>—</li>"
    return (
        f'<h2>{_esc(slide.get("title") or "")}</h2>'
        f'<div class="cols">'
        f'<div class="col"><h4>{left_title}</h4><ul>{left_html}</ul></div>'
        f'<div class="col"><h4>{right_title}</h4><ul>{right_html}</ul></div>'
        f"</div>"
    )


def _render_quote(slide, style, ctx) -> str:
    points = _points(slide)
    text = _esc(slide.get("quote") or (points[0] if points else slide.get("title") or ""))
    source = _esc(slide.get("source") or (points[1] if len(points) > 1 else ""))
    src = f'<div class="quote-src">— {source}</div>' if source else ""
    return f'<blockquote class="quote">{text}</blockquote>{src}'


def _render_end(slide, style, ctx) -> str:
    title = _esc(slide.get("title") or "谢谢观看")
    points = _points(slide)
    sub = f'<p class="sub">{_esc(points[0])}</p>' if points else ""
    return f'<h1 class="end-title">{title}</h1>{sub}'


RENDERERS = {
    "cover": _render_cover,
    "toc": _render_toc,
    "section": _render_section,
    "content": _render_content,
    "two_col": _render_two_col,
    "quote": _render_quote,
    "end": _render_end,
}


def _build_css(accent: str, accent2: str, bg: str, fg: str, style: Dict[str, Any]) -> str:
    """按模板风格生成 CSS。"""
    align = style.get("align", "left")
    decor = DECOR_CSS.get(style.get("decor", "bar"), "").replace("{accent}", accent)
    title_size = style.get("title_size", 40)
    body_size = style.get("body_size", 19)
    line_height = style.get("line_height", 1.9)

    return f"""
  *{{box-sizing:border-box}}
  body{{margin:0;background:{bg};color:{fg};
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",Roboto,sans-serif}}
  .slide{{display:none;min-height:100vh;padding:8vh 9vw;
    flex-direction:column;justify-content:center;position:relative;text-align:{align}}}
  .slide.active{{display:flex}}
  h2{{font-size:clamp(20px,{title_size / 2.6:.1f}vw,{title_size}px);margin:0 0 30px;line-height:1.3;
    {decor}}}
  ul{{margin:0;padding-left:1.3em;{('text-align:left;display:inline-block;' if align == 'center' else '')}}}
  li{{font-size:clamp(14px,{body_size / 2.4:.1f}vw,{body_size}px);line-height:{line_height};margin-bottom:.35em}}
  .sub{{font-size:clamp(13px,1.4vw,18px);opacity:.7;margin:14px 0 0;line-height:1.7}}
  .accent-block{{width:72px;height:6px;border-radius:3px;margin:0 auto 26px;
    background:linear-gradient(90deg,{accent},{accent2})}}
  .slide[style*="text-align:left"] .accent-block{{margin-left:0}}
  .cover-title,.end-title{{font-size:clamp(26px,{title_size / 2.2:.1f}vw,{title_size + 16}px);
    margin:0;line-height:1.22;background:linear-gradient(120deg,{accent},{accent2});
    -webkit-background-clip:text;background-clip:text;color:transparent}}
  .section-no{{font-size:clamp(40px,7vw,92px);font-weight:700;line-height:1;
    color:{accent};opacity:.22;margin-bottom:10px}}
  .section-title{{font-size:clamp(24px,3.2vw,44px);margin:0;line-height:1.3}}
  .toc{{list-style:none;padding:0;margin:0;display:grid;gap:14px;text-align:left}}
  .toc li{{display:flex;align-items:baseline;gap:16px;
    border-bottom:1px solid {fg}1a;padding-bottom:12px}}
  .toc-no{{font-size:clamp(15px,1.6vw,20px);font-weight:600;color:{accent};opacity:.75;
    min-width:2.2em;font-variant-numeric:tabular-nums}}
  .cols{{display:grid;grid-template-columns:1fr 1fr;gap:32px;text-align:left}}
  .col h4{{margin:0 0 12px;font-size:clamp(15px,1.7vw,21px);color:{accent};
    padding-bottom:8px;border-bottom:2px solid {accent}33}}
  .col ul{{padding-left:1.2em}}
  .quote{{margin:0;font-size:clamp(20px,3vw,40px);line-height:1.6;font-weight:500;
    padding-left:26px;border-left:6px solid {accent};text-align:left}}
  .quote-src{{margin-top:22px;font-size:clamp(13px,1.5vw,18px);opacity:.65;text-align:left}}
  .pager{{position:absolute;right:9vw;bottom:4.5vh;font-size:13px;opacity:.4}}
  /* dot 装饰：标题左侧的圆点，靠伪元素绘制 */
  .slide[data-decor="dot"] h2{{position:relative;padding-left:26px}}
  .slide[data-decor="dot"] h2::before{{content:"";position:absolute;left:0;top:.34em;
    width:12px;height:12px;border-radius:50%;background:{accent}}}
  .hint{{position:fixed;left:50%;bottom:14px;transform:translateX(-50%);
    font-size:12px;opacity:.35;pointer-events:none}}
  @media (max-width:820px){{.cols{{grid-template-columns:1fr;gap:20px}}}}
  @media print{{.slide{{display:flex!important;page-break-after:always}}.hint{{display:none}}}}
"""


def render_presentation(pres: Dict[str, Any], template: Dict[str, Any] = None) -> str:
    """把演示文稿渲染为单文件 HTML。

    Args:
        pres: 演示文稿字典（含 title / theme / slides）
        template: 模板字典（含 style）；不传则用默认风格
    """
    style = {**DEFAULT_STYLE, **(template or {}).get("style", {})}
    theme_key = (template or {}).get("theme") or pres.get("theme") or "blue"
    _theme_name, accent, accent2, bg, fg = PPT_THEMES.get(theme_key, PPT_THEMES["blue"])

    slides = pres.get("slides") or []
    total = len(slides)
    title = _esc(pres.get("title") or "演示文稿")

    ctx = {"title": pres.get("title") or "演示文稿", "section_seq": 0}
    sections = []
    for idx, slide in enumerate(slides):
        layout = _resolve_layout(slide, idx, total)
        if layout == "section":
            ctx["section_seq"] += 1
        renderer = RENDERERS.get(layout, _render_content)
        body = renderer(slide, style, ctx)
        pager = f'<div class="pager">{idx + 1} / {total}</div>' if style.get("show_pager", True) else ""
        sections.append(
            f'<section class="slide" data-layout="{layout}" '
            f'data-decor="{style.get("decor", "bar")}">{body}{pager}</section>'
        )

    css = _build_css(accent, accent2, bg, fg, style)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
{"".join(sections)}
<div class="hint">← → 翻页 · Ctrl+P 打印为 PDF</div>
<script>
(function(){{
  var slides=document.querySelectorAll('.slide'),i=0;
  function show(n){{if(!slides.length)return;i=Math.max(0,Math.min(slides.length-1,n));
    slides.forEach(function(s,k){{s.classList.toggle('active',k===i);}});}}
  show(0);
  document.addEventListener('keydown',function(e){{
    if(e.key==='ArrowRight'||e.key===' '||e.key==='PageDown'){{e.preventDefault();show(i+1);}}
    if(e.key==='ArrowLeft'||e.key==='PageUp'){{e.preventDefault();show(i-1);}}
    if(e.key==='Home')show(0);
    if(e.key==='End')show(slides.length-1);
  }});
  document.addEventListener('click',function(e){{
    show(e.clientX<window.innerWidth/2?i-1:i+1);
  }});
}})();
</script>
</body>
</html>"""
