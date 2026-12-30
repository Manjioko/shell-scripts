#!/usr/bin/env python3
"""共享 markdown 渲染样式(modern 主题):一处定义,两处复用。

为什么要独立成模块:同一份 markdown 有两条渲染路径 ——
  · 非 TUI:`render.render_markdown()` → 子进程跑 `mdrender.py`(整篇 → ANSI);
  · TUI  :`tui.py` 把 `rich.markdown.Markdown` 挂进内容区。
以前两条路各写各的:TUI 直接用 rich **默认样式**(H1 居中、品红/青色、粗体代码块),
和"现代、克制"的观感差得远,而且和非 TUI 的观感不一致。这个模块把 **主题(颜色/字形)**
和 **左对齐标题渲染器** 收成一份,`mdrender` 与 `tui` 都从这里取,保证两条路一致。

设计口径(极简灰阶,接近 claude code):
  · 标题左对齐,**只靠字重 + 淡灰分节线**区分,不用彩色(避免"一多就乱");H4+ 更弱;
  · 正文保持终端默认前景色(不灰化);次要元素(引用/项目符号/序号/分隔线)用灰阶弱化;
  · 行内代码用**淡灰 grey85** 区别于正文,去掉"粗体 + 黑底"重样式;
    代码块用 pygments `github-dark` 语法高亮(克制、贴编辑器深色);
  · 链接正文用蓝色、URL 蓝色下划线(Hover/点击仍交给终端)。

只影响 `markdown.*` 命名空间下的样式;正文段落无样式(即终端默认前景色),所以
"助手正文保持正常亮度、不被灰化"这条既有约定(见 toolui_test)不受影响。
"""
import os

# 主题:覆盖 rich 默认的 markdown.* 样式。Theme(inherit=True) 只覆盖这里列出的名字,
# 其余仍回退到 rich 默认主题,不会把控制台里其它样式搞坏。
_STYLES_DARK = {
    "markdown.h1": "bold",
    "markdown.h1.border": "#808080",
    "markdown.h2": "bold",
    "markdown.h3": "bold #e0e0e0",
    "markdown.h4": "bold #c8c8c8",
    "markdown.h5": "#9a9a9a",
    "markdown.h6": "italic #9a9a9a",
    "markdown.h7": "italic #9a9a9a",
    "markdown.code": "#e6e6e6",       # 行内代码:亮灰(深色底上清晰克制)
    "markdown.code_block": "#707070", # 代码块左侧竖线颜色(透明底)
    "markdown.block_quote": "#a0a0a0",
    "markdown.list": "",
    "markdown.item.bullet": "#a0a0a0",
    "markdown.item.number": "#a0a0a0",
    "markdown.link": "#61afef",
    "markdown.link_url": "#61afef underline",
    "markdown.table.border": "#6a6a6a",
    "markdown.table.header": "bold #f0f0f0",
    "markdown.hr": "#6a6a6a",
    "markdown.strong": "bold",
    "markdown.em": "italic",
    "markdown.emph": "italic",
    "markdown.s": "strike",
    "markdown.kbd": "bold",
    "markdown.paragraph": "",
    "markdown.text": "",
}

# 浅色主题:白底上 grey85/grey54/grey62 几乎看不见,改用明确深灰;分隔线/表格线
# 用浅灰而不是 grey42(白底上会变成很重的黑线);链接用深蓝。
_STYLES_LIGHT = {
    "markdown.h1": "bold",
    "markdown.h1.border": "#b8c0cc",
    "markdown.h2": "bold #111827",
    "markdown.h3": "bold #1f2937",
    "markdown.h4": "bold #374151",
    "markdown.h5": "#57606f",
    "markdown.h6": "italic #57606f",
    "markdown.h7": "italic #57606f",
    "markdown.code": "bold #2f3744",  # 行内代码:更冷的深灰并稍加粗,白底上更清晰
    "markdown.code_block": "#b8c0cc", # 代码块左侧竖线颜色(透明底)
    "markdown.block_quote": "#4b5563",
    "markdown.list": "",
    "markdown.item.bullet": "#4b5563",
    "markdown.item.number": "#4b5563",
    "markdown.link": "#1d4ed8",
    "markdown.link_url": "#1d4ed8 underline",
    "markdown.table.border": "#b8c0cc",
    "markdown.table.header": "bold #111827",
    "markdown.hr": "#cbd5e1",
    "markdown.strong": "bold",
    "markdown.em": "italic",
    "markdown.emph": "italic",
    "markdown.s": "strike",
    "markdown.kbd": "bold",
    "markdown.paragraph": "",
    "markdown.text": "",
}

_STYLES = _STYLES_DARK


def _default_light():
    """无显式 light 参数时:优先 WCHAT_THEME,再看 COLORFGBG / 共享终端探测。"""
    raw = (os.environ.get("WCHAT_THEME") or "").strip().lower()
    if raw == "light":
        return True
    if raw == "dark":
        return False
    try:
        from wchat_py.tui import _resolve_theme_mode
        return _resolve_theme_mode() == "light"
    except Exception:
        return False


# 浅色代码块自定义 pygments 配色:与预览代码区同一套深色低饱和色板,
# 避免 github-dark 的浅色前景(plain text 用终端默认色)在白底上消失。
def _make_light_code_theme():
    try:
        from pygments.style import Style as _PygStyle
        from pygments.token import (
            Comment, Keyword, Name, Number, Operator, Punctuation,
            String, Generic, Literal,
        )
        from rich.syntax import PygmentsSyntaxTheme as _PygTheme

        class _WchatLightStyle(_PygStyle):
            default_style = ""
            styles = {
                Comment: "italic #57606f",
                Keyword: "#6d28d9",
                Name.Function: "#1d4ed8",
                Name.Class: "#1d4ed8",
                Name.Decorator: "#1d4ed8",
                Name.Builtin: "#b45309",
                Name.Tag: "#1d4ed8",
                Name.Attribute: "#1d4ed8",
                String: "#15803d",
                Literal.String: "#15803d",
                Number: "#c2410c",
                Literal.Number: "#c2410c",
                Operator: "#4b5563",
                Punctuation: "#4b5563",
                Generic.Heading: "bold #6d28d9",
                Generic.Subheading: "bold #6d28d9",
                Generic.Strong: "bold #111827",
                Generic.Emph: "italic #4b5563",
                Generic.Inserted: "#15803d",
                Generic.Deleted: "#dc2626",
            }

        return _PygTheme(_WchatLightStyle)
    except Exception:
        return "xcode"


_LIGHT_CODE_THEME = _make_light_code_theme()

_THEMES = {}
_MD_CLASS = None


def markdown_theme(light=None):
    """返回共享的 rich Theme(按深/浅缓存;light=None 时自动判断)。"""
    if light is None:
        light = _default_light()
    key = bool(light)
    if key not in _THEMES:
        from rich.theme import Theme
        _THEMES[key] = Theme(_STYLES_LIGHT if key else _STYLES_DARK)
    return _THEMES[key]


def _build_markdown_class():
    """构造一个把标题改成"左对齐 + 现代收尾"的 rich Markdown 子类。

    rich 默认:**H1 居中**(在宽终端里离正文很远)、且 mdrender 旧实现给 H1 套
    一整圈 HEAVY 粗框。现代观感是左对齐 + 层级色,所以这里统一覆写 heading_open:
      · 全部标题 `justify="left"`;
      · H1 之后补一条**暗色细线**(不套框),给出清晰的分节而不过度占版面;
      · H2 之前留一个空行(与旧实现一致,块间距更舒展)。
    """
    from rich.markdown import Markdown as _Markdown
    from rich.markdown import Heading as _Heading
    from rich.markdown import HorizontalRule as _HorizontalRule
    from rich.markdown import CodeBlock as _CodeBlock
    from rich.text import Text
    from rich.rule import Rule

    class _ModernHeading(_Heading):
        def __rich_console__(self, console, options):
            self.text.justify = "left"
            if self.tag == "h1":
                yield self.text
                style = console.get_style("markdown.h1.border", default="grey50")
                yield Rule(style=style, characters="─")
            else:
                if self.tag == "h2":
                    yield Text("")
                yield self.text

    class _ModernHR(_HorizontalRule):
        """分隔线统一用细横线 `─`(rich 默认是 ASCII `-`,和 H1 的下划线不一致)。"""

        def __rich_console__(self, console, options):
            style = console.get_style("markdown.hr", default="grey50")
            yield Rule(style=style, characters="─")
            yield Text()

    class _TransparentCodeBlock(_CodeBlock):
        """代码块**背景透明**(background_color="default" = 终端底色),只保留语法高亮前景色。
        为什么:rich 默认用 pygments 主题的 background_color 把**整块代码区**填满(github-dark
        是近黑 #0d1117、default 主题是白底),观感像"一坨黑/白块"。设 default 后真终端不输出
        任何背景色码 = 与正文无缝,只有彩色 token。"""

        def __rich_console__(self, console, options):
            from rich.syntax import Syntax
            from rich.segment import Segment
            code = str(self.text).rstrip()
            syn = Syntax(code, self.lexer_name, theme=self.theme,
                         word_wrap=True, padding=0, background_color="default")
            bar_style = console.get_style("markdown.code_block", default="grey50")
            try:
                max_w = int(getattr(options, "max_width", 80) or 80)
                opts = options.update(max_width=max(10, max_w - 2))
                lines = list(console.render_lines(syn, opts, pad=False))
                # render_lines 末尾常带一个空行(代码块后的换行);去掉它避免拖尾空行
                while len(lines) > 1 and not any(seg.text.strip() for seg in lines[-1]):
                    lines.pop()
                for i, line in enumerate(lines):
                    if i:
                        yield Segment("\n")
                    yield Segment("│ ", style=bar_style)
                    yield from line
            except Exception:
                yield syn

    class _WchatMarkdown(_Markdown):
        elements = dict(_Markdown.elements)
        elements["heading_open"] = _ModernHeading
        elements["hr"] = _ModernHR
        # 代码块(围栏 / 缩进两种都覆盖)统一走透明背景,去"黑坨坨"
        elements["fence"] = _TransparentCodeBlock
        elements["code_block"] = _TransparentCodeBlock

    return _WchatMarkdown


def build_markdown(text, light=None):
    """用共享的现代主题构造一个 rich Markdown 渲染对象(标题左对齐)。

    注意:它只是一个 rich **可渲染对象**,真正的颜色由**渲染它的 Console 主题**决定。
    mdrender 用 `make_console()`(已带本主题);TUI 需在 app 上 push 本主题(
    `markdown_theme(light=...)`),见 tui.on_mount。
    深色终端代码块用 `github-dark`;浅色终端用自定义深色低饱和代码主题,
    背景仍透明(见 _TransparentCodeBlock)。
    """
    global _MD_CLASS
    if _MD_CLASS is None:
        _MD_CLASS = _build_markdown_class()
    if light is None:
        light = _default_light()
    return _MD_CLASS(text, code_theme=_LIGHT_CODE_THEME if light else "github-dark")


def make_console(light=None, **kwargs):
    """构造带本主题的 rich Console(给 mdrender 用;其余参数透传)。"""
    from rich.console import Console
    kwargs.setdefault("theme", markdown_theme(light=light))
    return Console(**kwargs)