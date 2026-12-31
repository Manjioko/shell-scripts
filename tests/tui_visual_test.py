#!/usr/bin/env python3
"""Textual TUI **视觉/布局**闸门(headless run_test 真布局引擎)。

为什么要有这道闸门:输入框"别被顶到屏幕最后一行 / resize 别出残影 / 别叠出多个框"
这些缺陷在 Textual 全屏下的**形态变了**,字节流层看不见。于是这里用
Textual 自己的 ``App.run_test()``(Pilot)在 headless 下跑**真布局引擎**,直接读每个 widget
布局后的 ``region``(= 屏幕坐标,就是"画到哪一格")做断言——不是手搓 VT 模拟屏。

⚠ 为什么不靠"假终端重放转义流"判 resize:Textual 是 alternate-screen、resize 后做**增量**
重绘(它默认终端里旧内容还在,只补变化的区)。把它接到一张会 reflow 的手搓 VT 屏上,缺的旧帧
会被误判成残影/漏画——这正是本项目反复强调的"模拟屏护不住"。真正的 resize/切 tab/滚动观感
必须**真 GUI 终端**验(见 §6.4 终端矩阵:M3②)。本闸门只钉**确定性的布局不变量**。

判据:
  1. 基线(80×24):恰好 1 个 #content / 1 个 #contentbox / 1 个输入框(TextArea);无重复 widget。
  2. 底部状态行**贴底**:#footbar.bottom == 屏幕高;输入框紧贴其上方(input.bottom == footbar.y);
     输入框整宽;在内容区之下(不重叠)。
  3. 内容区从**顶部**起:content.region.y == 0;首个子件 region.y 很小(=消息从提问下一行起,不从底部冒)。
  4. 内容区消息**顺序堆叠**:各 Static 子件 region.y 严格递增、互不重叠、都在内容区内(不超过输入框)。
  5. resize 一组尺寸后:仍恰好 1 输入框 / 1 内容区;状态行每次仍贴底、输入框仍在其上且整宽;内容区仍在上方。
  6. 状态区(auto 开):#status 高度>0,夹在内容区底 与 输入框顶之间;auto 关:高度 0(折叠)。

textual 缺失时:先尝试用带 textual 的解释器(``WCHAT_TUI_PY`` / ``~/.ct/venv`` / ``.scratch/tui_venv``)
**重新执行**本文件;找不到则按 run_gates 约定打印 ``SKIP:`` 并 exit 77(不计失败)。

用法:`python3 tests/tui_visual_test.py`(需能 import textual,否则自动换解释器或 SKIP)。
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_NO_SETUP"] = "1"
# 默认档现在是极简(-tf=0,隐藏思考/工具)。本闸门验的是"思考/提示等能上屏 + 布局不变量",
# 故显式置 off(-tf=1)来跑;极简默认的行为由 simplest_test/think_view_test 覆盖。
os.environ["WCHAT_TF"] = "1"


def _import_textual_ok(exe=None):
    import subprocess
    try:
        if exe is None:
            import textual  # noqa: F401
            return True
        return subprocess.run([exe, "-c", "import textual"],
                              capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


if not _import_textual_ok():
    # 本进程无 textual:找一个带 textual 的解释器重新执行(避免把"本机没装对解释器"当成产品红)。
    if not os.environ.get("WCHAT_TUI_VISUAL_REEXEC"):
        cands = [os.environ.get("WCHAT_TUI_PY"),
                 os.path.expanduser("~/.ct/venv/bin/python"),
                 os.path.join(REPO, ".scratch", "tui_venv", "bin", "python")]
        for exe in cands:
            if exe and os.path.exists(exe) and _import_textual_ok(exe):
                os.environ["WCHAT_TUI_VISUAL_REEXEC"] = "1"
                os.execv(exe, [exe, os.path.abspath(__file__)] + sys.argv[1:])
    print("SKIP: textual 未安装且找不到带 textual 的解释器(TUI 为可选功能;可设 WCHAT_TUI_PY)")
    sys.exit(77)   # run_gates 约定:环境性缺席 exit 77,不计失败

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


import asyncio  # noqa: E402

from wchat_py import tui  # noqa: E402
from textual.widgets import TextArea  # noqa: E402
from textual.containers import VerticalScroll, Vertical  # noqa: E402


def _content_children(app):
    """#content 里的消息 Static,按挂载顺序(= 显示顺序)。"""
    return list(app.query_one("#content", VerticalScroll).children)


def _content_text(app):
    from rich.text import Text
    from rich.markdown import Markdown
    out = []
    for c in _content_children(app):
        r = getattr(c, "content", "")
        if isinstance(r, Text):
            out.append(r.plain)
        elif isinstance(r, Markdown):
            out.append(r.markup)
        else:
            out.append(str(r))
    return "\n".join(out)


def _fix_env():
    """清掉可能从外部 shell 漏进来的 auto 状态(否则 #status 会莫名占高,断言假红)。"""
    for k in ("AUTO_MODE", "WCHAT_AUTO_MODE", "WCHAT_AUTO_ASSUME_YES",
              "WCHAT_THEME", "COLORFGBG"):
        os.environ.pop(k, None)


async def run_checks():
    _fix_env()

    def handle_line(text, emit, stream, reason):
        reason("(思考中:先想一想)")
        for ch in ("回答:" + text):
            stream(ch)
        emit("\n[工具] read_file 已完成\n")

    app = tui.make_app(handle_line, banner="banner-head")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()

        # ---- 1) 基线:无重复 widget ----
        print("=== 1. 基线 80×24:输入框贴底、内容区在上、无重复 widget ===")
        inp = app.query_one("#input", TextArea)
        cont = app.query_one("#content", VerticalScroll)
        cbox = app.query_one("#contentbox", Vertical)
        ck("恰好 1 个输入框(TextArea)", len(app.query(TextArea)) == 1, "found %d" % len(app.query(TextArea)))
        ck("恰好 1 个 #content", len(app.query("#content")) == 1)
        ck("恰好 1 个 #contentbox", len(app.query("#contentbox")) == 1)
        ck("有 #status 状态区(1 个)", len(app.query("#status")) == 1)

        W, H = app.screen.size.width, app.screen.size.height
        ck("屏幕 80×24", (W, H) == (80, 24), "%dx%d" % (W, H))

        # 输入行结构:外层 #inputrow(带边框,贴底整宽)内 = 常驻 ❯ 提示符 + 可编辑 TextArea。
        ibox = app.query_one("#inputrow")
        prompt = app.query_one("#prompt")
        ck("有常驻提示符 ❯(#prompt)", str(getattr(prompt, "content", "")) == "❯",
           repr(str(getattr(prompt, "content", ""))))
        ck("提示符 ❯ 在输入框内、左沿", ibox.region.x <= prompt.region.x < inp.region.x,
           "ibox=%r prompt=%r input=%r" % (ibox.region, prompt.region, inp.region))
        ck("输入框 TextArea 在 ❯ 右侧(#prompt 与 #input 同一行)",
           prompt.region.y == inp.region.y, "prompt.y=%d input.y=%d" % (prompt.region.y, inp.region.y))
        ck("输入框内边距 2 格(不再贴边)",
           ibox.styles.padding.left == 2 and ibox.styles.padding.right == 2,
           repr(ibox.styles.padding))
        inp.focus(); await pilot.pause()
        _b_focus = str(ibox.styles.border_top)
        cont.focus(); await pilot.pause()
        _b_blur = str(ibox.styles.border_top)
        inp.focus(); await pilot.pause()
        ck("输入框聚焦边框比未聚焦亮一档(#b8b8b8 vs #9a9a9a)",
           "184" in _b_focus and "154" in _b_blur, repr((_b_focus, _b_blur)))

        # ---- 2) 底部状态行贴底、输入框紧贴其上方、整宽、在内容区之下 ----
        print("=== 2. 底部状态行贴底 + 输入框紧贴其上方(底部工具条不被顶走的回归锁) ===")
        ir = ibox.region
        cr = cont.region
        foot = app.query_one("#footbar")
        ck("底部状态行贴底:region.bottom == 屏幕高", foot.region.bottom == H,
           "footbar.region=%r H=%d" % (foot.region, H))
        ck("输入框紧贴状态行上方(input.bottom == footbar.y)",
           ir.bottom == foot.region.y, "input.bottom=%d footbar.y=%d" % (ir.bottom, foot.region.y))
        ck("输入框整宽:region.x==0 且 width==屏宽", ir.x == 0 and ir.width == W, repr(ir))
        ck("内容区在输入框之上(不重叠)", cr.bottom <= ir.y, "content.bottom=%d input.y=%d" % (cr.bottom, ir.y))
        ck("内容区从屏幕顶部起(region.y==0)", cr.y == 0, repr(cr))

        # ---- 3) 内容区行数/顺序:消息从上往下紧接,不从底部冒 ----
        print("=== 3. 消息从上往下紧接(回复不从底部冒出) ===")
        inp.text = "hello"
        await pilot.press("enter")
        for _ in range(30):
            await pilot.pause()
            await asyncio.sleep(0.02)
        txt = _content_text(app)
        kids = _content_children(app)
        ck("内容区出现回显 ❯ hello", "❯ hello" in txt, repr(txt[-120:]))
        _echo = None
        for _c in kids:
            _cc = getattr(_c, "content", "")
            if getattr(_cc, "plain", str(_cc)).strip() == "❯ hello":
                _echo = _cc
                break
        _echo_styles = ([str(getattr(_echo, "style", ""))]
                        + [str(sp.style) for sp in getattr(_echo, "spans", [])]) if _echo is not None else []
        ck("用户回显不整段反白(no reverse),改用紫色 ❯ 前缀",
           _echo is not None and not any("reverse" in x.lower() for x in _echo_styles)
           and any("bd93f9" in x.lower() for x in _echo_styles), repr(_echo_styles))
        ck("流式答案定稿进内容区", "回答:hello" in txt, repr(txt[-160:]))
        ck("思考段进内容区(带 ▸ 折叠标记)", "▸" in txt, repr(txt[-160:]))
        ck("工具横幅进内容区", "已完成" in txt, repr(txt[-160:]))
        ck("消息子件数 ≥4(回显/思考/答案/工具)", len(kids) >= 4, "n=%d" % len(kids))

        # 布局:顺序堆叠、互不重叠、都在内容区内
        regions = [k.region for k in kids if k.region.height > 0]
        ys = [r.y for r in regions]
        ck("首条消息贴着内容区顶部(region.y ≤ 1,无底部大空白)", bool(ys) and ys[0] <= 1, repr(ys[:3]))
        ck("消息自上而下顺序排列(y 单调不减)", ys == sorted(ys), repr(ys))
        no_overlap = all(regions[i].bottom <= regions[i + 1].y for i in range(len(regions) - 1))
        ck("相邻消息不重叠(上一段底 ≤ 下一段顶)", no_overlap,
           repr([(r.y, r.bottom) for r in regions]))
        ck("所有消息都在内容区内(最后一段底 ≤ 内容区底)",
           bool(regions) and regions[-1].bottom <= cr.bottom, "last.bottom=%d cr.bottom=%d" % (
               regions[-1].bottom if regions else -1, cr.bottom))

        # ---- 5) resize 后无重复 widget、状态行仍贴底、输入框仍在其上 ----
        print("=== 5. resize 一组尺寸:仍单输入框、状态行仍贴底、内容仍在上 ===")
        for (w, h) in ((60, 20), (100, 30), (40, 15), (80, 24), (73, 31)):
            try:
                await pilot.resize_terminal(w, h)
            except Exception as e:
                ck("resize %dx%d 不抛异常" % (w, h), False, repr(e))
                continue
            await pilot.pause()
            i2 = app.query_one("#inputrow").region
            f2 = app.query_one("#footbar").region
            c2 = app.query_one("#content", VerticalScroll).region
            SW, SH = app.screen.size.width, app.screen.size.height
            ck("resize %dx%d:仍恰好 1 输入框" % (w, h), len(app.query(TextArea)) == 1)
            ck("resize %dx%d:仍恰好 1 内容区" % (w, h), len(app.query("#content")) == 1)
            ck("resize %dx%d:状态行贴新底(bottom==%d)" % (w, h, SH), f2.bottom == SH,
               "bottom=%d SH=%d" % (f2.bottom, SH))
            ck("resize %dx%d:输入框紧贴状态行上方" % (w, h), i2.bottom == f2.y,
               "input.bottom=%d footbar.y=%d" % (i2.bottom, f2.y))
            ck("resize %dx%d:输入框整宽(x==0,width==%d)" % (w, h, SW),
               i2.x == 0 and i2.width == SW, repr(i2))
            ck("resize %dx%d:内容区在输入框之上、从顶起" % (w, h),
               c2.y == 0 and c2.bottom <= i2.y, "content=%r input.y=%d" % (c2, i2.y))

        # 回到基线尺寸,便于后面的状态区断言
        try:
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
        except Exception:
            pass

        # ---- 6) 状态区:auto 开时夹在内容区与输入框之间;关时折叠为 0 ----
        print("=== 6. 状态区位置(auto 开:内容区↔输入框之间;关:折叠 0) ===")
        from rich.text import Text as _Text
        st = app.query_one("#status")

        # 6a) auto 关:高度 0
        _fix_env()
        app._last_marker = "__force__"   # 逼它重算
        app._refresh_status()
        await pilot.pause()
        ck("auto 关:状态区高度 == 0(不占空档)", st.region.height == 0, repr(st.region))

        # 6b) auto 开:注入固定标记(不读真实 ~/.ct 状态),高度>0 且夹在中间
        import wchat_py.auto_enable as _ae
        _orig = _ae.marker_text
        try:
            _ae.marker_text = lambda: "⚡ auto=full · 已自动放行 3 次"
            os.environ["AUTO_MODE"] = "full"
            app._last_marker = "__force2__"
            app._refresh_status()
            await pilot.pause()
            sr = st.region
            i3 = app.query_one("#inputrow").region
            c3 = app.query_one("#content", VerticalScroll).region
            ck("auto 开:状态区高度 > 0(常驻可见)", sr.height > 0, repr(sr))
            ck("auto 开:状态区在内容区之下(status.y ≥ 内容区底)", sr.y >= c3.bottom,
               "status.y=%d content.bottom=%d" % (sr.y, c3.bottom))
            ck("auto 开:状态区在输入框之上(status底 ≤ 输入框顶)", sr.bottom <= i3.y,
               "status.bottom=%d input.y=%d" % (sr.bottom, i3.y))
            ck("auto 开:状态区文本含档位标记", "auto=full" in str(getattr(st, "content", "")),
               repr(str(getattr(st, "content", ""))[:80]))
        finally:
            _ae.marker_text = _orig
            _fix_env()
            app._last_marker = None
            app._refresh_status()

        # 6c) 状态行配色 = placeholder 同一灰(#6a6a6a)+ 斜体,且**不被 dim 压暗**。
        # 回归:marker_text() 自带 \033[2m(dim),旧实现 Text.from_ansi 会把 #666666 压成
        # ~#494949,深色终端上几乎看不见(用户实测)。这里用真·ANSI 标记复现,从截图 SVG
        # 读该行实际的 fill/font-style,断言脱离 dim、等于 placeholder 灰。
        import re as _re
        _orig2 = _ae.marker_text
        try:
            _ae.marker_text = lambda: "\x1b[2m⚡ auto=full · 本次会话已自动放行 77 次\x1b[0m"
            os.environ["AUTO_MODE"] = "full"
            app._last_marker = "__force3__"
            app._refresh_status()
            await pilot.pause()
            _svg = app.export_screenshot()
            _classes = {}
            for _m in _re.finditer(r"\.(terminal-\d+-r\d+)\s*\{([^}]*)\}", _svg):
                _classes[_m.group(1)] = _m.group(2).replace("\n", " ").strip()
            _rule = ""
            _mm = _re.search(r'<text class="(terminal-\d+-r\d+)"[^>]*>(?:(?!</text>).)*?auto=full',
                             _svg, _re.S)
            if _mm:
                _rule = _classes.get(_mm.group(1), "")
            ck("auto 标记状态行用弱灰 #7a7a7a(深色主题提亮一档)", "7a7a7a" in _rule, repr(_rule))
            ck("auto 标记状态行斜体(与 placeholder 一致)", "italic" in _rule, repr(_rule))
            ck("auto 标记状态行不被 dim 压暗(非 #494949/#4a4a4a)",
               ("494949" not in _rule and "4a4a4a" not in _rule), repr(_rule))
        finally:
            _ae.marker_text = _orig2
            _fix_env()
            app._last_marker = None
            app._refresh_status()


async def run_welcome_checks():
    """空态欢迎提示:首次进入(banner 空、无历史)时内容区居中显示用法,有内容即收起。

    为什么值得一条闸门:欢迎块是"内容为空"时才出现的**另一套布局**(藏 #content、亮 #welcome),
    任何一处 _mount 忘了收起它,都会让提示压在对话正文上面;反之清屏后不回来又变成大片空白。
    这里用真布局引擎确认:占满内容区、逐行水平居中、与思考文本同档灰+斜体、有内容后收起、清屏后回来。
    """
    import re as _re
    _fix_env()

    def hl(text, emit, stream, reason):
        reason("(思考)")
        for ch in ("回答:" + text):
            stream(ch)
        emit("\n")

    print("=== 7. 空态欢迎提示(首次进入:banner 空、内容为空) ===")
    app = tui.make_app(hl, banner="")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        wel = app.query_one("#welcome")
        cbox = app.query_one("#contentbox", Vertical)
        content = app.query_one("#content", VerticalScroll)
        W, H = app.screen.size.width, app.screen.size.height

        ck("空态:#contentbox 带 .empty 类", cbox.has_class("empty"))
        ck("空态:welcome 可见(display=block)", str(wel.styles.display) == "block", repr(wel.styles.display))
        ck("空态:#content 收起(display=none)", str(content.styles.display) == "none",
           repr(content.styles.display))

        wr = wel.region
        # 三栏布局后 #contentbox 左边可能有目录窄条,内容区不再是整屏宽;
        # 判据改为"welcome 占满内容区(#contentbox)的宽",与三栏解耦。
        cbr = cbox.region
        ck("空态:welcome 占满内容区宽(x==contentbox.x 且 width==contentbox.width)",
           wr.x == cbr.x and wr.width == cbr.width, repr((wr, cbr)))
        ck("空态:welcome 从顶部起且占满内容区高(region.y==0, height>0)",
           wr.y == 0 and wr.height > 0, repr(wr))

        wtxt = getattr(wel, "content", "")
        _wtxt = str(wtxt)
        ck("空态:欢迎只保留标题+副标题两行",
           _wtxt.split("\n") == ["▍ 欢迎使用 WCHAT", "", "开始对话，直接输入问题"],
           repr(_wtxt))
        ck("空态:快捷键/菜单提示已移除,且无重复的『回车发送』",
           all(k not in _wtxt for k in ("命令菜单", "查看帮助", "Ctrl+F", "Ctrl+G",
                                         "选择文件", "粘贴图片", "回车发送",
                                         "[Ctrl", "─────")), repr(_wtxt))
        ck("空态:标题与副标题之间空一行(上下留白拉开)",
           "\n\n" in _wtxt and len(_wtxt.split("\n")) == 3, repr(_wtxt))
        ck("空态:欢迎文案标点统一中文逗号(无旧半角逗号)",
           "问题,按回车" not in _wtxt and "，" in _wtxt, repr(_wtxt))
        _wspans = [str(sp.style) for sp in (getattr(wtxt, "spans", []) or [])]
        ck("空态:▍/标题/副标题分色全部来自当前主题色板",
           any("bd93f9" in x.lower() for x in _wspans)
           and any("e6e6e6" in x.lower() for x in _wspans)
           and any("a0a0a0" in x.lower() for x in _wspans)
           and not any("c0c0c0" in x.lower() for x in _wspans),
           repr(_wspans[:8]))

        # 层级:标题亮色加粗(#d0d0d0),正文次级灰 #8a8a8a 且不斜体(中文斜体易发虚)
        _col = wel.styles.color
        ck("空态:welcome 正文底色=#9a9a9a",
           _col is not None and "154, 154, 154" in str(_col), repr(_col))
        try:
            _ts = wel.styles.text_style
            ck("空态:welcome 正文非斜体(中文保持清晰)",
               "italic" not in str(_ts).lower() and not bool(getattr(_ts, "italic", False)),
               repr(_ts))
        except Exception as _e:
            ck("空态:welcome 正文非斜体(中文保持清晰)", False, repr(_e))
        _svg0 = app.export_screenshot()
        _cls0 = {}
        for _m in _re.finditer(r"\.(terminal-\d+-r\d+)\s*\{([^}]*)\}", _svg0):
            _cls0[_m.group(1)] = _m.group(2).replace("\n", " ")
        _rule0 = ""
        _mm0 = _re.search(
            r'<text class="(terminal-\d+-r\d+)"[^>]*>(?:(?!</text>).)*?欢迎使用',
            _svg0, _re.S)
        if _mm0:
            _rule0 = _cls0.get(_mm0.group(1), "")
        ck("空态:欢迎标题亮色加粗(#e6e6e6 bold)",
           "e6e6e6" in _rule0.lower() and "bold" in _rule0.lower(), repr(_rule0))

        # 两行各自水平居中(对称),而不是整块左对齐;且两行间空一行拉开间距
        _svg = app.export_screenshot()

        def _x(needle):
            _m = _re.search(
                r'<text class="terminal-\d+-r\d+"[^>]*x="([\d.]+)"[^>]*y="[\d.]+"[^>]*>'
                r'(?:(?!</text>).)*?%s' % _re.escape(needle), _svg, _re.S)
            return float(_m.group(1)) if _m else None

        def _y(needle):
            _m = _re.search(
                r'<text class="terminal-\d+-r\d+"[^>]*x="[\d.]+"[^>]*y="([\d.]+)"[^>]*>'
                r'(?:(?!</text>).)*?%s' % _re.escape(needle), _svg, _re.S)
            return float(_m.group(1)) if _m else None

        _x_bar = _x("▍")
        _x_title = _x("欢迎使用")
        _x_sub = _x("开始对话")
        _cell = ((_x_title - _x_bar) / 2.0
                 if (_x_title is not None and _x_bar is not None) else 0.0)
        _vw = W * _cell
        _title_ok = (_x_bar is not None and _cell > 0
                     and abs(_x_bar - (_vw - (_x_bar + 16 * _cell))) <= max(2.0, _cell * 0.5))
        _sub_ok = (_x_sub is not None and _cell > 0
                   and abs(_x_sub - (_vw - (_x_sub + 22 * _cell))) <= max(2.0, _cell * 0.5))
        ck("空态:标题与副标题各自水平居中对称(不是整块左对齐)",
           _title_ok and _sub_ok and _x_sub < _x_bar,
           repr((_x_bar, _x_title, _x_sub, _cell)))
        _y_title = _y("欢迎使用")
        _y_sub = _y("开始对话")
        ck("空态:标题与副标题垂直间距=空一行(不再贴在一起)",
           _y_title is not None and _y_sub is not None
           and (_y_sub - _y_title) >= _cell * 3.5,
           repr((_y_title, _y_sub, _cell)))

        # 提交一条消息 → 欢迎收起、正文进内容区
        inp = app.query_one("#input", TextArea)
        inp.text = "hello"
        await pilot.press("enter")
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if not app._busy and app._live_widget is None:
                break
        await pilot.pause()
        ck("有内容后:.empty 类被移除", not cbox.has_class("empty"))
        ck("有内容后:welcome 收起(display=none)", str(wel.styles.display) == "none", repr(wel.styles.display))
        ck("有内容后:#content 恢复显示(display=block)", str(content.styles.display) == "block",
           repr(content.styles.display))
        ck("有内容后:正文进内容区(回答:hello)", "回答:hello" in _content_text(app),
           repr(_content_text(app)[-80:]))

        # -cl 清屏后回到欢迎空态
        app._clear_content()
        await pilot.pause()
        ck("清屏后:重新显示欢迎(.empty 类回来)", cbox.has_class("empty"))


async def run_hint_style_checks():
    """提示行去 │ 竖线 + 统一成"思考内容灰 + 斜体"。

    回归:旧输出给每行提示加 `\\033[2m│\\033[0m ` 暗色竖线来"模拟次要样式"(cli.inp_msg /
    render.BAR)。TUI 里保留这根竖线既丑又和思考/placeholder 观感不统一,用户要求去掉,改成
    "思考内容颜色 + 斜体"。这里既测单元(_hint_text 去前缀+样式),也测端到端(内容区无 │、
    提示行颜色==思考内容颜色、且斜体),并反向锁:工具框线的 `   │ `(裸竖线)不受影响。
    """
    import re as _re
    _fix_env()

    print("=== 8. 提示行去 │ 竖线 → 思考内容灰 + 斜体 ===")

    # a) 单元:_hint_text 去行首 │ 前缀,整行 dim+italic
    app0 = tui.make_app(lambda *a: None, banner="")
    _ht = app0._hint_text("\x1b[2m│\x1b[0m ✅ 测试提示")
    ck("提示行去掉行首 │", "│" not in _ht.plain, repr(_ht.plain))
    ck("提示行彩色 ✅ 单色化为 ✓(降噪,不再用彩色 emoji)",
       "✓ 测试提示" in _ht.plain.replace("\xa0", " ") and "✅" not in _ht.plain,
       repr(_ht.plain))
    _st = str(_ht.style)
    ck("提示行基础样式=弱灰+italic(不再用终端 dim 压暗,白底可读)",
       "italic" in _st and "dim" not in _st, repr(_ht.style))
    _hm = app0._hint_text("\x1b[2m│\x1b[0m 第一行\n\x1b[2m│\x1b[0m 第二行")
    ck("多行提示每行都去掉 │(第一/第二行都在)",
       "│" not in _hm.plain and "第一行" in _hm.plain and "第二行" in _hm.plain, repr(_hm.plain))
    # 反向锁:工具框线的裸竖线 `   │ `(无 ANSI)不是提示前缀,不被 _hint_text 动到(该路径本就不进 _hint_text,
    # 这里锁正则不匹配它,保证进了也不会被误判)
    ck("裸竖线工具框行不被识别成提示前缀(不误伤)", not tui._HINT_BAR_RE.match("   │ tool out"))

    # b) 端到端:emit 提示 → 内容区无 │、提示在、颜色==思考内容色、斜体
    def hl(text, emit, stream, reason):
        from wchat_py.cli import inp_msg
        reason("思考内容样本")
        inp_msg("✅ 已开启思考模式")
        for ch in "正文":
            stream(ch)
        emit("\n")

    app = tui.make_app(hl, banner="")
    async with app.run_test(size=(70, 20)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if not app._busy and app._live_widget is None:
                break
        await pilot.pause()
        txt = _content_text(app)
        ck("提示进内容区(✓ 已开启思考模式,单色无 ✅)", "已开启思考模式" in txt
           and "✓" in txt and "✅" not in txt, repr(txt[-120:]))
        ck("内容区不再出现提示竖线 │", "│" not in txt, repr(txt))

        _svg = app.export_screenshot()
        _cls = {}
        for _m in _re.finditer(r"\.(terminal-\d+-r\d+)\s*\{([^}]*)\}", _svg):
            _cls[_m.group(1)] = _m.group(2)

        def _style_of(needle):
            _mm = _re.search(
                r'<text class="(terminal-\d+-r\d+)"[^>]*>(?:(?!</text>).)*?%s' % _re.escape(needle),
                _svg, _re.S)
            return _cls.get(_mm.group(1), "") if _mm else ""

        def _fill(rule):
            _f = _re.search(r"fill:\s*(#[0-9a-fA-F]+)", rule)
            return _f.group(1).lower() if _f else None

        _hint_rule = _style_of("已开启思考模式")
        _reason_rule = _style_of("思考内容样本")
        ck("提示行颜色与思考内容一致",
           _fill(_hint_rule) is not None and _fill(_hint_rule) == _fill(_reason_rule),
           "hint=%r reason=%r" % (_hint_rule, _reason_rule))
        ck("提示行斜体(思考内容本身不强制斜体,提示行加斜体)", "italic" in _hint_rule, repr(_hint_rule))

    # c) 连续 ✓ 确认类提示折叠:折叠显示最新一条 + 另 N 条;点击展开看全部
    app2 = tui.make_app(lambda *a: None, banner="")
    async with app2.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        for _ln in ("✅ 已切换到 pro 模型 (x)",
                    "✅ 已关闭思考模式 (off)",
                    "✅ 思考强度已设为 max"):
            app2._q.put(("log", "\x1b[2m│\x1b[0m " + _ln, None))
        app2._drain()
        await pilot.pause()
        await pilot.pause()
        _gtxt = _content_text(app2)
        ck("连续 ✓ 系统提示折叠成最新一条 + 另 N 条",
           "思考强度已设为 max" in _gtxt and "另 2 条" in _gtxt
           and "已切换到 pro 模型" not in _gtxt, repr(_gtxt[-120:]))
        _grp = app2.query_one(".hintgroup")
        ck("多条提示的摘要控件可点击(.hintgroup.multi)", _grp.has_class("multi"))
        await pilot.click(".hintgroup")
        await pilot.pause()
        _gtxt2 = _content_text(app2)
        ck("点摘要展开后显示全部 3 条提示与标题",
           "系统提示 · 3 条" in _gtxt2 and "已切换到 pro 模型" in _gtxt2
           and "已关闭思考模式" in _gtxt2 and "思考强度已设为 max" in _gtxt2,
           repr(_gtxt2[-180:]))


async def run_workdir_checks():
    """输入框上方「工作目录栏」:常驻可见、贴输入框上方、可点击弹三选项菜单(复制路径 /
    在文件管理器打开 / 更换工作目录),且不破坏既有布局(输入框仍贴底、状态区仍折叠)。

    回归价值:这一栏若高度错、被顶到内容区里、或点击没反应,用户就找不到当前工作目录、
    也换不了。用真布局引擎 + Pilot 点击钉死:①存在且贴输入框上方;②点了真弹菜单;
    ③「显示完整路径」展开成全路径(带 .full 类,允许折行);④复制真写进剪贴板;
    ⑤Finder 动作真拿到全路径;⑥auto 关时状态区仍折叠为 0(本栏不占状态区高度)。
    """
    _fix_env()
    import wchat_py.tui as _t

    _saved_wr = os.environ.get("WORK_ROOT")
    # 造一个"在 home 下"的工作目录,验证折叠成 ~(显示不必真实存在,realpath 照样能算)
    _wd = os.path.join(os.path.expanduser("~"), "wchat-wd-visual-test")
    os.environ["WORK_ROOT"] = _wd

    # 记录 Finder 打开的真实入参(不真弹 Finder)
    _calls = []
    _orig_open = _t._open_path_in_file_manager
    _t._open_path_in_file_manager = lambda p: (_calls.append(p), (True, "ok"))[1]
    try:
        app = _t.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            print("=== 9. 工作目录标题:嵌在输入框上边框 / 点击弹菜单 / 三动作 ===")
            inp = app.query_one("#inputrow")
            cont = app.query_one("#content", VerticalScroll)
            W = app.screen.size.width
            _full = os.path.realpath(_wd)
            _bt = app._workdir_bar_text()
            _txt = getattr(_bt, "plain", str(_bt))
            _title = str(getattr(inp, "border_title", "") or "").replace("\xa0", " ")

            ck("工作目录标题用 border_title 嵌在输入框上边框(不再有额外子行)",
               bool(_txt) and bool(_title) and len(app.query("#workdirbar")) == 0,
               repr((_txt, _title)))
            ck("工作目录标题用纯路径(去掉彩色 📁 emoji,📎 为输入区唯一功能图标)",
               "📁" not in _title and _wd.split(os.sep)[-1] in _title, repr(_title))
            # home 下 → 折叠成 ~ 开头(不显示完整 /Users/...)
            ck("home 下的路径折叠成 ~ 开头", _title.find("~") != -1
               and "/Users/" not in _title and _wd.split(os.sep)[-1] in _title, repr(_title))

            # 布局(方案 A 第一种 + 呼吸空间):上边框标题与输入行之间留 1 行内边距,
            # 上边框整体上移一格、输入行仍贴底。
            line = inp.query_one("#inputline")
            ck("输入框为 4 行整体框(上边框标题 / 空一行的呼吸区 / 输入行 / 下边框)",
               inp.region.height == 4 and line.region.y == inp.region.y + 2
               and inp.styles.padding.top == 1,
               "inp=%r line=%r pad=%r" % (inp.region, line.region, inp.styles.padding))
            ck("输入框在内容区之下(框顶 ≥ 内容区底)", inp.region.y >= cont.region.bottom,
               "inp.y=%d content.bottom=%d" % (inp.region.y, cont.region.bottom))

            # auto 关:状态区仍折叠为 0(标题在上边框,不占状态区高度)
            app._last_marker = "__force__"
            app._refresh_status()
            await pilot.pause()
            ck("auto 关:状态区仍折叠为 0(工作目录标题不占状态区高度)",
               app.query_one("#status").region.height == 0)

            # 标题 hover 变紫;点击框内输入行不误弹菜单;点击上边框标题弹菜单
            await pilot.hover("#inputrow", offset=(4, 0)); await pilot.pause()
            ck("鼠标移到上边框标题 → 标题变紫",
               "189" in str(inp.styles.border_title_color),
               repr(inp.styles.border_title_color))
            await pilot.hover("#inputrow", offset=(4, 2)); await pilot.pause()
            ck("鼠标移到输入行 → 标题恢复默认亮灰(#b8b8b8)",
               "184" in str(inp.styles.border_title_color),
               repr(inp.styles.border_title_color))
            await pilot.click("#inputrow", offset=(2, 2)); await pilot.pause()
            ck("点击框内输入行不会误弹工作目录菜单",
               len(app.screen_stack) == 1, repr([type(s).__name__ for s in app.screen_stack]))
            ck("点击前无弹窗(仅 1 层 screen)", len(app.screen_stack) == 1)
            await pilot.click("#inputrow", offset=(3, 0))
            await pilot.pause()
            _tops = [type(s).__name__ for s in app.screen_stack]
            ck("点击上边框工作目录标题 → 弹出 WorkdirMenuModal", len(app.screen_stack) == 2
               and "WorkdirMenuModal" in _tops, repr(_tops))
            _wsc = app.screen
            _wt = _wsc.query_one(".title").content
            _wtxt = getattr(_wt, "plain", str(_wt))
            ck("工作目录弹窗:紫 ▍标题 + 内分隔线 + 底部提示(不再单薄空框)",
               "工作目录" in _wtxt and "▍" in _wtxt
               and len(_wsc.query(".dlgdivider")) >= 2
               and len(_wsc.query(".dlgfoot")) == 1,
               repr(_wtxt))
            _wp = _wsc.query_one(".path")
            ck("工作目录弹窗:路径亮色加粗非斜体",
               "224, 224, 224" in str(_wp.styles.color)
               and "italic" not in str(_wp.styles.text_style).lower(),
               repr((_wp.styles.color, _wp.styles.text_style)))
            _a1 = _wsc.query_one("#filemgr")
            _a2 = _wsc.query_one("#change")
            _a1t = getattr(_a1.content, "plain", str(_a1.content))
            _a2t = getattr(_a2.content, "plain", str(_a2.content))
            ck("工作目录弹窗:两个全宽动作行(▸ + 右侧 o/d,非并排方框)",
               _a1t.startswith("▸") and _a1t.rstrip().endswith("o")
               and _a2t.startswith("▸") and _a2t.rstrip().endswith("d")
               and _a1.region.width == _a2.region.width == _wsc.query_one(".dialog").region.width - 6,
               repr((_a1t, _a2t, _a1.region, _a2.region)))

            # 菜单只有两项:在文件管理器打开 / 更换工作目录;且不再有 复制路径/显示完整路径
            ck("菜单有「在文件管理器打开」按钮", len(app.screen.query("#filemgr")) == 1)
            ck("菜单有「更换工作目录」按钮", len(app.screen.query("#change")) == 1)
            ck("菜单已移除「复制路径」按钮", len(app.screen.query("#copy")) == 0)
            ck("菜单已移除「显示完整路径」按钮", len(app.screen.query("#show")) == 0)

            # 「在文件管理器打开」:动作拿到全路径(平台中立:mac/Linux/WSL 都走它)
            await pilot.click("#filemgr")
            await pilot.pause()
            ck("「在文件管理器打开」拿到全路径", _calls and _calls[-1] == _full, repr(_calls))
            ck("「在文件管理器打开」后弹窗关闭", len(app.screen_stack) == 1, repr(_tops))

            # Esc:打开后 Esc 关闭
            await pilot.click("#inputrow", offset=(3, 0))
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            ck("Esc 关闭工作目录菜单", len(app.screen_stack) == 1)
    finally:
        _t._open_path_in_file_manager = _orig_open
        if _saved_wr is None:
            os.environ.pop("WORK_ROOT", None)
        else:
            os.environ["WORK_ROOT"] = _saved_wr


async def run_workdir_switch_checks():
    """第二版:真正切换工作目录。钉死:
    ①合法性校验(拒 /、~、系统目录、他人家目录;允许 /tmp 与家目录子目录);
    ②auto 下禁止切换(拦截 + 提示,WORK_ROOT/cwd/回调都不动);
    ③非 auto:经菜单「更换工作目录」→ chdir + WORK_ROOT + 回调 + 工作目录栏一起变;
    ④`/cd <路径>` 直接切;⑤非法路径被拒、不切。"""
    _fix_env()
    import shutil as _sh
    import tempfile as _tf
    import wchat_py.tui as _t
    import wchat_py.repl as _repl

    # ---- ① 纯函数:合法性校验 ----
    print("=== 10. 工作目录切换:合法性校验 ===")
    home = os.path.realpath(os.path.expanduser("~"))
    for bad in ("/", "/usr", "/etc", "/var", "/bin", "/sbin", home, "/nonexistent-xyz-123"):
        ok, _why = _t._validate_workdir(bad)
        ck("拒绝工作目录 %s" % bad, not ok, repr(_why))
    ok_file, _ = _t._validate_workdir(os.path.abspath(__file__))
    ck("拒绝把文件当工作目录", not ok_file)
    _tgt = _tf.mkdtemp(dir="/tmp")
    _tgt2 = _tf.mkdtemp(dir="/tmp")
    ok_tmp, real_tmp = _t._validate_workdir(_tgt)
    ck("允许 /tmp 下的真实目录", ok_tmp and real_tmp == os.path.realpath(_tgt), repr(real_tmp))
    ok_repo, _ = _t._validate_workdir(REPO)
    ck("允许家目录内的项目子目录(repo)", ok_repo)

    # ---- ②③④⑤ 走真 app ----
    _saved = {"cwd": os.getcwd(),
              "WORK_ROOT": os.environ.get("WORK_ROOT"),
              "AUTO_MODE": os.environ.get("AUTO_MODE"),
              "WCHAT_AUTO_MODE": os.environ.get("WCHAT_AUTO_MODE")}
    _orig_pick = _repl._pick_dir
    _picked = {"v": _tgt}
    _repl._pick_dir = lambda default=None: _picked["v"]
    _changed = []
    _origin = REPO
    try:
        os.environ["WORK_ROOT"] = _origin
        for _k in ("AUTO_MODE", "WCHAT_AUTO_MODE"):
            os.environ.pop(_k, None)
        app = _t.make_app(lambda *a: None, banner="",
                          on_workdir_change=lambda r: _changed.append(r))
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            frame = app.query_one("#inputrow")

            # ② auto 下禁止
            print("=== 11. auto 下禁止更换工作目录 ===")
            os.environ["AUTO_MODE"] = "full"
            os.environ["WCHAT_AUTO_MODE"] = "full"
            _changed.clear()
            await pilot.click("#inputrow", offset=(3, 0)); await pilot.pause()
            await pilot.click("#change"); await pilot.pause()
            ck("auto 下切换被拦:WORK_ROOT 未变", os.environ.get("WORK_ROOT") == _origin,
               os.environ.get("WORK_ROOT"))
            ck("auto 下切换被拦:回调未触发", not _changed, repr(_changed))
            ck("auto 下切换被拦:cwd 未变", os.getcwd() == _saved["cwd"], os.getcwd())
            _txt = _content_text(app)
            ck("auto 下切换被拦:给出提示(含 auto/不能更换)",
               "auto" in _txt and "不能更换" in _txt, repr(_txt[-140:]))
            for _k in ("AUTO_MODE", "WCHAT_AUTO_MODE"):
                os.environ.pop(_k, None)
            app._last_marker = "__force__"; app._refresh_status(); await pilot.pause()

            # ③ 非 auto:菜单「更换工作目录」→ 切到 /tmp 目标
            print("=== 12. 非 auto:切换工作目录(菜单→选择器) ===")
            _changed.clear()
            _picked["v"] = _tgt
            await pilot.click("#inputrow", offset=(3, 0)); await pilot.pause()
            await pilot.click("#change"); await pilot.pause()
            ck("切换后 cwd 变为目标", os.getcwd() == os.path.realpath(_tgt), os.getcwd())
            ck("切换后 WORK_ROOT 变为目标", os.environ.get("WORK_ROOT") == os.path.realpath(_tgt),
               os.environ.get("WORK_ROOT"))
            ck("切换后调用 on_workdir_change 回调",
               _changed and _changed[-1] == os.path.realpath(_tgt), repr(_changed))
            _new_title = str(getattr(frame, "border_title", "") or "").replace("\xa0", " ")
            ck("切换后工作目录标题显示新目录",
               _t._pretty_path(os.path.realpath(_tgt)) in _new_title,
               repr(_new_title))

            # ④ /cd <路径> 直接切
            print("=== 13. /cd <路径> 直接切换 ===")
            _changed.clear()
            app._handle_line_text("/cd " + _tgt2)
            await pilot.pause()
            ck("/cd <路径>:cwd 变为目标", os.getcwd() == os.path.realpath(_tgt2), os.getcwd())
            ck("/cd <路径>:WORK_ROOT 变为目标", os.environ.get("WORK_ROOT") == os.path.realpath(_tgt2),
               os.environ.get("WORK_ROOT"))
            ck("/cd <路径>:回调触发", _changed and _changed[-1] == os.path.realpath(_tgt2), repr(_changed))

            # ⑤ /cd 非法路径被拒
            print("=== 14. /cd 非法路径被拒 ===")
            _before = os.environ.get("WORK_ROOT")
            _changed.clear()
            app._handle_line_text("/cd /etc")
            await pilot.pause()
            ck("/cd /etc 被拒:WORK_ROOT 不变", os.environ.get("WORK_ROOT") == _before,
               os.environ.get("WORK_ROOT"))
            ck("/cd /etc 被拒:回调未触发", not _changed)
            ck("/cd /etc 被拒:给出提示", "无法切换工作目录" in _content_text(app),
               repr(_content_text(app)[-140:]))
    finally:
        _repl._pick_dir = _orig_pick
        try:
            os.chdir(_saved["cwd"])
        except Exception:
            pass
        for _k in ("WORK_ROOT", "AUTO_MODE", "WCHAT_AUTO_MODE"):
            if _saved[_k] is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _saved[_k]
        for _d in (_tgt, _tgt2):
            try:
                _sh.rmtree(_d, ignore_errors=True)
            except Exception:
                pass


def run_modal_style_checks():
    """所有弹窗统一设计语言:更亮的卡片边框(round #a8a8a8)、80% 遮罩、紫色 ▍标题、
    内分隔线、底部提示;工作目录菜单改为全宽动作行(.modalaction)而非小方框按钮。
    曾试过用单边 outline 模拟投影会渲染成断开矩形(Textual 8.x 无 box-shadow),已弃用。"""
    import re as _re
    print("=== 15. 弹窗统一外壳(round #a8a8a8)+ 遮罩 80% + 动作行样式 ===")
    css = tui.make_app(lambda *a: None, banner="").CSS
    modals = ["ConfirmModal", "InputModal", "HistoryPickModal", "WorkdirMenuModal", "PickModal"]
    for m in modals:
        _mm = _re.search(r"%s\s+\.dialog\s*\{([^}]*)\}" % m, css)
        _body = _mm.group(1) if _mm else ""
        ck("%s .dialog 用更亮的卡片边框 round #a8a8a8 + 深色浮面 #262a31" % m,
           "border: round #a8a8a8" in _body and "padding: 1 2" in _body
           and "background: #262a31" in _body, repr(_body[:200]))
        _back = _re.search(r"%s\s*\{([^}]*)\}" % m, css)
        _bb = _back.group(1) if _back else ""
        ck("%s 背幕遮罩加深到 80%%" % m, "background: $background 80%" in _bb, repr(_bb[:100]))
    # 弃用 outline 模拟阴影(会渲染成断开矩形),不许残留
    ck("无 outline 模拟阴影残留(会渲染成断开矩形)", "outline-right" not in css and "outline-bottom" not in css)
    # 不再残留旧边框色(用户要求统一)
    ck("无弹窗残留 $warning 边框", "border: round $warning" not in css)
    ck("无弹窗残留 thick $accent 边框", "border: thick $accent" not in css)
    # 工作目录菜单:动作行(全宽列表,不是并排小方框);hover 变紫、不铺背景块
    _b = _re.search(r"\.modalaction\s*\{([^}]*)\}", css)
    _bb = _b.group(1) if _b else ""
    ck("动作行:浅灰文字(#d0d0d0)+ 整行可点", "color: #d0d0d0" in _bb
       and "pointer: pointer" in _bb, repr(_bb[:140]))
    ck("动作行:不铺实心背景色块", "background" not in _bb, repr(_bb[:140]))
    _f = _re.search(r"\.modalaction:hover\s*\{([^}]*)\}", css)
    _ff = _f.group(1) if _f else ""
    ck("动作行 hover 变紫(#bd93f9)", "#bd93f9" in _ff, repr(_ff[:140]))
    _wp = _re.search(r"WorkdirMenuModal\s+\.path\s*\{([^}]*)\}", css)
    _wpb = _wp.group(1) if _wp else ""
    ck("工作目录路径:亮色加粗(#e0e0e0)、非斜体", "#e0e0e0" in _wpb
       and "bold" in _wpb and "italic" not in _wpb, repr(_wpb[:140]))
    ck("弹窗公共外壳:紫色标题 ▍ + 分隔线 + 底部提示 CSS 均在",
       ".dlgdivider" in css and ".dlgfoot" in css and ".dlgdesc" in css)

    # ---- 厂商/model 弹窗:选中(紫)与 hover(蓝)必须是**两种颜色**,且 hover 不改高亮 ----
    _hv = _re.search(r"PickModal\s+#picklist\s*>\s*\.option-list--option-hover\s*\{([^}]*)\}", css)
    _hvb = _hv.group(1) if _hv else ""
    _hl = _re.search(r"PickModal\s+#picklist\s*>\s*\.option-list--option-highlighted\s*\{([^}]*)\}", css)
    _hlb = _hl.group(1) if _hl else ""
    ck("hover 用蓝色 #61afef(与选中的紫区分)", "#61afef" in _hvb, repr(_hvb[:140]))
    ck("hover 不用下划线(用户明确要求)", "underline" not in _hvb, repr(_hvb[:140]))
    ck("hover 背景透明(实心背景黑白终端会翻车)", "background: transparent" in _hvb, repr(_hvb[:140]))
    ck("选中仍是紫色 #bd93f9", "#bd93f9" in _hlb, repr(_hlb[:140]))
    ck("hover 色 != 选中色(两件事不能一个颜色)",
       "#61afef" in _hvb and "#bd93f9" not in _hvb, repr(_hvb[:140]))


async def run_plus_button_checks():
    """输入框最左「+」附件按钮 + 多选文件(与 Ctrl-F 同套):
    ①#plusbtn 存在且在输入行最左(❯ 与输入框左侧);
    ②点击 + → 弹多选 → 选中的多个文件各插一行占位;
    ③同批次重复路径只插一次(去重);已在输入框里的路径不重复插;
    ④插完回焦输入框;
    ⑤Ctrl-F(ctrl+f)走同一多选逻辑,也能一次插多个。"""
    _fix_env()
    import os as _os
    import tempfile as _tf
    import wchat_py.repl as _repl
    import wchat_py.tui as _t

    # 造测试文件:一个图片(.png)一个文本(.txt)
    _d = _tf.mkdtemp()
    _img = _os.path.join(_d, "a.png"); open(_img, "wb").write(b"\x89PNG\r\n\x1a\n")
    _txt = _os.path.join(_d, "b.txt"); open(_txt, "w").write("hello")
    _ph_img = _repl._file_placeholder(_img)
    _ph_txt = _repl._file_placeholder(_txt)

    _saved_wr = _os.environ.get("WORK_ROOT")
    _os.environ.setdefault("WORK_ROOT", _os.getcwd())
    _orig = _repl._pick_files
    try:
        _repl._pick_files = lambda: [_img, _txt, _img]   # 含重复,验证去重
        app = _t.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            print("=== 16. 输入框左侧「+」附件按钮 + 多选(与 Ctrl-F 同套) ===")
            inp = app.query_one("#input", TextArea)
            ibox = app.query_one("#inputrow").region
            prompt = app.query_one("#prompt")
            plus = app.query_one("#plusbtn")

            # ① 存在且最左
            ck("有 #plusbtn 按钮(1 个)", len(app.query("#plusbtn")) == 1)
            ck("#plusbtn 符号为单色 +(与 ▍/❯/▸ 同一套字形,不用彩色 emoji)",
               str(getattr(plus, "content", "")).strip() == "+",
               repr(str(getattr(plus, "content", ""))))
            ck("#plusbtn 默认色走主题映射(深色 #d0d0d0,不是固定白/emoji 彩色)",
               "208, 208, 208" in str(plus.styles.color), repr(plus.styles.color))
            ck("#plusbtn 是输入行内容区最左(≥输入行左沿、且 < ❯)",
               ibox.x <= plus.region.x < prompt.region.x,
               "plus=%r ibox.x=%d prompt.x=%d" % (plus.region, ibox.x, prompt.region.x))
            ck("#plusbtn 在 ❯ 左侧", plus.region.x < prompt.region.x,
               "plus.x=%d prompt.x=%d" % (plus.region.x, prompt.region.x))
            ck("#plusbtn 在输入框左侧", plus.region.x < inp.region.x,
               "plus.x=%d input.x=%d" % (plus.region.x, inp.region.x))
            ck("#plusbtn 保留固定 3 格点击热区(emoji 宽度差异由热区兜底)",
               plus.region.width == 3, repr(plus.region))

            # ②③④ 点击 + → 图片保留文本占位 + 同步缩略图栏;文本仍插占位行;去重;回焦
            inp.text = ""
            await pilot.click("#plusbtn")
            for _ in range(20):
                await pilot.pause(); await asyncio.sleep(0.01)
            _t1 = inp.text
            _atts1 = list(app._attachments or [])
            _v1 = _t1.replace("\u200b", "")
            ck("点击 + 图片显示短占位📋 [图1] 文件名(路径隐藏)并同步缩略图 tile",
               len(_atts1) == 1 and "📋 [图1] a.png" in _v1
               and _img not in _t1 and _img not in _v1
               and len(app.query(".att-tile")) == 1, repr((_atts1, _t1)))
            ck("点击 + 插入文本短占位行(📋 [文件1] b.txt,路径隐藏)",
               ("📋 [文件1] " + _os.path.basename(_txt)) in _v1 and _txt not in _t1,
               repr(_t1))
            ck("同批重复图片去重(短占位/附件列表各 1 条)",
               len(_atts1) == 1 and _v1.count("a.png") == 1, repr((_atts1, _t1)))
            ck("插完回焦输入框", inp.has_focus, "focused=%r" % (getattr(app.focused, "id", None),))

            # ③再点一次(同一批)→ 图片与文本都已存在 → 不新增
            _before = inp.text
            _before_atts = len(app._attachments)
            await pilot.click("#plusbtn")
            for _ in range(20):
                await pilot.pause(); await asyncio.sleep(0.01)
            ck("已在输入框/附件栏的路径不重复插(再点一次不新增)",
               inp.text == _before and len(app._attachments) == _before_atts,
               repr((inp.text, app._attachments)))

            # ⑤ Ctrl-F 同套多选(先清掉附件栏验证重新添加)
            inp.text = ""
            app._clear_attachments()
            await pilot.pause()
            _repl._pick_files = lambda: [_img, _txt]
            inp.focus()
            await pilot.press("ctrl+f")
            for _ in range(20):
                await pilot.pause(); await asyncio.sleep(0.01)
            _t2 = inp.text
            _v2 = _t2.replace("\u200b", "")
            ck("Ctrl-F 多选:图片显示短占位📋 [图1] a.png(路径隐藏)并同步缩略图",
               len(app._attachments) == 1 and "📋 [图1] a.png" in _v2
               and _img not in _v2 and _img not in _t2
               and len(app.query(".att-tile")) == 1, repr((app._attachments, _t2)))
            ck("Ctrl-F 多选:文本短占位插入",
               ("📋 [文件1] " + _os.path.basename(_txt)) in _v2 and _txt not in _t2,
               repr(_t2))
    finally:
        _repl._pick_files = _orig
        if _saved_wr is None:
            _os.environ.pop("WORK_ROOT", None)
        else:
            _os.environ["WORK_ROOT"] = _saved_wr
        import shutil as _sh
        _sh.rmtree(_d, ignore_errors=True)


async def run_git_branch_checks():
    """工作目录栏 git 分支:显示 `git:<分支>` 整行同一档灰(不抢注意力);checkout 后轮询动态更新;非仓库不显示。"""
    import subprocess as _sp
    import tempfile as _tf
    import shutil as _sh
    _fix_env()
    tmp = os.path.realpath(_tf.mkdtemp(prefix="wchat_gitbranch_"))
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    def _g(*a):
        return _sp.run(["git", "-C", tmp, *a], capture_output=True, text=True, env=env)
    import wchat_py.tui as _t
    _old_wr = os.environ.get("WORK_ROOT")
    try:
        _g("init", "-q")
        _g("checkout", "-q", "-b", "feature/abc/efg")
        open(os.path.join(tmp, "a.txt"), "w").write("a\n")
        _g("add", "a.txt")
        _g("commit", "-q", "-m", "init")
        os.environ["WORK_ROOT"] = tmp
        print("=== 17. 工作目录栏 git 分支显示 + 动态刷新 ===")
        app = _t.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            frame = app.query_one("#inputrow")
            _txt = app._workdir_bar_text()
            _plain = getattr(_txt, "plain", str(_txt))
            _title = str(getattr(frame, "border_title", "") or "").replace("\xa0", " ")
            ck("工作目录标题显示 git:<分支>",
               "git:feature/abc/efg" in _plain and "git:feature/abc/efg" in _title
               and "git(" not in _plain, repr((_plain, _title)))
            _spans = list(getattr(_txt, "spans", []) or [])
            _red = ["%s|%s" % (_plain[sp.start:sp.end], sp.style) for sp in _spans
                    if "red" in str(sp.style).lower()]
            ck("分支名不再用红色抢视觉焦点(整行统一灰,hover 才变紫)",
               not _red, repr(_red or _plain))
            ck("分支显示后输入框仍 4 行(标题上边框+呼吸行+输入行+下边框)",
               frame.region.height == 4, repr(frame.region))
            # 外部切换分支 → 轮询动态刷新
            _g("checkout", "-q", "-b", "feature/next/branch")
            got = ""
            for _ in range(30):
                app._git_poll_tick()
                await asyncio.sleep(0.05)
                await pilot.pause()
                got = str(getattr(frame, "border_title", "") or "").replace("\xa0", " ")
                if "git:feature/next/branch" in got:
                    break
            ck("git checkout 后工作目录栏分支动态变为新分支",
               "git:feature/next/branch" in got and "feature/abc/efg" not in got, repr(got))
            # detached HEAD 用短 commit
            _g("checkout", "-q", "--detach", "HEAD")
            sha = _sp.run(["git", "-C", tmp, "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
            got2 = ""
            for _ in range(30):
                app._git_poll_tick()
                await asyncio.sleep(0.05)
                await pilot.pause()
                got2 = str(getattr(frame, "border_title", "") or "").replace("\xa0", " ")
                if ("git:%s" % sha) in got2:
                    break
            ck("detached HEAD 显示 git:<短commit>", bool(sha) and ("git:%s" % sha) in got2,
               repr(got2))
            # 非 git 目录不显示 git:
            tmp2 = os.path.realpath(_tf.mkdtemp(prefix="wchat_nogit_"))
            try:
                os.environ["WORK_ROOT"] = tmp2
                app._refresh_workdir()
                await pilot.pause()
                _plain2 = str(getattr(frame, "border_title", "") or "").replace("\xa0", " ")
                ck("非 git 仓库不显示 git:", "git:" not in _plain2, repr(_plain2))
            finally:
                _sh.rmtree(tmp2, ignore_errors=True)
    finally:
        if _old_wr is None:
            os.environ.pop("WORK_ROOT", None)
        else:
            os.environ["WORK_ROOT"] = _old_wr
        _sh.rmtree(tmp, ignore_errors=True)


async def run_footer_fit_checks():
    """底部状态行宽屏/80/60 列自适应:信息不重叠、不裁切;effort 独立展示;resize 即刷新。"""
    import time as _time
    _fix_env()
    print("=== 18. 底部状态行自适应:宽屏全标签 / 80 列缩写 / 60 列截断 model,不重叠 ===")
    _keys = ("FLASH_MODEL", "WCHAT_MODEL", "WCHAT_THINKING", "WCHAT_REASONING_EFFORT",
             "TOKEN_THRESHOLD", "WCHAT_LAST_PROMPT_TOKENS", "WCHAT_NO_SETUP")
    _saved = {k: os.environ.get(k) for k in _keys}
    try:
        os.environ["WCHAT_NO_SETUP"] = "1"
        os.environ["FLASH_MODEL"] = "deepseek-v4.1-flash"
        os.environ.pop("WCHAT_MODEL", None)
        os.environ["WCHAT_THINKING"] = "enabled"
        os.environ["WCHAT_REASONING_EFFORT"] = "default"
        os.environ["TOKEN_THRESHOLD"] = "750000"
        os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "375000"
        from wchat_py.render import display_width as _dw
        from textual.widgets import Static as _Static

        def _txt(app, wid):
            w = app.query_one("#" + wid, _Static)
            r = getattr(w, "content", "")
            return getattr(r, "plain", str(r))

        def _layout_ok(app, width, label):
            ids = ["foot_vendor", "foot_model", "foot_think",
                   "foot_effort", "foot_token"]
            items = []
            for i in ids:
                w = app.query_one("#" + i)
                r = w.region
                t = _txt(app, i)
                items.append((i, r, t))
            items.sort(key=lambda x: x[1].x)
            ok_in = all(r.x >= 0 and r.right <= width and r.y == items[0][1].y for _, r, _ in items)
            ok_overlap = all(items[k][1].right <= items[k + 1][1].x for k in range(len(items) - 1))
            ok_clip = True
            for i, r, t in items:
                # 文本本身宽度 + 控件内边距(padding)不得超出布局区;分隔符由独立
                # .footsep(宽 3)承担,think/effort/token 自身已不再带左右 padding。
                need = _dw(t) + (2 if i in ("foot_think", "foot_effort") else (1 if i == "foot_token" else 0))
                if i in ("foot_think", "foot_effort", "foot_token"):
                    need = _dw(t)
                if need > r.width:
                    ok_clip = False
            ck("%s:各段同一行且在屏内/互不重叠/文本不裁切" % label,
               ok_in and ok_overlap and ok_clip,
               repr([(i, (r.x, r.y, r.width), t) for i, r, t in items]))
            return items

        app = tui.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()

            async def _settle():
                for _ in range(5):
                    await pilot.pause(); await asyncio.sleep(0.04)
                await pilot.pause()

            # 120 列:完整标签 + 完整 token 文案
            ck("120 列完整显示厂商标签", _txt(app, "foot_vendor").startswith("厂商: "),
               repr(_txt(app, "foot_vendor")))
            ck("120 列完整显示 model 标签",
               _txt(app, "foot_model") == "model: deepseek-v4.1-flash ▾",
               repr(_txt(app, "foot_model")))
            ck("120 列 think 独立展示 think: on", _txt(app, "foot_think") == "think: on",
               repr(_txt(app, "foot_think")))
            ck("120 列独立显示 effort: default ▾",
               _txt(app, "foot_effort") == "effort: default ▾", repr(_txt(app, "foot_effort")))
            ck("120 列完整 token 文案(紧凑 k 单位)",
               _txt(app, "foot_token") == "token: 375k/750k (50%)",
               repr(_txt(app, "foot_token")))
            _layout_ok(app, 120, "120 列")

            # 100 列:紧凑 token 仍能放下 `token:` 前缀;厂商/model/effort 完整标签保留
            await pilot.resize_terminal(100, 30)
            await _settle()
            ck("100 列:完整保留厂商/model/effort 标签,token 省前缀避免重叠",
               _txt(app, "foot_effort") == "effort: default ▾"
               and _txt(app, "foot_model") == "model: deepseek-v4.1-flash ▾"
               and _txt(app, "foot_vendor").startswith("厂商: ")
               and _txt(app, "foot_token") == "375k/750k (50%)", repr((
                   _txt(app, "foot_vendor"), _txt(app, "foot_model"),
                   _txt(app, "foot_effort"), _txt(app, "foot_token"))))
            _layout_ok(app, 100, "100 列")

            # 80 列:缩写成值+▾ 与 k-token;不重叠、不裁切(旧固定阈值 78 下这里会叠字)
            await pilot.resize_terminal(80, 30)
            await _settle()
            ck("80 列自动缩写厂商标签", _txt(app, "foot_vendor").endswith(" ▾")
               and not _txt(app, "foot_vendor").startswith("厂商:"), repr(_txt(app, "foot_vendor")))
            ck("80 列 model 名仍完整且不带 model: 前缀",
               _txt(app, "foot_model") == "deepseek-v4.1-flash ▾",
               repr(_txt(app, "foot_model")))
            ck("80 列 thinking 仍独立可见", _txt(app, "foot_think") == "think: on",
               repr(_txt(app, "foot_think")))
            ck("80 列 effort 缩写为 eff: default ▾",
               _txt(app, "foot_effort") == "eff: default ▾", repr(_txt(app, "foot_effort")))
            ck("80 列 token 缩写为 k 单位",
               _txt(app, "foot_token") == "375k/750k (50%)", repr(_txt(app, "foot_token")))
            _layout_ok(app, 80, "80 列")

            # 60 列:仍放不下时截断 model 名但保留 ▾ 与全部其他段,仍不重叠
            await pilot.resize_terminal(60, 30)
            await _settle()
            _mtxt = _txt(app, "foot_model")
            ck("60 列超窄时 model 名截断并保留 ▾",
               "▾" in _mtxt and "deepseek-v4.1-flash" not in _mtxt, repr(_mtxt))
            ck("60 列 effort/think/token 仍可见",
               _txt(app, "foot_effort") == "eff: default ▾"
               and _txt(app, "foot_think") == "think: on"
               and _txt(app, "foot_token") == "375k/750k (50%)", repr((
                   _txt(app, "foot_effort"), _txt(app, "foot_think"), _txt(app, "foot_token"))))
            _layout_ok(app, 60, "60 列")

            # 放大回 120 列:恢复完整标签/完整 token(宽度变化触发刷新)
            await pilot.resize_terminal(120, 30)
            await _settle()
            ck("resize 回 120 列恢复完整 effort: default ▾",
               _txt(app, "foot_effort") == "effort: default ▾", repr(_txt(app, "foot_effort")))
            ck("resize 回 120 列恢复完整 model 标签",
               _txt(app, "foot_model") == "model: deepseek-v4.1-flash ▾",
               repr(_txt(app, "foot_model")))
            _layout_ok(app, 120, "恢复 120 列")
    finally:
        for k, v in _saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


async def run_visual_hierarchy_checks():
    """编辑器式工作台视觉层级:面板页签头 / 预览关闭✕ / 低饱和高亮 / 活动 pane /
    输入区整体框(方案 A)/ 底部 · 分隔 / 宽屏正文限宽。"""
    import shutil as _sh
    import tempfile as _tf
    from pathlib import Path as _Path
    from rich.text import Text as _Text
    from rich.style import Style as _RStyle
    _fix_env()
    print("=== 19. 视觉层级:页签头 / 关闭✕ / 低饱和高亮 / 活动 pane / 输入框标题 / 底栏分隔 / 正文限宽 ===")
    tmp = _tf.mkdtemp(prefix="wchat_hier_")
    py = _Path(tmp) / "demo_visual.py"
    py.write_text('def hello():\n    return "world"\n# note\n', encoding="utf-8")
    try:
        app = tui.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(160, 32)) as pilot:
            await pilot.pause()
            box = app.query_one("#inputrow")
            line = app.query_one("#inputline")
            _bt5 = str(getattr(box, "border_title", "") or "")
            ck("输入区方案A:工作目录标题嵌在上边框(border_title)+ 1 行呼吸区,再是输入行",
               bool(_bt5) and "📁" not in _bt5 and box.region.height == 4
               and line.parent is box and line.region.y == box.region.y + 2
               and box.styles.padding.top == 1,
               "title=%r line=%r box=%r pad=%r" % (_bt5, line.region, box.region, box.styles.padding))
            ck("输入提示符 ❯ 用品牌紫 #bd93f9(placeholder 保持弱灰)",
               "189" in str(app.query_one("#prompt").styles.color),
               repr(app.query_one("#prompt").styles.color))
            ck("主内容区顶部留 1 行呼吸空间(不再贴窗口顶边)",
               app.query_one("#content").styles.padding.top == 1,
               repr(app.query_one("#content").styles.padding))
            _wbt = app._workdir_bar_text()
            _wspans = [str(sp.style) for sp in (getattr(_wbt, "spans", []) or [])]
            ck("工作目录标题分级:路径加粗主色,git 分支/箭头弱灰",
               _wspans and "bold" in _wspans[0].lower()
               and any(("#57606f" in x.lower() or "#7a7a7a" in x.lower()) for x in _wspans[1:]),
               repr(_wspans))

            await pilot.click("#dirrail")
            await pilot.pause()
            tree = app.query_one("#dirtree")
            title = app.query_one("#dirtitle")
            _tt = getattr(title.content, "plain", str(title.content))
            ck("目录页签头 2 行且含当前根目录名(标题加粗,根名次级灰)",
               title.region.height == 2 and "目录" in _tt and os.path.basename(REPO) in _tt
               and any("bold" in str(sp.style).lower()
                       for sp in (getattr(title.content, "spans", []) or [])),
               repr((title.region, _tt)))
            tree.focus()
            await pilot.pause()
            ck("目录聚焦 → 活动 pane(页签变紫 #bd93f9)",
               app.query_one("#dirbar").has_class("active")
               and "189" in str(title.styles.color),
               repr((app.query_one("#dirbar").classes, title.styles.color)))
            cur = tree.cursor_node
            if cur is not None:
                lab = tree.render_label(cur, _RStyle(), _RStyle())
                _ls = " ".join(str(sp.style) for sp in lab.spans)
                ck("目录选中行:紫色 ▍侧标 + 紫字,不整行反白",
                   lab.plain.startswith("▍ ") and "bd93f9" in _ls.lower()
                   and "reverse" not in _ls.lower(),
                   repr((lab.plain, _ls[:100])))
            ck("目录选中态 CSS 关闭 Component 默认背景块",
               "DirTree > .tree--cursor { background: transparent" in app.CSS)
            ck("目录树隐藏重复根节点(根名只留在页签头一次)",
               tree.show_root is False, repr(tree.show_root))
            s1w = app.query_one("#split1")
            ck("分隔线是细字符 │(透明底,不再是整格实心色块)",
               str(s1w.content) == "│" and s1w.styles.background.a == 0,
               repr((str(s1w.content), s1w.styles.background)))
            ck("深色主题分隔线清楚但克制(#707070,不再近黑不可见)",
               "112, 112, 112" in str(s1w.styles.color)
               and ".dlgdivider { height: 1; width: 100%; color: #4a4a4a;" in app.CSS,
               repr(s1w.styles.color))

            app.on_directory_tree_file_selected(type("E", (), {"path": py})())
            await pilot.pause()
            await pilot.pause()
            head = app.query_one("#fphead")
            ft = app.query_one("#fptitle")
            fc = app.query_one("#fpclose")
            htxt = getattr(ft.content, "plain", str(ft.content))
            ck("预览页签头 2 行:文件名 + 类型/行数",
               head.region.height == 2 and "demo_visual.py" in htxt
               and "Python" in htxt and "3 行" in htxt, repr(htxt))
            ck("预览页签头去掉 [文件预览] 方括号", "[文件预览]" not in htxt, repr(htxt))
            ck("预览关闭 ✕ 放大为粗体 5×2 热区",
               str(fc.content) == "✕" and fc.region.width >= 5 and fc.region.height >= 2,
               repr((str(fc.content), fc.region)))
            cs = [w for w in app.query_one("#fpbody").children
                  if type(w).__name__ == "_CodeStatic"]
            ck("预览正文直接从代码开始(路径已移入 header,不重复),行号槽收窄为 4 位",
               bool(cs) and getattr(cs[0].render(), "plain", "").startswith("   1 "),
               repr(getattr(cs[0].render(), "plain", "")[:40] if cs else ""))
            r = cs[0].render() if cs else None
            styles = [str(sp.style) for sp in (getattr(r, "spans", []) or [])]
            ck("预览低饱和高亮:行号 #707070 + 关键字紫 + 字符串绿",
               any("112,112,112" in x for x in styles)
               and any("189,147,249" in x for x in styles)
               and any("152,195,121" in x for x in styles), repr(styles[:10]))
            app.query_one("#fpbody").focus()
            await pilot.pause()
            ck("预览聚焦 → 活动 pane(页签提亮,滚动条保持中性灰不再紫)",
               app.query_one("#filepreview").has_class("active")
               and "240" in str(ft.styles.color)
               and "189" not in str(app.query_one("#fpbody").styles.scrollbar_color)
               and "74, 74, 74" in str(app.query_one("#fpbody").styles.scrollbar_color),
               repr((app.query_one("#filepreview").classes, ft.styles.color,
                     app.query_one("#fpbody").styles.scrollbar_color)))
            await pilot.click("#fpclose")
            await pilot.pause()
            ck("点预览 ✕ 关闭预览",
               str(app.query_one("#filepreview").styles.display) == "none",
               repr(app.query_one("#filepreview").styles.display))

            # .txt 走 TextLexer 时也做轻量注释着色(# 开头行暗灰斜体,不再是整篇同灰)
            txt = _Path(tmp) / "note.txt"
            txt.write_text("# comment\nfoo>=1\n", encoding="utf-8")
            app.on_directory_tree_file_selected(type("E", (), {"path": txt})())
            await pilot.pause()
            await pilot.pause()
            _tcs = [w for w in app.query_one("#fpbody").children
                    if type(w).__name__ == "_CodeStatic"]
            _tr = _tcs[0].render() if _tcs else None
            _ts = [str(sp.style) for sp in (getattr(_tr, "spans", []) or [])]
            ck("纯文本 .txt 注释行(#)也有暗灰斜体,配置项保持正文亮灰",
               any("122,130,142" in x and "italic" in x for x in _ts)
               and any("192,192,192" in x for x in _ts), repr(_ts[:8]))
            await pilot.click("#fpclose")
            await pilot.pause()

            app._mount(_Text("x" * 300))
            await pilot.pause()
            kid = app.query_one("#content").children[-1]
            ck("宽屏正文块阅读宽度上限 120 列", kid.region.width <= 120, repr(kid.region))
            app.query_one("#content").focus()
            await pilot.pause()
            ck("内容区聚焦 → 活动 pane(滚动条保持中性灰不再紫)",
               app.query_one("#contentbox").has_class("active")
               and "189" not in str(app.query_one("#content").styles.scrollbar_color)
               and "74, 74, 74" in str(app.query_one("#content").styles.scrollbar_color),
               repr((app.query_one("#contentbox").classes,
                     app.query_one("#content").styles.scrollbar_color)))

            seps = list(app.query(".footsep"))
            ck("底部状态行用 3 个弱灰 · 分隔", len(seps) == 3
               and all(str(s.content) == "·" for s in seps), repr(len(seps)))
            ids = ["foot_vendor", "foot_sep1", "foot_model", "foot_sep2",
                   "foot_think", "foot_sep3", "foot_effort", "foot_token"]
            xs = [app.query_one("#" + i).region.x for i in ids]
            ck("底部顺序:厂商 · model · think · effort …… token",
               xs == sorted(xs) and len(set(xs)) == len(xs), repr(xs))
            _fm = app.query_one("#foot_model").content
            _fsp = [(_fm.plain[sp.start:sp.end], str(sp.style))
                    for sp in (getattr(_fm, "spans", []) or [])]
            ck("深色内容块边框统一压到 #4a4a4a(活动明细与后台框同一层级)",
               "#content .activity > .activity-detail" in app.CSS
               and "border: round #4a4a4a;" in app.CSS
               and "#bgbar > #bgbody" in app.CSS)
            ck("目录聚焦:仅标题/选中行变紫,滚动条保持中性灰(无紫色大柱)",
               "#dirbar.active #dirtree" not in app.CSS
               and "#7c5fbf" not in app.CSS,
               repr([l for l in app.CSS.splitlines() if "dirbar.active #dirtree" in l][:1]))
            ck("底部标签压暗(#7a7a7a)、model 值更亮(#d0d0d0)强调当前模型",
               any(t.startswith("model:") and ("#7a7a7a" in st.lower() or "122,122,122" in st)
                   for t, st in _fsp)
               and "208, 208, 208" in str(app.query_one("#foot_model").styles.color),
               repr((_fsp, app.query_one("#foot_model").styles.color)))
    finally:
        try:
            _sh.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


async def run_preview_flow_checks():
    """预览长行可读性:Markdown/txt 软折行(续行空行号槽缩进);代码不折行但可横向滚动。"""
    import shutil as _sh
    import tempfile as _tf
    from pathlib import Path as _Path
    _fix_env()
    print("=== 20. 预览长行:说明文本软折行 / 代码保持一行一逻辑行 + 横向滚动 ===")
    tmp = _tf.mkdtemp(prefix="wchat_flow_")
    md = _Path(tmp) / "long.md"
    md.write_text("line one " + "word " * 40 + "\nshort\n", encoding="utf-8")
    py = _Path(tmp) / "long.py"
    py.write_text('x = "' + "a" * 200 + '"\nshort\n', encoding="utf-8")
    try:
        app = tui.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.click("#dirrail")
            await pilot.pause()
            body = app.query_one("#fpbody")

            app.on_directory_tree_file_selected(type("E", (), {"path": md})())
            await pilot.pause()
            await pilot.pause()
            cs = [w for w in body.children if type(w).__name__ == "_CodeStatic"]
            _plain_md = cs[0].render().plain if cs else ""
            _md_hdr = getattr(app.query_one("#fptitle").content, "plain",
                              str(app.query_one("#fptitle").content))
            ck("Markdown 长行在预览内软折行(不再硬截断/无需横滚提示)",
               bool(cs) and cs[0].region.height > 3
               and cs[0].region.width <= body.region.width
               and body.max_scroll_x == 0 and "↔ 横滚" not in _md_hdr,
               "cs=%r body=%r scroll_x=%r hdr=%r" % (
                   cs[0].region if cs else None, body.region, body.max_scroll_x, _md_hdr))
            ck("折行续行保留 5 格行号槽缩进(与正文对齐)",
               "\n     " in _plain_md, repr(_plain_md[:160]))

            app.on_directory_tree_file_selected(type("E", (), {"path": py})())
            await pilot.pause()
            await pilot.pause()
            cs2 = [w for w in body.children if type(w).__name__ == "_CodeStatic"]
            _plain_py = cs2[0].render().plain if cs2 else ""
            ck("代码保持 1 逻辑行=1 物理行(不软折行)",
               bool(cs2) and len(_plain_py.splitlines()) == 2,
               repr(_plain_py[:120]))
            _py_hdr = getattr(app.query_one("#fptitle").content, "plain",
                              str(app.query_one("#fptitle").content))
            ck("代码超宽行可横向滚动查看 + 页签头标注「↔ 横滚」",
               body.max_scroll_x > 0 and bool(cs2)
               and cs2[0].region.width > body.region.width
               and "↔ 横滚" in _py_hdr,
               "scroll_x=%r cs_w=%r body_w=%r hdr=%r" % (
                   body.max_scroll_x, cs2[0].region.width if cs2 else None,
                   body.region.width, _py_hdr))
            ck("预览横向滚动条颜色更明显(#4a4a4a,不再是近黑 #3a)",
               "74, 74, 74" in str(body.styles.scrollbar_color),
               repr(body.styles.scrollbar_color))
    finally:
        try:
            _sh.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


async def run_theme_checks():
    """深/浅双主题:自动检测(COLORFGBG 路径)+ WCHAT_THEME 手动覆盖 + 亮色色板可读性。"""
    import shutil as _sh
    import tempfile as _tf
    from pathlib import Path as _Path
    _fix_env()
    print("=== 21. 深浅主题:自动检测 / 手动覆盖 / 亮色色板与弹窗 ===")
    _saved = {k: os.environ.get(k) for k in ("WCHAT_THEME", "COLORFGBG")}
    tmp = _tf.mkdtemp(prefix="wchat_theme_")
    try:
        os.environ.pop("WCHAT_THEME", None)
        os.environ["COLORFGBG"] = "15;0"
        ck("自动检测:COLORFGBG=15;0 → dark", tui._resolve_theme_mode() == "dark",
           repr(tui._resolve_theme_mode()))
        os.environ["COLORFGBG"] = "0;15"
        ck("自动检测:COLORFGBG=0;15 → light", tui._resolve_theme_mode() == "light",
           repr(tui._resolve_theme_mode()))
        os.environ["WCHAT_THEME"] = "dark"
        ck("手动覆盖:WCHAT_THEME=dark 压过浅色 COLORFGBG",
           tui._resolve_theme_mode() == "dark", repr(tui._resolve_theme_mode()))
        os.environ["WCHAT_THEME"] = "light"
        os.environ["COLORFGBG"] = "15;0"
        ck("手动覆盖:WCHAT_THEME=light 压过深色 COLORFGBG",
           tui._resolve_theme_mode() == "light", repr(tui._resolve_theme_mode()))

        dp = tui._TUI_PALETTES["dark"]
        ck("深色主题同步提亮:主/次/弱灰分级(#f0/#b8/#909/#7a)",
           dp["text_primary"] == "#f0f0f0" and dp["text_value"] == "#b8b8b8"
           and dp["muted"] == "#909090" and dp["faint"] == "#7a7a7a"
           and dp["code_text"] == "#c0c0c0", repr(dp))
        ck("深色目录树:文件/目录比正文低一档(不抢内容区焦点)",
           dp["dir_file"] == "#8a8a8a" and dp["dir_folder"] == "#c0c0c0", repr(dp))
        os.environ["WCHAT_THEME"] = "light"
        os.environ.pop("COLORFGBG", None)
        app = tui.make_app(lambda *a: None, banner="")
        ck("亮色应用:theme=ansi-light", app.theme == "ansi-light", repr(app.theme))
        ck("亮色 CSS:强调紫/信息蓝/弹窗边框已换深色",
           "#6d28d9" in app.CSS and "#1d4ed8" in app.CSS
           and "border: round #8a94a6" in app.CSS)
        ck("亮色 CSS:不再残留浅灰文字 #c8c8c8 / 浅紫 #bd93f9",
           "#c8c8c8" not in app.CSS and "#bd93f9" not in app.CSS)
        lp = tui._TUI_PALETTES["light"]
        ck("亮色色板:列表文件名/正文/强调均为深色高对比",
           lp["hist_name"] == "#1f2937" and lp["code_text"] == "#374151"
           and lp["accent"] == "#6d28d9" and lp["info"] == "#1d4ed8"
           and lp["green"] == "#15803d", repr(lp))
        ck("亮色目录树:文件/目录压到中灰但仍可读(不抢焦点)",
           lp["dir_file"] == "#6b7280" and lp["dir_folder"] == "#374151", repr(lp))
        py = _Path(tmp) / "theme_demo.py"
        py.write_text('def hello():\n    return "world"\n', encoding="utf-8")
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause()
            ck("亮色:输入框聚焦边框深紫 + 极浅输入面 #fcfcfd",
               "109, 40, 217" in str(app.query_one("#inputrow").styles.border_top)
               and "252, 252, 253" in str(app.query_one("#inputrow").styles.background),
               repr((app.query_one("#inputrow").styles.border_top,
                     app.query_one("#inputrow").styles.background)))
            ck("亮色:提示符深紫", "109, 40, 217" in str(app.query_one("#prompt").styles.color),
               repr(app.query_one("#prompt").styles.color))
            ck("亮色:输入附件按钮 +(深灰 #374151,不是固定白/emoji)",
               "55, 65, 81" in str(app.query_one("#plusbtn").styles.color),
               repr(app.query_one("#plusbtn").styles.color))
            ck("亮色:底部 model 值深色强调 #1f2937",
               "31, 41, 55" in str(app.query_one("#foot_model").styles.color),
               repr(app.query_one("#foot_model").styles.color))
            ck("亮色:面板分隔线 #8a94a6(清楚但克制)",
               "138, 148, 166" in str(app.query_one("#split1").styles.color),
               repr(app.query_one("#split1").styles.color))
            _wt = app._welcome_text()
            _wst = [str(sp.style) for sp in (getattr(_wt, "spans", []) or [])]
            ck("亮色欢迎文案:标题深色/副标题深灰/▍深紫",
               any("111827" in x or "#111827" in x for x in _wst)
               and any("374151" in x or "#374151" in x for x in _wst)
               and any("109, 40, 217" in x or "#6d28d9" in x for x in _wst),
               repr(_wst[:8]))

            await pilot.click("#dirrail")
            await pilot.pause()
            app.on_directory_tree_file_selected(type("E", (), {"path": py})())
            await pilot.pause()
            await pilot.pause()
            cs = [w for w in app.query_one("#fpbody").children
                  if type(w).__name__ == "_CodeStatic"]
            _spans = [str(sp.style) for sp in (cs[0].render().spans if cs else [])]
            ck("亮色语法高亮:关键字深紫/字符串深绿/行号中灰",
               any("109,40,217" in x or "109, 40, 217" in x for x in _spans)
               and any("21,128,61" in x or "21, 128, 61" in x for x in _spans)
               and any("122,132,148" in x or "122, 132, 148" in x for x in _spans),
               repr(_spans[:10]))

            await pilot.click("#inputrow", offset=(3, 0))
            await pilot.pause()
            sc = app.screen
            ck("亮色弹窗:边框 #8a94a6 / 浅色面 #f8fafc / 分隔线 #d1d5db / 路径深色",
               "138, 148, 166" in str(sc.query_one(".dialog").styles.border_top)
               and "248, 250, 252" in str(sc.query_one(".dialog").styles.background)
               and "209, 213, 219" in str(sc.query_one(".dlgdivider").styles.color)
               and "31, 41, 55" in str(sc.query_one(".path").styles.color),
               repr((sc.query_one(".dialog").styles.border_top,
                     sc.query_one(".dlgdivider").styles.color,
                     sc.query_one(".path").styles.color)))
            await pilot.press("escape")
            await pilot.pause()
    finally:
        for k, v in _saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _fix_env()
        try:
            _sh.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


async def run_confirm_dialog_checks():
    """权限确认弹窗:人话标签(访问路径/触发内容/触发原因...)、值高亮、提问/按钮语义化。"""
    import threading
    _fix_env()
    print("=== 22. 权限确认弹窗:去『命中』术语 + 标签/值层级 + 语义化按钮 ===")

    async def _open_and_inspect(title, mark, question, expect_label):
        app = tui.make_app(lambda *a: None, banner="")
        res = {}
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            th = threading.Thread(
                target=lambda: res.__setitem__("v", app._confirm_blocking(title, mark, question)),
                daemon=True)
            th.start()
            for _ in range(80):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if app.screen.__class__.__name__ == "ConfirmModal":
                    break
            sc = app.screen
            _lt = sc.query_one(".marklabel").content
            _lv = sc.query_one(".markvalue").content
            _ltxt = getattr(_lt, "plain", str(_lt))
            _lvtx = getattr(_lv, "plain", str(_lv))
            _svg = app.export_screenshot()
            ck("%s: 信息块标签=%s,值=%s(不再是 命中:)" % (title, expect_label, mark),
               _ltxt == expect_label and _lvtx == mark and "命中" not in _svg,
               repr((_ltxt, _lvtx, "命中" in _svg)))
            _vst = sc.query_one(".markvalue").styles
            ck("%s: 值用主文字色加粗、标签用弱灰(层级清楚)" % title,
               "240, 240, 240" in str(_vst.color) and bool(_vst.text_style.bold)
               and "144, 144, 144" in str(sc.query_one(".marklabel").styles.color),
               repr((_vst.color, _vst.text_style,
                     sc.query_one(".marklabel").styles.color)))
            _btns = list(sc.query(".btns Button"))
            ck("%s: 按钮语义化(允许/拒绝)且带快捷键" % title,
               len(_btns) == 2
               and any("允许" in str(b.label) and "Enter" in str(b.label) for b in _btns)
               and any("拒绝" in str(b.label) and "Esc" in str(b.label) for b in _btns),
               repr([str(b.label) for b in _btns]))
            ck("%s: 明确问句(是否允许读取此路径?)" % title,
               "是否允许读取此路径" in _svg, repr(question))
            await pilot.press("n")
            for _ in range(80):
                await pilot.pause()
                await asyncio.sleep(0.02)
                if not th.is_alive():
                    break
            th.join(timeout=2)
            ck("%s: 拒绝后返回 False" % title, res.get("v") is False, repr(res.get("v")))

    await _open_and_inspect("工作目录外 · 读取", "~/Desktop", "是否允许读取此路径", "访问路径")

    # 非权限弹窗保持 是/否,但同样不用『命中』
    app = tui.make_app(lambda *a: None, banner="")
    res = {}
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        th = threading.Thread(
            target=lambda: res.__setitem__("v", app._confirm_blocking("保存该技能", "技能 foo", "是否保存")),
            daemon=True)
        th.start()
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.03)
            if app.screen.__class__.__name__ == "ConfirmModal":
                break
        sc = app.screen
        _lt = sc.query_one(".marklabel").content
        _ltxt = getattr(_lt, "plain", str(_lt))
        _btns = list(sc.query(".btns Button"))
        ck("非权限弹窗:标签=操作对象,按钮仍是/否(语义贴合)",
           _ltxt == "操作对象"
           and any("是" in str(b.label) for b in _btns)
           and any("否" in str(b.label) for b in _btns),
           repr((_ltxt, [str(b.label) for b in _btns])))
        await pilot.press("n")
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if not th.is_alive():
                break
        th.join(timeout=2)


async def run_history_picker_checks():
    """历史选择器(2026-12 改版):去掉常驻输入框,选中行紫 ▍ 随深浅主题换强调色;
    行尾 × 仅当前行出现;标题栏显示条目数,底栏集中操作提示。"""
    import threading
    _fix_env()
    print("=== 23. 历史选择器:无输入框 + 选中行强调色随主题 ===")
    _saved_theme = os.environ.get("WCHAT_THEME")
    _saved_fgbg = os.environ.get("COLORFGBG")
    try:
        for mode, expect_rgb in (("dark", "#bd93f9"), ("light", "#6d28d9")):
            os.environ["WCHAT_THEME"] = mode
            os.environ.pop("COLORFGBG", None)
            app = tui.make_app(lambda *a: None, banner="")
            res = {}

            async with app.run_test(size=(90, 30)) as pilot:
                await pilot.pause()
                th = threading.Thread(target=lambda: res.__setitem__(
                    "v", app._line_blocking("选择要加载的历史记录",
                                            ["a.json", "b.json", "c.json"])), daemon=True)
                th.start()
                for _ in range(80):
                    await pilot.pause()
                    await asyncio.sleep(0.03)
                    if app.screen.__class__.__name__ == "HistoryPickModal":
                        break
                sc = app.screen
                hl = sc.query_one("#hist_list")
                _txt = getattr(getattr(hl, "content", None), "plain", "")
                _spans = [str(sp.style).lower()
                          for sp in (getattr(hl.content, "spans", []) or [])]
                ck("%s 历史选择器:无常驻输入框,首行紫 ▍ 选中,仅选中行有「× 删除」宽按钮" % mode,
                   len(sc.query("#imput")) == 0 and _txt.startswith("▍ 1. a.json")
                   and sum(1 for l in _txt.split("\n") if "× 删除" in l) == 1,
                   repr(_txt[:80]))
                ck("%s 历史选择器:选中项文件名用当前主题强调色(%s)且加粗" % (mode, expect_rgb),
                   any(expect_rgb in x and "bold" in x for x in _spans), repr(_spans[:3]))
                _hc = sc.query_one(".histcount")
                ck("%s 历史选择器:标题栏「共 3 条」+ 底栏操作提示齐全" % mode,
                   "共 3 条" in getattr(_hc.content, "plain", "")
                   and all(k in getattr(sc.query_one(".dlgfoot").content, "plain", "")
                           for k in ("↑↓ 选择", "Enter 加载", "⌫/Del 删除", "Esc 取消")),
                   repr(getattr(_hc.content, "plain", "")))
                await pilot.press("escape")
                for _ in range(60):
                    await pilot.pause()
                    await asyncio.sleep(0.02)
                    if not th.is_alive():
                        break
                th.join(timeout=2)
    finally:
        if _saved_theme is None:
            os.environ.pop("WCHAT_THEME", None)
        else:
            os.environ["WCHAT_THEME"] = _saved_theme
        if _saved_fgbg is None:
            os.environ.pop("COLORFGBG", None)
        else:
            os.environ["COLORFGBG"] = _saved_fgbg


async def run_attachment_theme_checks():
    """输入框图片缩略图栏:深浅主题下选中/删除/降级文字颜色与预览弹窗浮面都适配黑白终端。"""
    import shutil as _sh
    import tempfile as _tf
    from PIL import Image as _PILImage
    _fix_env()
    print("=== 24. 图片缩略图栏:深/浅主题配色与预览弹窗 ===")
    _saved_theme = os.environ.get("WCHAT_THEME")
    _saved_fgbg = os.environ.get("COLORFGBG")
    td = _tf.mkdtemp(prefix="wchat_attvis_")
    try:
        good = os.path.join(td, "good.png")
        bad = os.path.join(td, "bad.png")
        _PILImage.new("RGB", (90, 60), (200, 100, 50)).save(good)
        with open(bad, "wb") as f:
            f.write(b"not-image")
        for mode, idx_rgb, fallback_rgb, dialog_bg, dialog_bd in (
                ("dark", "189, 147, 249", "184, 184, 184", "38, 42, 49", "168, 168, 168"),
                ("light", "109, 40, 217", "55, 65, 81", "248, 250, 252", "138, 148, 166")):
            os.environ["WCHAT_THEME"] = mode
            os.environ.pop("COLORFGBG", None)
            app = tui.make_app(lambda *a: None, banner="")
            async with app.run_test(size=(96, 30)) as pilot:
                await pilot.pause()
                app._add_image_attachment(good)
                app._add_image_attachment(bad)
                for _ in range(8):
                    await pilot.pause(); await asyncio.sleep(0.02)
                app._select_attachment(0)
                await pilot.pause()
                tiles = list(app.query(".att-tile"))
                ck("%s 缩略图栏:真图 AutoImage + 坏图文字 chip 并存" % mode,
                   len(tiles) == 2
                   and len(app.query(".att-thumb")) == 1
                   and len(app.query(".att-fallback")) == 1,
                   repr((len(tiles), len(app.query(".att-thumb")),
                         len(app.query(".att-fallback")))))
                ck("%s 缩略图选中编号强调色随主题(%s)" % (mode, idx_rgb),
                   idx_rgb in str(tiles[0].query_one(".att-idx").styles.color),
                   repr(tiles[0].query_one(".att-idx").styles.color))
                ck("%s 降级 chip 与删除按钮用主题可读灰(黑白终端都不隐身)" % mode,
                   fallback_rgb in str(tiles[1].query_one(".att-fallback").styles.color)
                   and "75, 85, 99" not in str(tiles[1].query_one(".att-fallback").styles.color)
                   if mode == "dark" else
                   fallback_rgb in str(tiles[1].query_one(".att-fallback").styles.color),
                   repr((tiles[1].query_one(".att-fallback").styles.color,
                         tiles[1].query_one(".att-del").styles.color)))
                app._open_image_preview(0)
                for _ in range(30):
                    await pilot.pause(); await asyncio.sleep(0.02)
                    if app.screen.__class__.__name__ == "ImageModal":
                        break
                ck("%s 预览弹窗:ImageModal 浮面/边框适配主题" % mode,
                   app.screen.__class__.__name__ == "ImageModal"
                   and dialog_bg in str(app.screen.query_one(".dialog").styles.background)
                   and dialog_bd in str(app.screen.query_one(".dialog").styles.border_top),
                   repr((app.screen.__class__.__name__,
                         app.screen.query_one(".dialog").styles.background
                         if app.screen.__class__.__name__ == "ImageModal" else None)))
                await pilot.press("escape")
                await pilot.pause()
                # 历史用户消息回显带只读缩略图:提示/编号颜色也随深浅主题
                hist = [
                    {"role": "system", "content": "s"},
                    {"role": "user", "content": (
                        "请看这张图\n【图1】\n"
                        "用户粘贴的图片: %s（这张图已随本条消息附上:直接作答）\n"
                        "[[IMGREF:r900]]\n" % good)},
                    {"role": "assistant", "content": "ok"},
                ]
                app._mount_history(hist, "")
                for _ in range(5):
                    await pilot.pause(); await asyncio.sleep(0.02)
                _ut = app.query_one(".user-att-tile")
                _uh = _ut.query_one(".user-att-hint")
                _want = "144, 144, 144" if mode == "dark" else "75, 85, 99"
                ck("%s 用户消息回显缩略图:只读图N/双击提示且颜色随主题(%s)" % (mode, _want),
                   _uh.content.plain == "双击"
                   and _ut.query_one(".att-idx").content.plain == "图1"
                   and _want in str(_uh.styles.color),
                   repr((_uh.content.plain, _uh.styles.color,
                         _ut.query_one(".att-idx").styles.color)))
    finally:
        try:
            _sh.rmtree(td, ignore_errors=True)
        except Exception:
            pass
        if _saved_theme is None:
            os.environ.pop("WCHAT_THEME", None)
        else:
            os.environ["WCHAT_THEME"] = _saved_theme
        if _saved_fgbg is None:
            os.environ.pop("COLORFGBG", None)
        else:
            os.environ["COLORFGBG"] = _saved_fgbg


def main():
    try:
        asyncio.run(run_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("headless 跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_welcome_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("空态欢迎 headless 跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_hint_style_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("提示行样式 headless 跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_workdir_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("工作目录栏 headless 跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_workdir_switch_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("工作目录切换 headless 跑通(无异常)", False, repr(e))
    try:
        run_modal_style_checks()
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("弹窗样式检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_plus_button_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("加号多选检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_git_branch_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("工作目录 git 分支检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_footer_fit_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("底部状态行自适应检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_visual_hierarchy_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("视觉层级检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_preview_flow_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("预览长行流检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_theme_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("深浅主题检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_confirm_dialog_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("权限确认弹窗检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_history_picker_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("历史选择器检查跑通(无异常)", False, repr(e))
    try:
        asyncio.run(run_attachment_theme_checks())
    except Exception as e:
        import traceback
        traceback.print_exc()
        ck("图片缩略图栏主题检查跑通(无异常)", False, repr(e))
    print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
    return 0 if F == 0 else 1


if __name__ == "__main__":
    sys.exit(main())